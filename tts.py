"""Local neural text-to-speech via Piper (British English male voice; no actor likeness).

VOICE picks the model under models/piper-en_GB-<voice>-medium/ (fetched by hand, never at runtime).
speak() is fire-and-forget on a background thread. interrupt() lets push-to-talk cut off playback
(barge-in): it only does bookkeeping; the worker thread aborts its own stream.
is_speaking() is a count, not a bool, and is what mutes the always-on listener during replies.
Decisions: docs/decisions/voice-replies.md
"""

import threading
import time
import traceback
from pathlib import Path

import numpy as np
import sounddevice as sd

import hud
import phrases
from piper.voice import PiperVoice
from piper.config import SynthesisConfig

VOICE = "northern_english_male"  # or "alan"
MODEL_DIR = Path(__file__).parent / "models" / f"piper-en_GB-{VOICE}-medium"
MODEL_FILE = f"en_GB-{VOICE}-medium.onnx"

# length_scale scales phoneme duration: <1 faster, 1.0 natural pace.
_SYN_CONFIG = SynthesisConfig(length_scale=1.0)

_voice = None
_playback_lock = threading.Lock()

# In-flight speak() count: the listener mutes while any reply plays or is queued. A count, not a
# bool (an earlier call's cleanup would clear it under a queued one), incremented synchronously
# in _begin_speaking(), not in the worker thread, so the listener can't slip through.
_speaking_count = 0
_speaking_count_lock = threading.Lock()
# Decrements owed to calls interrupt() already zeroed: their finallys must not decrement a newer
# utterance's count (is_speaking() would read False mid-playback). Swallowed one per later end.
_pending_stale_ends = 0
_ECHO_TAIL_SECONDS = 0.3

# Barge-in: each utterance gets a monotonic id from _begin_speaking(); interrupt() records a
# threshold, and any id <= it is interrupted (playing, loading, or queued). A shared flag or an
# exact-match id each lost interrupts under races.
_next_utterance_id = 0
_interrupted_up_to_id = 0


def is_speaking() -> bool:
    with _speaking_count_lock:
        return _speaking_count > 0


def _begin_speaking() -> int:
    global _speaking_count, _next_utterance_id
    with _speaking_count_lock:
        _speaking_count += 1
        _next_utterance_id += 1
        return _next_utterance_id


def _end_speaking() -> None:
    global _speaking_count, _pending_stale_ends
    with _speaking_count_lock:
        # Order-independent: exactly N of the next N+M calls are swallowed (N banked by interrupt()).
        if _pending_stale_ends > 0:
            _pending_stale_ends -= 1
            return
        _speaking_count = max(0, _speaking_count - 1)


def interrupt() -> None:
    """Signals whatever is playing to stop and zeroes the speaking count so is_speaking() drops now.

    No-op when idle. Never touches _output_stream: abort()/start() from this (keyboard-hook)
    thread raced the worker's write() and wedged the stream for good. _speak_now aborts its own
    stream once it notices the threshold set here.
    """
    global _interrupted_up_to_id, _speaking_count, _pending_stale_ends
    with _speaking_count_lock:
        # Everything issued so far; never regresses, so later ids are always above it.
        _interrupted_up_to_id = _next_utterance_id
        # Banked, not just zeroed: each counted call still owes an _end_speaking().
        _pending_stale_ends += _speaking_count
        _speaking_count = 0


def _get_voice() -> PiperVoice:
    global _voice
    if _voice is None:
        _voice = PiperVoice.load(
            str(MODEL_DIR / MODEL_FILE),
            config_path=str(MODEL_DIR / f"{MODEL_FILE}.json"),
        )
    return _voice


# One output stream kept open for the process's life (a freshly opened Windows device clips its
# first chunks); re-created only if the sample rate changes.
_output_stream: "sd.OutputStream | None" = None
_PRIMING_SECONDS = 0.08  # near-silent lead-in against warm-up glitches after an idle device


def _get_output_stream(samplerate: int) -> sd.OutputStream:
    global _output_stream
    if _output_stream is None or int(_output_stream.samplerate) != samplerate:
        if _output_stream is not None:
            try:
                _output_stream.stop()
                _output_stream.close()
            except Exception:
                pass
        _output_stream = sd.OutputStream(samplerate=samplerate, channels=1, dtype="float32")
        _output_stream.start()
    return _output_stream


def close_output() -> None:
    """Release the render device deliberately, so the sleep-triggered quit hands it back before
    Windows suspends audio. Best-effort and idempotent.
    """
    global _output_stream
    if _output_stream is None:
        return
    try:
        _output_stream.stop()
        _output_stream.close()
    except Exception:
        pass
    _output_stream = None


def _write_audio(data: np.ndarray, samplerate: int) -> None:
    """Writes to the shared stream; if Windows invalidated it, reopens once before giving up."""
    global _output_stream
    stream = _get_output_stream(samplerate)
    try:
        stream.write(data)
    except Exception:
        try:
            stream.stop()
            stream.close()
        except Exception:
            pass
        _output_stream = None
        stream = _get_output_stream(samplerate)
        stream.write(data)


_INTERRUPT_CHECK_SECONDS = 0.15  # worst-case interrupt latency, see _write_audio_interruptible


def _write_audio_interruptible(data: np.ndarray, samplerate: int, utterance_id: int) -> bool:
    """Writes `data` in _INTERRUPT_CHECK_SECONDS slices, checking the interrupt threshold between them.

    Returns True if cut short (caller must write nothing more of this utterance). Needed because
    Piper returns a whole sentence as one ~5s chunk, so checking between chunks never landed.
    """
    slice_len = max(1, int(_INTERRUPT_CHECK_SECONDS * samplerate))
    for start in range(0, len(data), slice_len):
        if utterance_id <= _interrupted_up_to_id:
            return True
        _write_audio(data[start : start + slice_len], samplerate)
    return False


def _speak_now(text: str, utterance_id: int) -> None:
    # Already interrupted before starting: bail without loading the voice or taking the lock.
    if utterance_id <= _interrupted_up_to_id:
        _end_speaking()
        return

    # Nothing between _begin_speaking() and this finally may sit outside the try: a throw (e.g.
    # _get_voice()) would leak the speaking count and leave wake-word detection dead forever.
    try:
        voice = _get_voice()
        # One lock so overlapping speak() calls queue rather than talk over each other.
        with _playback_lock:
            primed = False
            interrupted = False
            for chunk in voice.synthesize(text, syn_config=_SYN_CONFIG):
                if utterance_id <= _interrupted_up_to_id:
                    interrupted = True
                    break
                if not primed:
                    silence = np.zeros(int(_PRIMING_SECONDS * chunk.sample_rate), dtype=np.float32)
                    if _write_audio_interruptible(silence.reshape(-1, 1), chunk.sample_rate, utterance_id):
                        interrupted = True
                        break
                    primed = True
                if _write_audio_interruptible(chunk.audio_float_array.reshape(-1, 1), chunk.sample_rate, utterance_id):
                    interrupted = True
                    break

            if interrupted or utterance_id <= _interrupted_up_to_id:
                # Abort from this (the writing) thread only, never interrupt()'s caller.
                # abort() drops buffered audio; PortAudio needs start() again before more writes.
                if _output_stream is not None:
                    try:
                        _output_stream.abort()
                        _output_stream.start()
                    except Exception:
                        pass
            else:
                time.sleep(_ECHO_TAIL_SECONDS)
    except Exception:
        # Wording comes from the phrases pool; don't hardcode a duplicate here.
        hud.line(phrases.pick("audio_trouble"), "warn")
        hud.note(traceback.format_exc())
    finally:
        _end_speaking()


def speak(text: str, blocking: bool = False) -> None:
    """Fire-and-forget by default; blocking=True for anything said right before the process exits."""
    utterance_id = _begin_speaking()
    if blocking:
        _speak_now(text, utterance_id)
    else:
        threading.Thread(target=_speak_now, args=(text, utterance_id), daemon=True).start()


# --- non-verbal cues (earcons.py) ------------------------------------
# Cues share the voice's stream, lock and _begin_speaking/_end_speaking accounting (so the
# listener is muted for them too).
_EARCON_TAIL_SECONDS = 0.08  # shorter than _ECHO_TAIL_SECONDS: a short tone leaves little room decay


def _play_samples_now(samples: np.ndarray, samplerate: int, utterance_id: int) -> None:
    try:
        if utterance_id <= _interrupted_up_to_id:
            return
        with _playback_lock:
            if utterance_id <= _interrupted_up_to_id:
                return
            _write_audio(samples.reshape(-1, 1), samplerate)
            time.sleep(_EARCON_TAIL_SECONDS)
    except Exception:
        # A failed cue is decoration: never surface it.
        pass
    finally:
        _end_speaking()


def play_samples(samples: np.ndarray, samplerate: int, blocking: bool = False) -> None:
    """Play raw float32 mono samples as a non-verbal cue; same contract as speak()."""
    utterance_id = _begin_speaking()
    if blocking:
        _play_samples_now(samples, samplerate, utterance_id)
    else:
        threading.Thread(target=_play_samples_now, args=(samples, samplerate, utterance_id), daemon=True).start()
