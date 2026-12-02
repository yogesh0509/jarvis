"""Voice-control main loop: wake word / push-to-talk -> VAD -> Whisper -> intent -> action -> TTS.

"hey jarvis" opens a session; commands are VAD-segmented until a stop phrase or the idle timeout
closes it. RIGHT CTRL push-to-talk runs on its own audio stream, independent of the listener.
Controlled from the command line by jarvisctl.py over a local control socket.

Decisions: docs/decisions/listening-sessions.md
"""

import json
import queue
import socket
import sys
import threading
import time
import traceback
from collections import deque
from pathlib import Path

import numpy as np
import psutil
import sounddevice as sd
import keyboard
import win32api
import win32event
import winerror
from faster_whisper import WhisperModel
from openwakeword.model import Model as WakeWordModel

from intent_matcher import IntentMatcher, MatchResult
from actions import (
    dispatch_llm_action,
    llm_screen_context,
    morning_briefing,
    parse_fast_path_intent,
    reroute_screen_move,
    save_current_layout,
)
from vad import SileroVAD
from tts import (
    VOICE as tts_voice,
    speak,
    is_speaking,
    interrupt as interrupt_speech,
    close_output as close_tts_output,
)
import audio_endpoint
import earcons
import echo_canceller
import hud
import llm_intent
import output_monitor
import phrases
import places
import seed_promotion
import timers
from transcript_gates import (
    _ACOUSTICALLY_GATED_SEEDS,
    _CLIP_SAMPLE_FLOOR,
    _NUMBER_WORDS,
    _WAKE_ECHO_PHRASES,
    _acoustic_reject_reason,
    gate_enforced,
    _is_dangerous_interrogative_match,
    _is_dictation_stop_phrase,
    _looks_deictic,
    _looks_like_a_move_request,
    _normalize_transcript,
    _should_reject_transcript,
)
from status_format import DOT, _TIMED_STAGES, _format_stats, _status_line

SESSION_LOG_PATH = Path(__file__).parent / "logs" / "session.jsonl"
SESSION_LOG_BACKUP_PATH = SESSION_LOG_PATH.parent / (SESSION_LOG_PATH.name + ".1")

# Cap session.jsonl (tools/_report.py reads it back); single rotation generation.
_LOG_ROTATE_MAX_BYTES = 10 * 1024 * 1024
_LOG_ROTATE_CHECK_EVERY = 50
_log_event_call_count = 0


def _rotate_session_log_if_needed() -> None:
    """Rotate session.jsonl to .1 (single generation) once it exceeds the size cap."""
    try:
        if SESSION_LOG_PATH.stat().st_size < _LOG_ROTATE_MAX_BYTES:
            return
        SESSION_LOG_PATH.replace(SESSION_LOG_BACKUP_PATH)
    except FileNotFoundError:
        pass


def _log_event(kind: str, **fields) -> None:
    """Append one structured record to logs/session.jsonl, regardless of what the HUD shows.

    Best-effort: a logging failure must never propagate into the listener thread.
    See docs/decisions/observability.md
    """
    global _log_event_call_count
    try:
        SESSION_LOG_PATH.parent.mkdir(exist_ok=True)
        _log_event_call_count += 1
        if _log_event_call_count % _LOG_ROTATE_CHECK_EVERY == 0:
            _rotate_session_log_if_needed()
        record = {"ts": time.time(), "kind": kind, **fields}
        with open(SESSION_LOG_PATH, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, default=str) + chr(10))
    except Exception:
        pass


CONTROL_HOST = "127.0.0.1"
CONTROL_PORT = 47123

SAMPLE_RATE = 16000
FRAME_SAMPLES = 1280  # 80ms at 16kHz -- openWakeWord's native chunk size
FRAME_SECONDS = FRAME_SAMPLES / SAMPLE_RATE
HOTKEY = "right ctrl"
# Hold, not tap: any bare key gets pressed by accident (Right Ctrl is held while typing), so a tap
# does nothing. HOTKEY_PRE_BUFFER_FRAMES must stay wider than this.
# See docs/decisions/push-to-talk.md
HOTKEY_HOLD_THRESHOLD_SECONDS = 1.0
WAKE_WORD = "hey_jarvis"
WAKE_THRESHOLD = 0.5

# Boot-time warning level for the capture endpoint's software volume (read-only); provisional.
# Pinned-at-100% input clips and yields confident mishearings. See docs/decisions/transcription.md
_HIGH_INPUT_LEVEL_WARNING = 0.85

# Sub-threshold wake scores are logged as a periodic high-water mark (not per frame, ~12.5/s); only
# windows reaching the floor are written. See docs/decisions/listening-sessions.md
WAKE_NEAR_MISS_FLOOR = 0.2
WAKE_NEAR_MISS_WINDOW_SECONDS = 10.0

# A skip-wake-detection gate (PTT held, paused, speaking, output playing) up this long is logged
# once as stuck.
LISTENER_GATE_STUCK_SECONDS = 30.0

# echo_onset_rejected counts are flushed at most this often (a song's residual can fail the echo
# floor several times a second).
AEC_STATS_LOG_SECONDS = 30.0
ECHO_REJECT_LOG_SECONDS = 10.0

# Raw (pre-normalization) peak counted as clipped; just under 1.0 because saturated float32 capture
# comes back at or a hair under full scale.
_CLIPPING_PEAK = 0.99
VAD_SPEECH_THRESHOLD = 0.15  # Silero speech probability cutoff; provisional (docs/decisions/listening-sessions.md)




def _frames(seconds: float) -> int:
    return max(1, round(seconds / FRAME_SECONDS))


SILENCE_HANG_FRAMES = _frames(0.4)  # quiet after speech that ends a command; raise if it cuts off mid-sentence pauses
SPEECH_ONSET_FRAMES = _frames(0.24)  # consecutive VAD-positive frames needed to commit to "recording started"
# One frame over threshold is weak evidence; PRE_BUFFER_FRAMES already covers the utterance head.
# See docs/decisions/listening-sessions.md
MAX_COMMAND_FRAMES = _frames(7.2)  # hard cap per command
SESSION_IDLE_TIMEOUT_FRAMES = _frames(4 * 60)  # session auto-closes after this much silence
PRE_BUFFER_FRAMES = _frames(0.3)  # kept rolling so speech-onset isn't clipped by VAD detection lag
# Sized against HOTKEY_HOLD_THRESHOLD_SECONDS, not VAD lag: it must cover the whole hold plus a
# frame of margin or speech started at press ages out before confirmation. See
# docs/decisions/push-to-talk.md
HOTKEY_PRE_BUFFER_FRAMES = _frames(HOTKEY_HOLD_THRESHOLD_SECONDS + FRAME_SECONDS)
DEEP_SLEEP_IDLE_SECONDS = 30 * 60  # unload the heavy models after this long with nothing happening
INPUT_WATCHDOG_SECONDS = 5.0  # no callback for this long on an open stream means the device broke; reopen once

INPUT_SILENCE_FLOOR = 1e-4  # peak at or below which a frame counts as no real audio (just above one 16-bit LSB)
# Amplitude alone cannot tell a dead device from a quiet room (97% of quiet-room frames sit at or
# below this); see INPUT_SILENCE_CONSTANT_ONLY. See docs/decisions/audio-reliability.md
INPUT_SIGNAL_FRAMES = _frames(0.24)  # consecutive above-floor frames needed to believe the device carries audio again
# A freshly reopened capture device glitches its first chunk (nonzero peak), so one frame is not
# evidence; real audio sustains across frames.
INPUT_SILENCE_SECONDS = 120.0  # unbroken digital silence this long on a running stream = device came back wrong
# INPUT_WATCHDOG_SECONDS cannot see this: the callback stamps main_last_chunk whatever it is handed.
# Reopen is tried once, but a wedged driver survives it, so the latch and status line matter more.
# See docs/decisions/audio-reliability.md

INPUT_SILENCE_CONSTANT_ONLY = True  # latch also requires every quiet frame to carry the exact same value
# A frozen converter repeats one value; a live one dithers (1-3 LSB). Err toward "silence is
# normal": a false alarm reopens a healthy stream on a fragile driver; late detection only costs
# time.

WHISPER_MODEL_SIZE = "small.en"
# Loaded from a hand-fetched local dir; falls back to the model-name string (HF auto-download) if
# absent.
WHISPER_LOCAL_DIR = Path(__file__).parent / "models" / "faster-whisper-small.en"
SINGLE_INSTANCE_MUTEX_NAME = "Global\\JarvisVoiceControlSingleInstance"

# How long a starting instance waits for a departing one; sized to the quit path's worst case
# (blocking earcon, Piper playback, llm unload) while Windows suspends the audio stack.
SINGLE_INSTANCE_WAIT_SECONDS = 20.0
SINGLE_INSTANCE_POLL_SECONDS = 0.5


def _acquire_single_instance_lock():
    """Return the single-instance mutex, waiting for a departing instance to exit before standing down.

    The sleep/wake Task Scheduler entries are unsequenced, so the outgoing process is routinely
    still alive when the restart starts; standing down at once left nothing running. A named mutex
    also makes the venv python.exe's transparent second process moot. See
    docs/decisions/control-lifecycle.md
    """
    deadline = time.monotonic() + SINGLE_INSTANCE_WAIT_SECONDS
    waited = 0.0
    while True:
        mutex = win32event.CreateMutex(None, False, SINGLE_INSTANCE_MUTEX_NAME)
        # Read before anything else can clobber this thread's last error.
        already_running = win32api.GetLastError() == winerror.ERROR_ALREADY_EXISTS
        if not already_running:
            if waited:
                _log_event("single_instance_acquired_after_wait", waited_seconds=round(waited, 1))
            return mutex
        # Ours only by name -- drop the duplicate handle before retrying,
        # or every poll leaks one for the life of the process.
        try:
            win32api.CloseHandle(mutex)
        except Exception:
            pass
        if time.monotonic() >= deadline:
            print("Another copy of me is already running, sir. Standing down.")  # pre-HUD: nothing is initialised yet
            _log_event("single_instance_stand_down", waited_seconds=round(waited, 1))
            sys.exit(0)
        time.sleep(SINGLE_INSTANCE_POLL_SECONDS)
        waited += SINGLE_INSTANCE_POLL_SECONDS


def _raise_process_priority() -> None:
    """Run the whole process above normal so a busy desktop can't stretch transcription and replies.

    Not HIGH: never starve the desktop. Fail-open: a refused change only costs speed. See
    docs/decisions/llm-latency.md
    """
    try:
        psutil.Process().nice(psutil.ABOVE_NORMAL_PRIORITY_CLASS)
    except Exception:
        _log_event("priority_raise_failed", traceback=traceback.format_exc())


def _redirect_output_if_headless():
    """pythonw.exe leaves stdout/stderr None; redirect both to logs/jarvis.log so output is not lost."""
    if sys.stdout is not None:
        return
    log_path = Path(__file__).parent / "logs" / "jarvis.log"
    log_path.parent.mkdir(exist_ok=True)
    log_file = open(log_path, "a", encoding="utf-8", buffering=1)
    sys.stdout = log_file
    sys.stderr = log_file


def _log_dead_thread(args):
    """threading.excepthook: log a thread that died on an uncaught exception.

    Backstop for holes in listener_loop's containment; without it a dead listener looks healthy.
    See docs/decisions/audio-reliability.md
    """
    _log_event(
        "thread_died",
        thread=getattr(args.thread, "name", "?"),
        exc_type=getattr(args.exc_type, "__name__", str(args.exc_type)),
        traceback="".join(
            traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback)
        ),
    )
    try:
        hud.line(
            f"A background thread ({getattr(args.thread, 'name', '?')}) died -- "
            "see logs/session.jsonl. Restart jarvis.",
            "warn",
        )
    except Exception:
        pass


def main():
    _redirect_output_if_headless()
    _mutex = _acquire_single_instance_lock()
    _raise_process_priority()
    threading.excepthook = _log_dead_thread
    hud.init()

    whisper_model = None
    matcher = None

    def _load_whisper():
        nonlocal whisper_model
        whisper_source = str(WHISPER_LOCAL_DIR) if WHISPER_LOCAL_DIR.is_dir() else WHISPER_MODEL_SIZE
        # cpu_threads explicit: the library default could oversubscribe the 4 physical cores while
        # the LLM prewarm runs.
        whisper_model = WhisperModel(whisper_source, device="cpu", compute_type="int8", cpu_threads=4)
        list(whisper_model.transcribe(np.zeros(SAMPLE_RATE, dtype=np.float32), language="en")[0])

    def _load_matcher():
        nonlocal matcher
        matcher = IntentMatcher()

    def _load_heavy_models():
        # All-or-nothing: a half-loaded state would skip _ensure_heavy_models_loaded's `is None`
        # retry and break every match().
        nonlocal whisper_model, matcher
        try:
            _load_whisper()
            _load_matcher()
        except Exception:
            whisper_model = None
            matcher = None
            raise

    # llama.cpp mmaps the GGUF, so keeping the LLM resident is nearly free while unloading costs a
    # 13-27s prefill on the next command. True also unloads it on deep sleep; shutdown always
    # unloads.
    # See docs/decisions/llm-latency.md
    UNLOAD_LLM_ON_DEEP_SLEEP = False

    def _start_llm_prewarm(reason: str, delay: float = 0.0) -> None:
        """Fire llm_intent.prewarm() on a background daemon thread (primes the KV cache with the system
        prompt).

        No-ops if already warming or warm, so it is safe to call speculatively. Never awaited: a
        real command arriving first just blocks on llm_intent._lock.
        """
        if llm_intent.prewarm_state() in ("warming", "warm"):
            return

        def _run():
            if delay:
                time.sleep(delay)
            try:
                llm_intent.prewarm()
            except Exception:
                # Must never propagate (daemon thread, nothing to catch it); prewarm() guards
                # itself, so reaching here is unexpected.
                _log_event("llm_prewarm_error", reason=reason, traceback=traceback.format_exc())

        threading.Thread(target=_run, name=f"llm-prewarm-{reason}", daemon=True).start()
        _log_event("llm_prewarm_started", reason=reason)

    def _unload_heavy_models():
        nonlocal whisper_model, matcher
        if whisper_model is None:
            return
        whisper_model = None
        matcher = None
        if UNLOAD_LLM_ON_DEEP_SLEEP:
            llm_intent.unload()
        hud.line("Dropping the transcription models to save memory.", "system")
        _log_event("models_unloaded")

    def _ensure_heavy_models_loaded():
        # Takes _processing_lock itself (an RLock) so the wake-word path cannot start a second
        # concurrent load.
        with _processing_lock:
            if whisper_model is None:
                # A flash, not a steady state: overwriting the caller's state would leave the
                # display amber.
                hud.begin_flash(hud.THINKING)
                hud.pending("waking the heavy circuits", spinner=True)
                earcons.play("wake_up")
                speak(phrases.pick("wake_up"))  # spoken before loading, to fill the wait
                _load_heavy_models()
                hud.resolve("back at full power", "system")
                hud.end_flash()
                _log_event("wake_up")
                _start_llm_prewarm("wake")

    hud.banner()
    with hud.boot_step("acoustic frontend", f"silero vad \u00b7 {SAMPLE_RATE}Hz \u00b7 {int(FRAME_SECONDS * 1000)}ms frames"):
        vad = SileroVAD(SAMPLE_RATE)
        # Separate instance: SileroVAD carries recurrent state, so streams must not share one.
        hotkey_vad = SileroVAD(SAMPLE_RATE)
    with hud.boot_step("transcription core", f"whisper {WHISPER_MODEL_SIZE} \u00b7 int8 \u00b7 cpu"):
        _load_whisper()
    with hud.boot_step("intent lattice", "") as _lattice_step:
        _load_matcher()
        _lattice_step.detail = f"{len(matcher._seeds)} seeds"
    with hud.boot_step("wake sentinel", f'"{WAKE_WORD.replace("_", " ")}" \u2265 {WAKE_THRESHOLD:.2f}'):
        wake_model = WakeWordModel(wakeword_models=[WAKE_WORD], inference_framework="onnx")
    with hud.boot_step("output guard", f"peak \u2265 {output_monitor.PEAK_THRESHOLD:.2f} \u00b7 render endpoint"):
        output_monitor.start()
    with hud.boot_step("echo canceller", "webrtc aec3 \u00b7 loopback reference") as _aec_step:
        # Never raises; if unavailable the output gate stays unconditional.
        _aec_failure = echo_canceller.start()
        if _aec_failure:
            _aec_step.detail = "unavailable \u00b7 system audio still pauses the wake word"
            _log_event("aec_unavailable", error=_aec_failure)
    with hud.boot_step("voice", f"piper \u00b7 en_GB {tts_voice}"):
        pass
    with hud.boot_step("timers", "logs/memory.json"):
        # Re-arm timers from before the last quit (quit-on-sleep/restart-on-wake must not drop one).
        timers.restore()
    with hud.boot_step("control link", f"{CONTROL_HOST}:{CONTROL_PORT}"):
        pass

    hud.line(
        f'say "hey jarvis" to open a session \u00b7 "power down" to close it \u00b7 '
        f"RIGHT CTRL any time \u00b7 unloads after {DEEP_SLEEP_IDLE_SECONDS // 60}min idle",
        "dim",
    )
    hud.line("jarvis status | stats | debug | aec | pause | resume | quit", "dim")
    hud.set_state(hud.ARMED)
    earcons.play("boot")
    # Time-of-day/battery/open-apps greeting; any failure must fall back to the plain boot phrase.
    try:
        _briefing_text = morning_briefing()
    except Exception:
        _log_event("briefing_failed", traceback=traceback.format_exc())
        _briefing_text = ""
    speak(_briefing_text or phrases.pick("boot"))
    _log_event("boot", whisper=WHISPER_MODEL_SIZE, voice=tts_voice)

    _input_level = audio_endpoint.get_input_volume()
    if _input_level is not None and _input_level >= _HIGH_INPUT_LEVEL_WARNING:
        _percent = round(_input_level * 100)
        _log_event("input_level_high", level=_input_level)
        hud.line(
            f"Mic input level looks high ({_percent}%) -- if speech keeps "
            "coming through garbled, worth turning it down under Sound settings.",
            "warn",
        )
        speak(phrases.pick("input_level_high", percent=_percent))

    audio_q: "queue.Queue[np.ndarray]" = queue.Queue()

    # Defined before any stream opens: audio_callback closes over it, and a NameError in a callback
    # aborts the stream permanently (paAbort). See docs/decisions/hud.md ("Audio callbacks must
    # never raise").
    state = {
        "enabled": True,
        "hotkey_active": False,
        "hotkey_frames": [],
        # Time of the current physical press, None when up; hotkey_active only becomes True once the
        # hold is confirmed.
        "hotkey_pressed_at": None,
        "stop": False,
        "last_activity": time.time(),
        "mode": "wake",
        "main_last_chunk": time.time(),
        "hotkey_last_chunk": time.time(),
        # Last signal above INPUT_SILENCE_FLOOR and the "device delivering nothing" latch; distinct
        # from main_last_chunk (running vs hearing).
        "main_signal_at": time.time(),
        "input_silent": False,
        "signal_run": 0,
        "quiet_peak_lo": None,
        "quiet_peak_hi": None,
        "output_was_playing": False,
        "output_playing_since": 0.0,
        # The gate itself: output playing and not covered by AEC. Its edge drives drain/reset;
        # gated_seconds is deaf time per playback stretch, for output_playing_stopped
        # (tools/_report.py).
        "output_gated": False,
        "output_gated_since": 0.0,
        "output_gated_seconds": 0.0,
        "aec_reason": "unavailable",
        "aec_stats_logged_at": 0.0,
        "output_pause_announced": False,
        "aec_on_announced": False,
        # Owned by the listener thread; counted and flushed to the log at most every
        # ECHO_REJECT_LOG_SECONDS.
        "echo_rejected_frames": 0,
        "echo_rejected_logged_at": 0.0,
        "silent_rejected_frames": 0,
        "silent_rejected_logged_at": 0.0,
        "wake_best_score": 0.0,
        "wake_window_started": time.time(),
        # Owned by the listener thread (see LISTENER_GATE_STUCK_SECONDS).
        "gate_blocked_since": None,
        "gate_blocked_logged": False,
        "listener_beat": time.time(),
        # Raised by the push-to-talk worker, consumed by listener_loop:
        # the conversation's idle countdown is a frame counter local to
        # that loop, so the hotkey thread cannot reset it directly.
        "renew_session": False,
        # Raised by _set_enabled on resume, consumed by listener_loop --
        # same reasoning: the VAD and wake-word models are driven by that
        # thread and must not be reset out from under it.
        "reset_acoustic": False,
        # One turn of pronoun memory: the app the last action touched, fed to the LLM fallback only
        # (context_app).
        "last_app": None,
        "dictating": False,
        # In-memory only; the durable per-utterance record is current_timings (logged by
        # _record_stat).
        "stats": {
            "total": 0,
            "recent": deque(maxlen=20),
            "timings": {stage: deque(maxlen=60) for stage in _TIMED_STAGES},
        },
        "current_timings": {},
    }

    def audio_callback(indata, frames, time_info, status):
        # Wrapped whole: an exception escaping a sounddevice callback aborts the stream permanently
        # (paAbort).
        try:
            if status:
                hud.note(f"main input stream status: {status}")
            state["main_last_chunk"] = time.time()
            mono = indata[:, 0].copy()
            # Only hand the HUD one float: anything that blocks here drops audio frames.
            peak = float(np.abs(mono).max())
            hud.feed_level(peak)
            if peak > INPUT_SILENCE_FLOOR:
                state["signal_run"] += 1
                if state["signal_run"] >= INPUT_SIGNAL_FRAMES:
                    state["main_signal_at"] = time.time()
                    state["quiet_peak_lo"] = None
                    state["quiet_peak_hi"] = None
            else:
                state["signal_run"] = 0
                lo, hi = state["quiet_peak_lo"], state["quiet_peak_hi"]
                state["quiet_peak_lo"] = peak if lo is None else min(lo, peak)
                state["quiet_peak_hi"] = peak if hi is None else max(hi, peak)
            # After the health bookkeeping: that judges the raw device, and cancelled audio can be
            # far quieter. process() never raises; contained anyway so a broken contract still
            # queues the raw frame.
            try:
                mono = echo_canceller.process(mono)
            except Exception:
                _log_event("aec_process_error", traceback=traceback.format_exc())
            audio_q.put(mono)
        except Exception:
            _log_event("audio_callback_error", traceback=traceback.format_exc())

    def _create_stream():
        s = sd.InputStream(
            samplerate=SAMPLE_RATE,
            channels=1,
            dtype="float32",
            callback=audio_callback,
            blocksize=FRAME_SAMPLES,
        )
        s.start()
        return s

    stream = _create_stream()
    # Guards every open/close/reassignment of `stream` (listener reopen vs control-thread
    # pause/quit). Never _processing_lock: an LLM call can hold it ~30s and pause must not wait.
    # Unlocked, a resume could open a second concurrent capture stream.
    # See docs/decisions/audio-reliability.md
    _stream_lock = threading.Lock()

    def _drain_audio_queue() -> int:
        """Discard everything captured while something else was blocking.

        The speaking mute is evaluated at dequeue time and audio_q is unbounded, so a long LLM call
        banks frames (including Jarvis's own "One moment, sir") that VAD would otherwise hear as a
        new command.
        See docs/decisions/audio-reliability.md
        """
        dropped = 0
        try:
            while True:
                audio_q.get_nowait()
                dropped += 1
        except queue.Empty:
            pass
        if dropped:
            hud.note(f"dropped {dropped} stale audio frame(s)")
        return dropped

    def _record_stat(category: str, text: str, note: str = "", status: str = "ok") -> None:
        """Count one outcome for `jarvis stats` and log the per-utterance "outcome" event.

        Called at every meaningful exit of _handle_transcript. status "failed" files the count under
        "<category>_failed" so a failed dispatch is not counted as a success; "no_effect" stays
        under category.
        """
        stats = state["stats"]
        stats["total"] += 1
        effective_category = f"{category}_failed" if status == "failed" else category
        stats[effective_category] = stats.get(effective_category, 0) + 1
        stats["recent"].append({"ts": time.time(), "text": text, "category": effective_category, "note": note})
        hud.set_counters(
            cmds=(
                stats.get("fast_path", 0)
                + stats.get("fast_path_failed", 0)
                + stats.get("llm_action", 0)
                + stats.get("llm_action_failed", 0)
            ),
            llm=stats.get("llm_action", 0) + stats.get("llm_action_failed", 0) + stats.get("llm_chat", 0),
        )
        _log_event(
            "outcome",
            category=effective_category,
            text=text,
            note=note,
            status=status,
            timings={stage: round(seconds, 3) for stage, seconds in state["current_timings"].items()},
        )

    def _record_timing(stage: str, seconds: float) -> None:
        state["stats"]["timings"][stage].append(seconds)
        state["current_timings"][stage] = seconds

    def _restore_steady_state() -> None:
        """Put the display back to whatever the listener's actual mode implies.

        Push-to-talk has no mode transition of its own to hang a state change off, so the display
        would stay on RECORDING after every push-to-talk command.
        """
        if not state["enabled"]:
            hud.set_state(hud.OFFLINE)
        elif state["mode"] in ("session_listening", "session_recording"):
            hud.set_state(hud.DICTATING if state["dictating"] else hud.SESSION)
        elif whisper_model is None:
            hud.set_state(hud.ASLEEP)
        else:
            hud.set_state(hud.ARMED)

    def _reopen_input_stream(reason: str = "no callbacks arriving"):
        """Recover a main stream that went silent or frozen while it should be running.

        main_last_chunk is bumped up front so a repeat failure waits a full INPUT_WATCHDOG_SECONDS
        instead of being hammered every 0.5s. `reason` names the caller (watchdog: no callbacks;
        latch: frozen value).
        """
        nonlocal stream
        state["main_last_chunk"] = time.time()
        hud.line(f"Reopening the main listening stream ({reason}).", "warn")
        with _stream_lock:
            try:
                if stream is not None:
                    stream.stop()
                    stream.close()
            except Exception:
                pass
            stream = None
            if not state["enabled"]:
                # A pause landed during teardown: fail closed and leave the mic shut;
                # _set_enabled(True) reopens.
                return
            stream = _create_stream()
        # Audio either side of the gap is discontinuous: reset so openWakeWord/Silero don't read the
        # splice as speech.
        vad.reset()
        wake_model.reset()
        # main_signal_at is deliberately NOT stamped here: a reopen does not change when the device
        # last carried audio, and stamping it made the latch unlatch itself right after every
        # reopen.
        _drain_audio_queue()

    def _check_input_signal() -> None:
        """Detect a running capture stream that delivers only constant silence (a wedged device).

        The 5s watchdog only runs when the queue goes empty, so it never sees this; this runs on the
        chunk-consuming path. Latched: one log line and one reopen per silent spell, cleared when
        real audio returns. See INPUT_SILENCE_SECONDS.
        """
        if not state["enabled"]:
            return
        silent_for = time.time() - state["main_signal_at"]
        if silent_for <= INPUT_SILENCE_SECONDS:
            if state["input_silent"]:
                state["input_silent"] = False
                _log_event("input_signal_returned", silent_seconds=round(silent_for, 1))
                hud.line("Mic signal is back.", "ok")
                hud.end_flash()
                # Only clear if nothing else is blocking (e.g. a hotkey press); the routine gate
                # check re-asserts its own reason.
                _still_blocked = (
                    state["hotkey_active"]
                    or not state["enabled"]
                    or is_speaking()
                    or state["output_gated"]
                )
                if not _still_blocked:
                    hud.set_input_blocked(None)
            return
        if state["input_silent"]:
            return  # already latched, already reported, already reopened once

        lo, hi = state["quiet_peak_lo"], state["quiet_peak_hi"]
        if INPUT_SILENCE_CONSTANT_ONLY and (lo is None or hi is None or hi != lo):
            # Quiet but dithering: a live converter in a quiet room, the common case; treating it as
            # a fault reopened a healthy stream.
            return

        state["input_silent"] = True
        _log_event(
            "input_silent",
            seconds=round(silent_for, 1),
            floor=INPUT_SILENCE_FLOOR,
            frozen_at=lo,
        )
        hud.line(
            f"No mic signal for {silent_for:.0f}s -- the capture device is repeating one "
            "constant value, which means it is wedged, not merely quiet. Reopening once.",
            "warn",
        )
        hud.begin_flash(hud.ERROR)
        hud.set_input_blocked("NO MIC SIGNAL")
        _reopen_input_stream(reason="frozen capture device")

    def _aec_coverage() -> "tuple[bool, str]":
        # Own containment inside the gate's: a failure here must read as "not covering", never
        # "covering".
        try:
            return echo_canceller.coverage()
        except Exception:
            _log_event("aec_coverage_failed", traceback=traceback.format_exc())
            return False, "error"

    def _check_output_gate() -> bool:
        """True while the listener must ignore the mic because of system output.

        That means the default render endpoint is playing *and* echo cancellation isn't demonstrably
        covering it (AEC unavailable/off, converging, residual too loud, reference stopped). Fail
        closed. Kept apart from the combined skip condition because it must see the falling edge, to
        drain the backlog it caused; the other gates only block for seconds. See
        docs/decisions/system-output-aec.md
        """
        output_playing = output_monitor.is_output_playing()
        covering, aec_reason = _aec_coverage()
        gated = output_playing and not covering
        state["aec_reason"] = aec_reason
        aec_active = aec_reason not in ("unavailable", "off")
        now = time.time()

        def _announce_gate() -> None:
            # "converging" is the first second of every song and reply; announcing it would print a
            # pause/resume pair around nearly everything.
            if aec_reason != "converging" and not state["output_pause_announced"]:
                state["output_pause_announced"] = True
                if aec_active:
                    hud.line(f"System audio playing -- echo cancellation {aec_reason.replace('_', ' ')}, \"hey jarvis\" paused; Right Ctrl still works.", "dim")
                else:
                    hud.line("System audio playing -- \"hey jarvis\" is paused; Right Ctrl still works.", "dim")

        started_now = False
        if output_playing and not state["output_was_playing"]:
            started_now = True
            state["output_was_playing"] = True
            state["output_playing_since"] = now
            state["output_gated_seconds"] = 0.0
            state["output_pause_announced"] = False
            state["aec_on_announced"] = False
            state["aec_stats_logged_at"] = now
            _log_event("output_playing_started", gated=gated, aec=aec_reason)

        if gated:
            _announce_gate()
        if gated and not state["output_gated"]:
            state["output_gated"] = True
            state["output_gated_since"] = now
            if not started_now:
                _log_event("aec_coverage", covering=False, reason=aec_reason, **echo_canceller.stats())
        elif not gated and state["output_gated"]:
            state["output_gated"] = False
            state["output_gated_seconds"] += now - state["output_gated_since"]
            # Unlike is_speaking() (seconds) this gate can hold for a whole playlist: drain so
            # minutes of stale frames are not replayed in a burst.
            _drain_audio_queue()
            state["reset_acoustic"] = True
            if output_playing:
                _log_event("aec_coverage", covering=True, reason=aec_reason, **echo_canceller.stats())
                if not state["aec_on_announced"] and not is_speaking():
                    state["aec_on_announced"] = True
                    hud.line("System audio playing -- echo cancellation on, \"hey jarvis\" still works.", "dim")

        if not output_playing and state["output_was_playing"]:
            state["output_was_playing"] = False
            # Every stop, not just a gated one: with AEC covering, replies don't gate, and Silero
            # would carry the reply's residual into the next listen (see _is_session_speech). No
            # drain: covered frames were never held back.
            # See docs/decisions/system-output-aec.md
            state["reset_acoustic"] = True
            stopped = {
                "seconds": round(now - state["output_playing_since"], 1),
                "gated_seconds": round(state["output_gated_seconds"], 1),
            }
            if aec_active:
                stopped["aec"] = echo_canceller.stats()
            _log_event("output_playing_stopped", **stopped)
            if state["output_pause_announced"]:
                hud.line("System audio stopped -- listening again.", "dim")

        if output_playing and aec_active and now - state["aec_stats_logged_at"] >= AEC_STATS_LOG_SECONDS:
            state["aec_stats_logged_at"] = now
            _log_event("aec_stats", gated=gated, **echo_canceller.stats())
        return gated

    def _is_session_speech(chunk: np.ndarray, prob: float) -> bool:
        """Silero's verdict on one session frame, plus the echo floor while system output is playing.

        AEC residual (lyrics, dialogue) can still look like speech to Silero at
        VAD_SPEECH_THRESHOLD, but is not as loud as the user's near-field voice relative to the
        cancelled floor (echo_canceller.ECHO_ONSET_MARGIN_DB). Used for both onset and
        end-of-utterance. Fails closed: an error refuses the frame.
        """
        if prob < VAD_SPEECH_THRESHOLD:
            return False
        # Digital silence is never speech, whatever Silero says: after a faint residual then exact
        # zeros its state holds above threshold for 3-20 frames (a phantom recording after replies).
        # See docs/decisions/system-output-aec.md
        if float(np.max(np.abs(chunk))) <= INPUT_SILENCE_FLOOR:
            state["silent_rejected_frames"] += 1
            now = time.time()
            if now - state["silent_rejected_logged_at"] >= ECHO_REJECT_LOG_SECONDS:
                _log_event("silent_vad_rejected", frames=state["silent_rejected_frames"], mode=state["mode"])
                state["silent_rejected_frames"] = 0
                state["silent_rejected_logged_at"] = now
            return False
        if not state["output_was_playing"]:
            return True
        try:
            if echo_canceller.above_echo_floor(chunk):
                return True
        except Exception:
            _log_event("echo_floor_check_failed", traceback=traceback.format_exc())
        state["echo_rejected_frames"] += 1
        now = time.time()
        if now - state["echo_rejected_logged_at"] >= ECHO_REJECT_LOG_SECONDS:
            _log_event(
                "echo_onset_rejected",
                frames=state["echo_rejected_frames"],
                frame_dbfs=round(echo_canceller.dbfs(chunk), 1),
                floor_dbfs=echo_canceller.stats().get("floor_dbfs"),
                mode=state["mode"],
            )
            state["echo_rejected_frames"] = 0
            state["echo_rejected_logged_at"] = now
        return False

    # Opened once and kept running (a cold-opened device glitches its first chunk, possibly the
    # whole utterance). hotkey_pre_buffer rolls while the key is up so confirming a hold loses no
    # leading audio.
    hotkey_pre_buffer: "deque[np.ndarray]" = deque(maxlen=HOTKEY_PRE_BUFFER_FRAMES)

    def hotkey_callback(indata, frames, time_info, status):
        # Same unconditional guard as audio_callback; PTT is the manual override that must keep
        # working. No HUD writes or interrupt_speech() here (realtime thread): that work is in
        # _confirm_hotkey_hold.
        try:
            if status:
                hud.note(f"push-to-talk input stream status: {status}")
            state["hotkey_last_chunk"] = time.time()
            mono = indata[:, 0].copy()
            if state["hotkey_active"]:
                hud.feed_level(float(np.abs(mono).max()))
                state["hotkey_frames"].append(mono)
            else:
                hotkey_pre_buffer.append(mono)
        except Exception:
            _log_event("hotkey_callback_error", traceback=traceback.format_exc())

    hotkey_stream = sd.InputStream(
        samplerate=SAMPLE_RATE,
        channels=1,
        dtype="float32",
        callback=hotkey_callback,
        blocksize=FRAME_SAMPLES,
    )
    hotkey_stream.start()

    def _reopen_hotkey_stream():
        nonlocal hotkey_stream
        state["hotkey_last_chunk"] = time.time()
        hud.line("Push-to-talk stream looks stuck -- reopening.", "warn")
        try:
            hotkey_stream.stop()
            hotkey_stream.close()
        except Exception:
            pass
        hotkey_stream = sd.InputStream(
            samplerate=SAMPLE_RATE,
            channels=1,
            dtype="float32",
            callback=hotkey_callback,
            blocksize=FRAME_SAMPLES,
        )
        hotkey_stream.start()

    def _start_pause_unload() -> None:
        """Drop Whisper and the matcher after a pause, on a background thread.

        Off the control thread: the unload needs _processing_lock, which an in-flight LLM fallback
        can hold up to 30s, and blocking `jarvis pause` that long exceeded jarvisctl.py's 3s socket
        timeout.
        """

        def _run():
            try:
                with _processing_lock:
                    if state["enabled"]:
                        return
                    _unload_heavy_models()
            except Exception:
                _log_event("pause_unload_error", traceback=traceback.format_exc())

        threading.Thread(target=_run, name="pause-unload", daemon=True).start()

    def _start_resume_reload() -> None:
        """Quietly bring Whisper and the matcher back after a resume, on a background thread.

        Pause unloads them, so without this every resume landed in deep sleep. Silent: the load cue
        in _ensure_heavy_models_loaded would stack on "Back online, sir". Off the control thread so
        `jarvis resume` answers at once.
        """

        def _run():
            try:
                with _processing_lock:
                    if not state["enabled"] or whisper_model is not None:
                        return
                    _load_heavy_models()
                _restore_steady_state()
                _log_event("resume_reload")
            except Exception:
                # Daemon thread, nothing to catch it; recoverable, since the next utterance loads
                # the models (audibly).
                _log_event("resume_reload_error", traceback=traceback.format_exc())

        threading.Thread(target=_run, name="resume-reload", daemon=True).start()

    def _set_enabled(enabled: bool):
        """Close or reopen the main always-on session-listening stream.

        Push-to-talk's own stream (hotkey_stream) is deliberately left running either way: it is the
        manual override that works while paused, and reopening it per press reintroduces the
        cold-open glitch. The Windows mic-in-use indicator can therefore stay lit while paused; the
        wake-word/session path is stopped.
        """
        nonlocal stream
        # Lock-free on purpose; order matters: "enabled" is written FIRST, before "mode". The
        # listener writes mode under _processing_lock only if still enabled, so both agree on
        # "wake". Locking here would block pause behind a ~30s LLM call.
        # See docs/decisions/listening-sessions.md
        state["enabled"] = enabled
        if enabled:
            state["mode"] = "wake"
            state["dictating"] = False
            state["last_activity"] = time.time()
            # Stamped before the stream is created (here and main_signal_at below): otherwise the 5s
            # watchdog and silence check judge against a pre-pause timestamp and tear down or latch
            # the new stream.
            state["main_last_chunk"] = time.time()
            state["main_signal_at"] = time.time()
            if state["input_silent"]:
                # A fresh stream, not a recovery _check_input_signal observed: without this a
                # latched wedge leaves the ERROR flash stuck through the resume.
                hud.end_flash()
                hud.set_input_blocked(None)
            state["input_silent"] = False
            state["signal_run"] = 0
            state["quiet_peak_lo"] = None
            state["quiet_peak_hi"] = None
            # Same reason: a pause spanning music would resume believing output was playing and fire
            # a spurious drain; only this edge bookkeeping can go stale.
            state["output_was_playing"] = False
            state["output_gated"] = False
            with _stream_lock:
                if stream is None:
                    stream = _create_stream()
            _drain_audio_queue()
            # Flagged, not reset here: both models are driven by the listener thread, and a reset
            # from this one would race an in-flight predict(). The pause gap is discontinuous audio.
            state["reset_acoustic"] = True
            _restore_steady_state()
            speak(phrases.pick("resume"))
            _start_resume_reload()
            _start_llm_prewarm("resume")  # safety net; see _ensure_heavy_models_loaded
        else:
            hud.set_state(hud.OFFLINE)
            # The privacy-relevant half, and the only synchronous one: the mic is shut before this
            # returns. _stream_lock guards only quick PortAudio calls, so it does not bring back the
            # pause-behind-LLM wait.
            with _stream_lock:
                if stream is not None:
                    stream.stop()
                    stream.close()
                    stream = None
            state["mode"] = "wake"
            state["dictating"] = False
            _drain_audio_queue()
            speak(phrases.pick("pause"))
            _start_pause_unload()

    # Serializes whisper_model/matcher/llm_intent between the PTT worker and the wake-word listener.
    # Reentrant: _set_enabled's unload can run from inside an already-locked _process().
    _processing_lock = threading.RLock()

    # Domain vocabulary Whisper otherwise biases away from ("chrome" -> "room"); hotwords go into the
    # decoder prompt as tokens. Deliberately NO repo/project names: obscure hotwords
    # come back as hallucinated transcript from near-silence.
    # See docs/decisions/transcription.md
    TRANSCRIBE_HOTWORDS = (
        "Chrome Discord Visual Studio Code VS Code File Explorer Settings Spotify "
        "local disk D desktop virtual desktop next desktop previous desktop "
        "minimize focus switch open close laptop monitor screen "
        "how many windows"
    )

    # Seed-promotion confidence (LOW_CONFIDENCE_*); the transcript gate uses _REJECT_* above
    # (currently identical values, tunable independently).
    LOW_CONFIDENCE_NO_SPEECH_PROB = 0.6
    LOW_CONFIDENCE_AVG_LOGPROB = -1.0

    # Peak-normalization gain cap: real speech rarely needs more than 3-4x; uncapped, room noise
    # (peak ~0.01) was amplified ~100x. See docs/decisions/transcription.md
    _MAX_NORMALIZE_GAIN = 8.0

    def _transcribe(audio: np.ndarray) -> "tuple[str, bool, dict]":
        abs_audio = np.abs(audio)
        peak = np.max(abs_audio)
        clipped_fraction = float(np.mean(abs_audio >= _CLIP_SAMPLE_FLOOR))
        if peak > 1e-4:
            gain = min(1.0 / peak, _MAX_NORMALIZE_GAIN)
            audio = audio * gain
        segments, _ = whisper_model.transcribe(
            audio,
            language="en",
            beam_size=5,
            # Single beam-search pass, no temperature-fallback ladder (it re-runs the whole beam
            # search on noisy short audio: 42+ s vs ~2.5s); condition_on_previous_text=False removes
            # its driver.
            temperature=0.0,
            condition_on_previous_text=False,
            vad_filter=False,
            hotwords=TRANSCRIBE_HOTWORDS,
            without_timestamps=True,
        )
        segments = list(segments)
        text = " ".join(seg.text.strip() for seg in segments).strip()
        confident = bool(segments) and all(
            seg.no_speech_prob < LOW_CONFIDENCE_NO_SPEECH_PROB and seg.avg_logprob > LOW_CONFIDENCE_AVG_LOGPROB
            for seg in segments
        )
        quality = {
            "no_speech_prob": max((seg.no_speech_prob for seg in segments), default=1.0),
            "avg_logprob": min((seg.avg_logprob for seg in segments), default=-999.0),
            "compression_ratio": max((seg.compression_ratio for seg in segments), default=0.0),
            "max_temperature": max((seg.temperature for seg in segments), default=0.0),
            "n_segments": len(segments),
            "peak": float(peak),
            "clipped_fraction": clipped_fraction,
        }
        return text, confident, quality

    def _handle_transcript(text: str, confident: bool, quality: dict, via_session: bool) -> bool:
        """Guarantee the open-ended "thinking" flash is released on every return path of the inner
        handler.
        """
        try:
            return _handle_transcript_inner(text, confident, quality, via_session)
        finally:
            hud.end_flash()

    def _handle_transcript_inner(text: str, confident: bool, quality: dict, via_session: bool) -> bool:
        """Returns True if this call should close an open session."""
        state["last_activity"] = time.time()

        if not text:
            hud.line("Nothing intelligible there.", "dim")
            _record_stat("empty", text)
            return False

        # Clipping check before interpreting the text: a full-scale peak means the capture path
        # saturated, which only the Windows input level/boost fixes. Informational and looser than
        # _REJECT_CLIP_FRACTION: one loud sample isn't structural clipping; a run of them in the log
        # is the finding.
        if quality.get("peak", 0.0) >= _CLIPPING_PEAK:
            _log_event(
                "input_clipped",
                text=text,
                peak=quality.get("peak", 0.0),
                clipped_fraction=quality.get("clipped_fraction", 0.0),
            )
            hud.note(
                f"input clipped (peak {quality.get('peak', 0.0):.3f}, "
                f"{quality.get('clipped_fraction', 0.0):.0%} of samples) -- "
                "check the Windows mic level/boost"
            )

        _log_event("transcript", text=text, confident=confident, **quality)

        hud.utterance(text)

        # Dictation: session utterances only (push-to-talk stays a one-off channel and escape
        # hatch). Typed verbatim via keyboard.write and never matched, so narrated "open chrome"
        # can't execute; ended only by _DICTATION_STOP_PHRASES.
        if state["dictating"] and via_session:
            if _is_dictation_stop_phrase(text):
                state["dictating"] = False
                hud.resolve("dictation ended")
                earcons.play("dictation_off")
                speak(phrases.pick("dictation_stop"))
                _record_stat("meta", text, "dictation_stop")
                return False
            keyboard.write(text + " ")
            hud.resolve("typed verbatim")
            _record_stat("dictated", text)
            return False

        # A bare wake word mid-session means "hey jarvis" was said again: acknowledge at once
        # instead of a multi-second LLM call that answers with a generic hello. via_session only.
        # See docs/decisions/listening-sessions.md
        if via_session and _normalize_transcript(text) in _WAKE_ECHO_PHRASES:
            hud.resolve("already listening")
            speak(phrases.pick("already_listening"))
            _log_event("wake_echo_in_session", text=text)
            _record_stat("meta", text, "wake_echo")
            return False

        # A named place is an exact lookup tried before the embedder, which can't tell sibling
        # names ("c drive"/"d drive") apart. See docs/decisions/places.md.
        _t0 = time.perf_counter()
        place_label = places.resolve(text)
        result = MatchResult(place_label, 1.0, None) if place_label else matcher.match(text)
        _record_timing("match", time.perf_counter() - _t0)

        # Social-intent acoustic gate (see _ACOUSTICALLY_GATED_SEEDS): the acoustic-only helper,
        # because the full check would reject every gated seed via the denylist. Silent on
        # rejection: no cue, reply or resolve line (the heard line still prints).
        if result.intent is not None and result.closest_seed in _ACOUSTICALLY_GATED_SEEDS:
            reject_reason = _acoustic_reject_reason(quality)
            if reject_reason is not None:
                _log_event(
                    "social_intent_rejected",
                    text=text,
                    intent=result.intent,
                    seed=result.closest_seed,
                    reason=reject_reason,
                    **quality,
                )
                _record_stat("rejected", text, f"social:{reject_reason}")
                return False

        if result.intent == "disable_listening":
            if via_session:
                hud.resolve("session closed")
                earcons.play("session_close")
                speak(phrases.pick("session_close"))
                state["dictating"] = False  # never carry into the next session
                _record_stat("meta", text, "session_close")
                return True
            _set_enabled(False)
            hud.resolve('mic off ' + DOT + ' hold the hotkey and say "start listening" to return')
            earcons.play("session_close")
            _record_stat("meta", text, "pause")
            return False
        if result.intent == "enable_listening":
            if state["enabled"]:
                # Nothing to resume mid-conversation ("wake up"/"start listening" are ordinary
                # things to say): acknowledge instead of a full resume that re-arms the HUD.
                hud.resolve("already listening")
                speak(phrases.pick("already_listening"))
                _record_stat("meta", text, "resume_noop")
                return False
            _set_enabled(True)
            hud.resolve("back online")
            _record_stat("meta", text, "resume")
            return False

        # Meta intents with no entry in actions.py; before the off-duty check because a push-to-talk
        # utterance while paused is deliberate.
        if result.intent == "social_thanks":
            hud.resolve("acknowledged")
            speak(phrases.pick("social_thanks_reply"))
            _record_stat("meta", text, "social_thanks")
            return False
        if result.intent == "social_ack":
            hud.resolve("acknowledged")
            speak(phrases.pick("social_ack_reply"))
            _record_stat("meta", text, "social_ack")
            return False

        if not state["enabled"]:
            hud.resolve("off duty", "warn")
            earcons.play("decline")
            speak(phrases.pick("off_duty"))
            _record_stat("off_duty", text)
            return False

        via_llm = False
        llm_seconds = 0.0
        llm_cold = False
        if result.intent == "start_dictation":
            parsed = {"action": "start_dictation", "app": "none", "direction": "none", "repo": ""}
        else:
            parsed = parse_fast_path_intent(result.intent) if result.intent else None

        # Interrogative guard, fast-path half: discard a question-shaped fast-path match so the LLM
        # gets a real shot. Tracked separately so the later "nothing wired up" message (a plumbing
        # gap) doesn't fire for this deliberate override.
        _interrogative_override = parsed is not None and _is_dangerous_interrogative_match(parsed["action"], text)
        if _interrogative_override:
            parsed = None

        if parsed is None and (result.intent is None or _interrogative_override):
            reject_reason = _should_reject_transcript(text, quality)
            if reject_reason is not None:
                _output_playing = bool(state["output_was_playing"])
                _enforced = gate_enforced(_output_playing)
                _log_event(
                    "transcript_rejected" if _enforced else "transcript_would_reject",
                    text=text,
                    reason=reject_reason,
                    enforced=_enforced,
                    output_playing=_output_playing,
                    **quality,
                )
                if _enforced:
                    hud.resolve("didn't catch that " + DOT + " ignored", "dim")
                    hud.note(
                        f"rejected: {reject_reason} {DOT} no_speech={quality['no_speech_prob']:.2f} "
                        f"logprob={quality['avg_logprob']:.2f} cr={quality['compression_ratio']:.2f}"
                    )
                    if not via_session:
                        earcons.play("decline")
                    _record_stat("rejected", text, reject_reason)
                    return False

            # Fast match couldn't place this: fall back to the local LLM (usually warm via prewarm;
            # llm_cold records a cold prefill). The spoken cue goes out first so a slow fallback
            # doesn't read as unresponsive.
            hud.begin_flash(hud.THINKING)
            hud.pending("consulting local model", spinner=True)
            speak(phrases.pick("thinking"))
            llm_cold = llm_intent.call_count() == 0
            screen_context = llm_screen_context() if _looks_deictic(text) else None
            _t0 = time.perf_counter()
            parsed = llm_intent.infer(text, context_app=state["last_app"], screen_context=screen_context)
            llm_seconds = time.perf_counter() - _t0
            _record_timing("llm", llm_seconds)
            via_llm = True

            if parsed is not None and parsed["action"] == "no_match":
                hud.resolve(f"didn't catch that {DOT} local llm declined  {llm_seconds:.1f}s", "dim")
                if not via_session:
                    earcons.play("decline")
                _record_stat("rejected", text, "llm_abstain")
                return False

        if parsed is not None and parsed["action"] == "start_dictation":
            if not via_session:
                hud.resolve("dictation needs an open conversation", "warn")
                earcons.play("decline")
                speak(phrases.pick("dictation_declined"))
                _record_stat("meta", text, "dictation_declined")
                return False
            state["dictating"] = True
            hud.resolve("dictation started")
            earcons.play("dictation_on")
            speak(phrases.pick("dictation_start"))
            _record_stat("meta", text, "dictation_start")
            return False

        if parsed is not None:
            rerouted = reroute_screen_move(parsed, text)
            if rerouted is not parsed:
                hud.note(f"rerouted {parsed['action']} -> move_to_monitor (named a screen)")
                parsed = rerouted

        # Checked on the resolved action so a number slipping through the LLM path (its schema only
        # expresses next/previous) is also declined. See docs/decisions/intent-resolution.md
        text_lower_words = text.lower().split()
        _has_number = any(c.isdigit() for c in text) or any(w.strip(".,!?") in _NUMBER_WORDS for w in text_lower_words)
        if parsed is not None and parsed["action"] == "switch_desktop" and _has_number:
            hud.resolve("declined " + DOT + " numbered desktop", "warn")
            earcons.play("decline")
            speak(phrases.pick("desktop_number_declined"))
            _record_stat("declined", text, "desktop_number")
            return False

        if parsed is not None and parsed["action"] == "switch_desktop" and _looks_like_a_move_request(text):
            hud.resolve("declined " + DOT + " move not supported", "warn")
            earcons.play("decline")
            speak(phrases.pick("move_window_declined"))
            _record_stat("declined", text, "move_not_supported")
            return False

        # Interrogative guard, final half: catches what the LLM resolved to, and the case where the
        # fast-path override fired but result.intent was None.
        if parsed is not None and _is_dangerous_interrogative_match(parsed["action"], text):
            hud.resolve("declined " + DOT + " sounded like a question", "warn")
            earcons.play("decline")
            speak(phrases.pick("declined_question"))
            _record_stat("declined", text, "interrogative")
            return False

        if parsed is not None and parsed["action"] == "none":
            reply = parsed["reply"].strip() or phrases.pick("no_match")
            hud.resolve(f"chat {DOT} local llm  {llm_seconds:.1f}s")
            hud.reply(reply)
            speak(reply)
            _record_stat("llm_chat", text, reply[:40])
            return False

        if parsed is None:
            if result.intent is not None:
                hud.resolve(f'matched "{result.intent}" but nothing is wired up for it', "warn")
                earcons.play("error")
            else:
                hud.resolve("no match", "warn")
                earcons.play("decline")
                speak(phrases.pick("no_match"))
            _record_stat("no_match", text)
            return False

        if via_llm:
            if confident:
                seed_promotion.log_llm_resolution(text, parsed)
            else:
                hud.note("low-confidence transcript -- not logged as a seed-promotion candidate")
            target = parsed["app"] if parsed["app"] != "none" else parsed["direction"]
            detail = f" {DOT} {target}" if target and target != "none" else ""
            hud.resolve(f"{parsed['action']}{detail}   local llm  {llm_seconds:.1f}s")
        else:
            label = result.intent.replace(":", f" {DOT} ", 1)
            hud.resolve(f"{label}   {result.score:.2f} {hud.confidence_bar(result.score)}")
        hud.note(f"parsed: {parsed}")
        _log_event(
            "resolved",
            text=text,
            via_llm=via_llm,
            parsed=parsed,
            score=None if via_llm else round(result.score, 3),
            llm_seconds=round(llm_seconds, 2) if via_llm else None,
            llm_cold=llm_cold if via_llm else None,
        )

        if parsed["action"] in (
            "focus_or_launch_app",
            "minimize_app",
            "maximize_app",
            "count_app_windows",
        ) and parsed["app"] != "none":
            # The LLM's app list has no folder keys; "it" after a folder means its Explorer window.
            state["last_app"] = "file_explorer" if parsed["app"] in places.FOLDERS else parsed["app"]
        elif parsed["action"] == "focus_vscode_repo":
            state["last_app"] = "vscode"

        # "understood" fires before dispatch: earcons exist to hide latency (a cold launch can take
        # ~5s). The outcome earcon follows; success stays silent since the spoken reply carries it.
        earcons.play("understood")
        # Steady for the whole dispatch; hud.reply()'s flash below replaces the flash slot, so no
        # matching end_flash().
        hud.begin_flash(hud.ACTING)
        _t0 = time.perf_counter()
        outcome = dispatch_llm_action(parsed, text)
        _record_timing("action", time.perf_counter() - _t0)
        hud.reply(outcome.text, ok=(outcome.status != "failed"))
        speak(outcome.text)
        if outcome.status == "no_effect":
            earcons.play("no_effect")
        elif outcome.status == "failed":
            earcons.play("error")
        _record_stat("llm_action" if via_llm else "fast_path", text, parsed["action"], status=outcome.status)
        return False

    # --- push-to-talk: its own independent stream, always available ---
    # Hold confirmation runs on a threading.Timer thread: not on_press (fires once) and not
    # hotkey_callback (realtime audio thread). A small lock, never _processing_lock, serializes it
    # against on_release (keyboard's thread).
    # See docs/decisions/push-to-talk.md
    _hotkey_confirm_lock = threading.Lock()
    _hotkey_timer_holder = {"timer": None}

    def _confirm_hotkey_hold():
        with _hotkey_confirm_lock:
            if state["hotkey_pressed_at"] is None:
                return  # released (or raced by on_release) before this fired
            if is_speaking():
                # Barge-in: a confirmed press cuts off the reply; a held physical key is
                # unambiguously the user, not an echo (the session listener is muted while
                # speaking).
                interrupt_speech()
                hud.line("Cutting myself off.", "dim")
            state["last_activity"] = time.time()
            # Seeded from the rolling pre-buffer so the confirm delay doesn't clip speech.
            # hotkey_active flips BEFORE touching the pre-buffer so the lock-free hotkey_callback
            # stops routing into it; not airtight (one 80ms frame can be lost), accepted like
            # hud.feed_level.
            state["hotkey_active"] = True
            state["hotkey_frames"] = list(hotkey_pre_buffer)
            hotkey_pre_buffer.clear()
            hud.set_state(hud.RECORDING)
            hud.line("All ears.", "dim")

    def on_press(_event):
        if state["hotkey_pressed_at"] is not None:
            return  # OS auto-repeat while already held -- not a new press
        state["hotkey_pressed_at"] = time.time()
        timer = threading.Timer(HOTKEY_HOLD_THRESHOLD_SECONDS, _confirm_hotkey_hold)
        timer.daemon = True
        _hotkey_timer_holder["timer"] = timer
        timer.start()

    def on_release(_event):
        with _hotkey_confirm_lock:
            state["hotkey_pressed_at"] = None
            timer = _hotkey_timer_holder["timer"]
            if timer is not None:
                timer.cancel()  # best-effort -- if _confirm_hotkey_hold already started, this is a no-op
                _hotkey_timer_holder["timer"] = None
            if not state["hotkey_active"]:
                return
        state["hotkey_active"] = False
        if not state["hotkey_frames"]:
            _restore_steady_state()
            hud.line("Dead air -- didn't catch a thing.", "dim")
            _log_event("hotkey_no_speech", reason="no_frames", peak=0.0)
            return

        frames = state["hotkey_frames"]
        # Gate on VAD, not Whisper: with TRANSCRIBE_HOTWORDS, near-silent audio transcribes as
        # literal hotword fragments.
        hotkey_vad.reset()
        if not any(hotkey_vad.speech_prob(f) >= VAD_SPEECH_THRESHOLD for f in frames):
            _restore_steady_state()
            hud.line("Held the key, but didn't catch actual speech.", "dim")
            _log_event(
                "hotkey_no_speech",
                reason="vad_gate",
                peak=round(max(float(np.abs(f).max()) for f in frames), 6),
                frames=len(frames),
            )
            return
        audio = np.concatenate(frames)

        # keyboard dispatches on_press/on_release from one shared thread; running transcription
        # inline would block a quick follow-up press, so the slow part is a worker thread.
        def _process(audio=audio):
            try:
                with _processing_lock:
                    _ensure_heavy_models_loaded()
                    hud.begin_flash(hud.THINKING)
                    state["current_timings"] = {}
                    _t0 = time.perf_counter()
                    text, confident, quality = _transcribe(audio)
                    _record_timing("transcribe", time.perf_counter() - _t0)
                    _handle_transcript(text, confident, quality, via_session=False)
            except Exception:
                _log_event("hotkey_error", traceback=traceback.format_exc())
                hud.line("Hit a snag processing that.", "warn")
                hud.note(traceback.format_exc())
                earcons.play("error")
                speak(phrases.pick("stumbled"))
            finally:
                _restore_steady_state()
                # Using the hotkey is using Jarvis: renew the conversation's idle countdown;
                # listener_loop owns the counter and consumes this flag.
                state["renew_session"] = True

        threading.Thread(target=_process, daemon=True).start()

    keyboard.on_press_key(HOTKEY, on_press)
    keyboard.on_release_key(HOTKEY, on_release)

    # --- wake word + session listener thread ---
    # Modes: "wake" (wake word only), "session_listening" (waiting for an utterance),
    # "session_recording" (until silence).
    def listener_loop():
        state["mode"] = "wake"
        command_frames: list[np.ndarray] = []
        silence_run = 0
        frame_count = 0
        session_silence_run = 0
        speech_onset_run = 0
        pre_buffer: "deque[np.ndarray]" = deque(maxlen=PRE_BUFFER_FRAMES)

        while not state["stop"]:
            # Stamped before the blocking get so a thread parked on an empty queue reads alive; a
            # genuinely long block lets it go stale (LISTENER_STALL_SECONDS).
            state["listener_beat"] = time.time()
            try:
                chunk = audio_q.get(timeout=0.5)
            except queue.Empty:
                # Watchdog: a healthy stream's callback fires continuously, so no chunk means the
                # device broke. Own try/except so a failed reopen can't kill this thread.
                try:
                    now = time.time()
                    if state["enabled"] and now - state["main_last_chunk"] > INPUT_WATCHDOG_SECONDS:
                        _reopen_input_stream()
                    if not state["hotkey_active"] and now - state["hotkey_last_chunk"] > INPUT_WATCHDOG_SECONDS:
                        _reopen_hotkey_stream()
                except Exception:
                    _log_event("stream_recovery_failed", traceback=traceback.format_exc())
                    hud.line("Couldn't recover an input stream -- will keep trying.", "warn")
                    hud.note(traceback.format_exc())
                # Also evaluated on this path: the gate depends on the speakers, not the mic, and
                # this branch is reached exactly when the mic is wedged or paused.
                try:
                    _check_output_gate()
                except Exception:
                    _log_event("output_gate_check_failed", traceback=traceback.format_exc())
                    hud.note(traceback.format_exc())
                continue

            # Before the guards below, so a stuck hotkey_active/is_speaking() can't `continue` past
            # it forever. Own try/except: a failed reopen must not kill the listener thread.
            try:
                _check_input_signal()
            except Exception:
                _log_event("input_signal_check_failed", traceback=traceback.format_exc())
                hud.note(traceback.format_exc())

            # Deep-sleep idle unload lives here, not in "wake" dispatch, so a long playlist (output
            # gate held) can't pin the models. Everything between the queue read and the main try
            # runs OUTSIDE crash containment and needs its own try/except.
            # See docs/decisions/audio-reliability.md
            try:
                if (
                    state["mode"] == "wake"
                    and whisper_model is not None
                    and time.time() - state["last_activity"] > DEEP_SLEEP_IDLE_SECONDS
                ):
                    # Same lock as the transcription paths: unloading under an in-flight
                    # transcribe() would crash it with a null model.
                    with _processing_lock:
                        _unload_heavy_models()
                    hud.set_state(hud.ASLEEP)
                    earcons.play("sleep")
                    speak(phrases.pick("sleep"))
                    _log_event("deep_sleep")
            except Exception:
                _log_event("deep_sleep_failed", traceback=traceback.format_exc())
                hud.note(traceback.format_exc())

            # System-output gate (see _check_output_gate). Contained because it runs outside the
            # main try; on error it fails to "not gated" so the listener keeps working.
            # See docs/decisions/system-output-aec.md
            try:
                output_gated = _check_output_gate()
            except Exception:
                output_gated = False
                _log_event("output_gate_check_failed", traceback=traceback.format_exc())
                hud.note(traceback.format_exc())

            # Mute while push-to-talk is held and while Jarvis speaks (the always-on listener would
            # hear its own replies). Push-to-talk is deliberately exempt from output_gated: talking
            # over music must keep working.
            _speaking_now = is_speaking()
            if state["hotkey_active"] or not state["enabled"] or _speaking_now or output_gated:
                # Persistent status-strip reason; priority: wedged mic (never overwritten or cleared
                # by the others) > paused > push-to-talk held > speaking > system audio.
                if state["input_silent"]:
                    pass
                elif not state["enabled"]:
                    hud.set_input_blocked("paused")
                elif state["hotkey_active"]:
                    hud.set_input_blocked("push-to-talk held")
                elif _speaking_now:
                    hud.set_input_blocked("speaking")
                else:
                    hud.set_input_blocked("system audio playing")

                _now = time.time()
                if state["gate_blocked_since"] is None:
                    state["gate_blocked_since"] = _now
                elif (
                    not state["gate_blocked_logged"]
                    and _now - state["gate_blocked_since"] > LISTENER_GATE_STUCK_SECONDS
                ):
                    state["gate_blocked_logged"] = True
                    _log_event(
                        "listener_gate_stuck",
                        seconds=round(_now - state["gate_blocked_since"], 1),
                        hotkey_active=bool(state["hotkey_active"]),
                        paused=not state["enabled"],
                        speaking=bool(_speaking_now),
                        output_gated=bool(output_gated),
                        output_playing=bool(state["output_was_playing"]),
                        aec=state["aec_reason"],
                    )
                    hud.note(
                        f"wake-word detection gated for "
                        f"{_now - state['gate_blocked_since']:.0f}s "
                        f"(hotkey={state['hotkey_active']} paused={not state['enabled']} "
                        f"speaking={_speaking_now} output={output_gated} aec={state['aec_reason']})"
                    )
                continue
            if state["gate_blocked_since"] is not None:
                state["gate_blocked_since"] = None
                state["gate_blocked_logged"] = False
                if not state["input_silent"]:
                    hud.set_input_blocked(None)

            if state["renew_session"]:
                state["renew_session"] = False
                session_silence_run = 0

            if state["reset_acoustic"]:
                state["reset_acoustic"] = False
                vad.reset()
                wake_model.reset()
                speech_onset_run = 0
                session_silence_run = 0
                pre_buffer.clear()

            try:
                if state["mode"] == "wake":
                    # np.clip is NOT optional (echo_canceller._to_int16 is the other int16 site and
                    # clips too): float32 capture can overshoot [-1, 1] (APO gain/AGC). astype(np.int16)
                    # wraps instead of saturating (1.05 -> -31131, opposite polarity), distorting
                    # the loudest part of "hey jarvis" (push-to-talk never converts).
                    # See docs/decisions/listening-sessions.md
                    chunk_i16 = (np.clip(chunk, -1.0, 1.0) * 32767).astype(np.int16)
                    scores = wake_model.predict(chunk_i16)
                    _wake_score = scores.get(WAKE_WORD, 0.0)
                    if _wake_score > state["wake_best_score"]:
                        state["wake_best_score"] = _wake_score
                    if time.time() - state["wake_window_started"] >= WAKE_NEAR_MISS_WINDOW_SECONDS:
                        if WAKE_NEAR_MISS_FLOOR <= state["wake_best_score"] <= WAKE_THRESHOLD:
                            _log_event(
                                "wake_near_miss",
                                best_score=round(float(state["wake_best_score"]), 4),
                                threshold=WAKE_THRESHOLD,
                                window_seconds=WAKE_NEAR_MISS_WINDOW_SECONDS,
                                output_playing=bool(state["output_was_playing"]),
                                aec=state["aec_reason"],
                            )
                        state["wake_best_score"] = 0.0
                        state["wake_window_started"] = time.time()
                    if _wake_score > WAKE_THRESHOLD:
                        # The HUD flips to SESSION the instant the wake word is detected (mode follows
                        # after model load): a blocking earcon here once froze this (the only thread
                        # reading audio_q) behind tts._playback_lock. The earcon is fire-and-forget.
                        # See docs/decisions/listening-sessions.md
                        hud.set_state(hud.SESSION)
                        earcons.play("wake")
                        _ensure_heavy_models_loaded()
                        state["last_activity"] = time.time()
                        hud.line('Session open -- say "power down" when you\'re done.', "system")
                        _log_event(
                            "wake_triggered",
                            score=round(float(_wake_score), 4),
                            output_playing=bool(state["output_was_playing"]),
                            aec=state["aec_reason"],
                        )
                        state["wake_best_score"] = 0.0
                        state["wake_window_started"] = time.time()
                        state["mode"] = "session_listening"
                        state["dictating"] = False  # a fresh session never starts already dictating
                        session_silence_run = 0
                        speech_onset_run = 0
                        pre_buffer.clear()
                        vad.reset()
                        wake_model.reset()
                        # The spoken cue gives an unambiguous "now" to speak after (the wake score
                        # lands a beat after the phrase ends); is_speaking() mutes the listener
                        # meanwhile.
                        speak(phrases.pick("session_open"))

                elif state["mode"] == "session_listening":
                    pre_buffer.append(chunk)
                    prob = vad.speech_prob(chunk)
                    if _is_session_speech(chunk, prob):
                        session_silence_run = 0
                        speech_onset_run += 1
                        if speech_onset_run >= SPEECH_ONSET_FRAMES:
                            state["mode"] = "session_recording"
                            hud.set_state(hud.RECORDING)
                            command_frames = list(pre_buffer)
                            silence_run = 0
                            frame_count = len(command_frames)
                            speech_onset_run = 0
                    else:
                        speech_onset_run = 0
                        session_silence_run += 1
                        if session_silence_run >= SESSION_IDLE_TIMEOUT_FRAMES:
                            hud.line("Quiet for a while -- closing the session.", "dim")
                            earcons.play("session_close")
                            speak(phrases.pick("session_timeout"))
                            _log_event("session_idle_closed", seconds=SESSION_IDLE_TIMEOUT_FRAMES * FRAME_SECONDS)
                            hud.set_state(hud.ARMED)
                            state["mode"] = "wake"
                            state["dictating"] = False
                            wake_model.reset()

                elif state["mode"] == "session_recording":
                    command_frames.append(chunk)
                    frame_count += 1

                    prob = vad.speech_prob(chunk)
                    silence_run = 0 if _is_session_speech(chunk, prob) else silence_run + 1

                    if silence_run >= SILENCE_HANG_FRAMES or frame_count >= MAX_COMMAND_FRAMES:
                        audio = np.concatenate(command_frames)
                        with _processing_lock:
                            _ensure_heavy_models_loaded()  # defense in depth
                            hud.begin_flash(hud.THINKING)
                            state["current_timings"] = {}
                            _t0 = time.perf_counter()
                            text, confident, quality = _transcribe(audio)
                            _record_timing("transcribe", time.perf_counter() - _t0)
                            vad.reset()
                            should_close = _handle_transcript(text, confident, quality, via_session=True)
                            # Inside the lock, and failing closed on a pause that landed meanwhile:
                            # dedented, this write raced _set_enabled's mode reset and a later
                            # resume reopened a conversation nobody opened.
                            # See docs/decisions/listening-sessions.md
                            if should_close or not state["enabled"]:
                                state["mode"] = "wake"
                            else:
                                state["mode"] = "session_listening"
                        _restore_steady_state()
                        # Everything captured while the lock was held is stale; drain it so the
                        # lifted is_speaking() mute can't let Jarvis transcribe its own "One moment,
                        # sir" (see _drain_audio_queue).
                        _drain_audio_queue()
                        session_silence_run = 0
                        speech_onset_run = 0
                        pre_buffer.clear()
                        if state["mode"] == "wake":
                            wake_model.reset()
            except Exception:
                # Containment: an uncaught exception here would kill the listener thread silently
                # while status keeps saying "armed". Log, speak, reset to a known-good state. See
                # docs/decisions/audio-reliability.md
                _log_event("listener_error", traceback=traceback.format_exc())
                hud.line("Hit a snag there -- picking back up.", "warn")
                hud.note(traceback.format_exc())
                earcons.play("error")
                speak(phrases.pick("stumbled"))
                hud.set_state(hud.ARMED)
                state["mode"] = "wake"
                state["dictating"] = False
                session_silence_run = 0
                speech_onset_run = 0
                pre_buffer.clear()
                vad.reset()
                wake_model.reset()

    listener_thread = threading.Thread(target=listener_loop, daemon=True)
    listener_thread.start()

    # Delayed so the LLM import and ~13-27s prefill don't compete for the 4 physical cores with the
    # listener and Piper's boot announcement (the import is in the background, so time-to-armed is
    # unaffected).
    # See docs/decisions/llm-latency.md
    _start_llm_prewarm("boot", delay=2.0)

    def _shutdown():
        state["stop"] = True
        # _stream_lock: the listener's watchdog reopen can run concurrently (state["stop"] is only
        # checked at the top of its loop) and start() a stream we are closing.
        with _stream_lock:
            if stream is not None:
                stream.stop()
                stream.close()
        hotkey_stream.stop()
        hotkey_stream.close()
        output_monitor.stop()
        # After the main stream is closed, so no callback is mid-process() when the canceller is
        # released.
        echo_canceller.stop()
        timers.stop()
        try:
            save_current_layout()
        except Exception:
            _log_event("save_layout_failed", traceback=traceback.format_exc())
        # Both directions: release every audio handle before the slow model teardown below; on the
        # sleep-triggered quit this races Windows suspending the audio stack.
        close_tts_output()
        keyboard.unhook_all()
        # Drop the GGUF here, while the interpreter is alive: collected at exit, Llama.__del__
        # prints a harmless but crash-looking TypeError.
        llm_intent.unload()

    def _announce_and_shutdown(silent: bool = False):
        hud.set_state(hud.DORMANT)
        if silent:
            # The sleep-triggered quit takes this path: it fires on Kernel-Power 42, after Windows
            # began suspending, so seconds of blocking audio can straddle the suspend.
            # See docs/decisions/control-lifecycle.md and scheduler/README.md
            _log_event("shutdown_silent", reason="sleep")
            _shutdown()
            return
        earcons.play("power_down", blocking=True)
        speak(phrases.pick("shutdown"), blocking=True)
        _shutdown()

    # --- command-line control server: jarvisctl.py talks to this ---
    # localhost-only, fixed port; runs on the main thread and doubles
    # as the "keep the process alive" loop.
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    # SO_EXCLUSIVEADDRUSE, not SO_REUSEADDR: on Windows REUSEADDR can let another process bind this
    # port while we listen (no auth beyond localhost-only).
    server.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    server.bind((CONTROL_HOST, CONTROL_PORT))
    server.listen(1)
    server.settimeout(0.5)

    try:
        while not state["stop"]:
            try:
                conn, _addr = server.accept()
            except socket.timeout:
                continue
            quitting = False
            quit_silently = False
            with conn:
                command = conn.recv(64).decode("utf-8", "ignore").strip().lower()
                if command == "status":
                    reply = _status_line(
                        enabled=state["enabled"],
                        mode=state["mode"],
                        whisper_loaded=whisper_model is not None,
                        dictating=state["dictating"],
                        llm_state=llm_intent.prewarm_state(),
                        seconds_since_listener_beat=time.time() - state["listener_beat"],
                        input_silent=state["input_silent"],
                        speaking=is_speaking(),
                        render_error=hud.last_render_error(),
                        aec=_aec_coverage()[1],
                    )
                elif command == "stats":
                    reply = _format_stats(state["stats"])
                elif command == "pause":
                    _set_enabled(False)
                    _log_event("control_pause")
                    reply = "going quiet, sir"
                elif command == "resume":
                    _set_enabled(True)
                    _log_event("control_resume")
                    reply = "back online, sir"
                elif command.startswith("debug"):
                    argument = command[len("debug"):].strip()
                    if argument in ("on", "off"):
                        hud.set_debug(argument == "on")
                    else:
                        hud.set_debug(not hud.is_debug())
                    reply = f"debug output {'on' if hud.is_debug() else 'off'}"
                elif command.startswith("aec"):
                    argument = command[len("aec"):].strip()
                    if argument in ("on", "off"):
                        echo_canceller.set_enabled(argument == "on")
                    elif argument == "":
                        echo_canceller.set_enabled(not echo_canceller.is_enabled())
                    _log_event("control_aec", enabled=echo_canceller.is_enabled())
                    _covering, _reason = _aec_coverage()
                    reply = f"echo cancellation {_reason.replace('_', ' ')}"
                elif command in ("quit", "quit silent"):
                    # Announced AFTER this connection closes: jarvisctl reads to EOF under a 3s recv
                    # timeout and the goodbye outlasts it, so a successful quit reported "Can't
                    # reach jarvis".
                    # See docs/decisions/control-lifecycle.md
                    reply = "powering down, sir"
                    quitting = True
                    quit_silently = command.endswith("silent")
                else:
                    reply = f"unrecognized command: {command!r}"
                conn.sendall(reply.encode())
            if quitting:
                _announce_and_shutdown(silent=quit_silently)
                break
    except KeyboardInterrupt:
        _announce_and_shutdown()

    server.close()
    _log_event("shutdown")
    hud.shutdown()
    print("Powering down. Try not to miss me.")


if __name__ == "__main__":
    main()
