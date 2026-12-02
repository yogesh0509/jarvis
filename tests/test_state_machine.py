"""Listener state machine: `_status_line` naming and the `_set_enabled` pause/resume closure.

_status_line is a pure module-level function. _set_enabled lives inside main(), so the `live`
fixture runs the real main() with everything heavy faked and captures its locals.
No audio device, models or window manager.
"""

import queue
import types
import sys
import threading
import time

import numpy as np
import pytest

import actions
import hud
import main
import status_format


# --- _status_line: the names `jarvis status` can print -----------------


def test_paused_outranks_every_other_state():
    # Pause is the privacy control: if the mic is off, that is the headline.
    line = status_format._status_line(
        enabled=False, mode="session_recording", whisper_loaded=True, dictating=True, llm_state="warm"
    )
    assert line.startswith("Paused (mic off)")


def test_the_four_documented_names_are_all_reachable():
    names = {
        status_format._status_line(enabled=False, mode="wake", whisper_loaded=True, dictating=False, llm_state="warm"),
        status_format._status_line(enabled=True, mode="wake", whisper_loaded=True, dictating=False, llm_state="warm"),
        status_format._status_line(enabled=True, mode="wake", whisper_loaded=False, dictating=False, llm_state="cold"),
        status_format._status_line(
            enabled=True, mode="session_listening", whisper_loaded=True, dictating=False, llm_state="warm"
        ),
    }
    assert {n.split(" · LLM")[0] for n in names} == {
        "Paused (mic off)",
        "Wake-word armed (awake)",
        "Wake-word armed (deep sleep)",
        "Conversation open",
    }


def test_dictation_is_reported_distinctly_from_an_ordinary_conversation():
    # While dictating, "power down" is typed out rather than closing, so status must differ.
    dictating = status_format._status_line(
        enabled=True, mode="session_listening", whisper_loaded=True, dictating=True, llm_state="warm"
    )
    ordinary = status_format._status_line(
        enabled=True, mode="session_listening", whisper_loaded=True, dictating=False, llm_state="warm"
    )
    assert dictating != ordinary
    assert "Dictation" in dictating
    assert "Dictation" not in ordinary


def test_both_session_modes_read_as_one_conversation():
    listening = status_format._status_line(
        enabled=True, mode="session_listening", whisper_loaded=True, dictating=False, llm_state="warm"
    )
    recording = status_format._status_line(
        enabled=True, mode="session_recording", whisper_loaded=True, dictating=False, llm_state="warm"
    )
    assert listening == recording == "Conversation open · LLM warm"


def test_the_llm_state_is_passed_through_verbatim():
    # Includes "failed", which prewarm_state() can return.
    for llm_state in ("cold", "warming", "warm", "failed"):
        line = status_format._status_line(
            enabled=True, mode="wake", whisper_loaded=True, dictating=False, llm_state=llm_state
        )
        assert line.endswith(f"LLM {llm_state}")


def test_speaking_is_called_out_because_it_pauses_the_wake_word():
    # Wake-word detection is skipped while Jarvis speaks; this line separates a leaked
    # speaking count from a broken wake word.
    line = status_format._status_line(
        enabled=True, mode="wake", whisper_loaded=True, dictating=False, llm_state="warm", speaking=True
    )
    assert line.startswith("Wake-word armed (awake)")
    assert "speaking" in line


def test_speaking_is_not_reported_while_paused():
    # Paused already means mic off; a leftover speaking flag is noise.
    line = status_format._status_line(
        enabled=False, mode="wake", whisper_loaded=True, dictating=False, llm_state="warm", speaking=True
    )
    assert "speaking" not in line


def test_a_quiet_listener_says_nothing_about_speaking():
    line = status_format._status_line(
        enabled=True, mode="wake", whisper_loaded=True, dictating=False, llm_state="warm", speaking=False
    )
    assert "speaking" not in line


def test_echo_cancellation_state_is_reported_when_given():
    # Reason names come from echo_canceller.Canceller.coverage.
    line = status_format._status_line(
        enabled=True, mode="wake", whisper_loaded=True, dictating=False, llm_state="warm", aec="residual_high"
    )
    assert f"{status_format.DOT} AEC residual high" in line
    bare = status_format._status_line(enabled=True, mode="wake", whisper_loaded=True, dictating=False, llm_state="warm")
    assert "AEC" not in bare


def test_int16_conversion_saturates_instead_of_wrapping():
    # astype(np.int16) wraps rather than saturates, flipping the sign of a hot-mic sample
    # (1.05); pins the clip main.py applies on the wake path.
    hot = np.array([0.5, 1.0, 1.05, 1.2, -1.3], dtype=np.float32)

    wrapped = (hot * 32767).astype(np.int16)
    assert wrapped[2] < 0, "precondition: unclipped conversion really does wrap the sign"

    clipped = (np.clip(hot, -1.0, 1.0) * 32767).astype(np.int16)
    assert clipped.min() >= -32767
    assert clipped.max() <= 32767
    assert (clipped[hot > 0] > 0).all(), "no positive sample may come back negative"


def test_near_miss_band_sits_below_the_wake_threshold():
    # "Loud enough to be an attempt, not enough to fire": a floor above the threshold logs nothing.
    assert 0.0 < main.WAKE_NEAR_MISS_FLOOR < main.WAKE_THRESHOLD


def test_gate_stuck_threshold_outlasts_an_ordinary_spoken_reply():
    # Jarvis's own replies (a few seconds) are the usual reason the gate is up; must not log "stuck".
    assert main.LISTENER_GATE_STUCK_SECONDS >= 30.0


def test_a_stalled_listener_is_called_out_and_a_busy_one_is_not():
    busy = status_format._status_line(
        enabled=True,
        mode="wake",
        whisper_loaded=True,
        dictating=False,
        llm_state="warm",
        seconds_since_listener_beat=status_format.LISTENER_STALL_SECONDS - 1,
    )
    assert "stalled" not in busy

    dead = status_format._status_line(
        enabled=True,
        mode="wake",
        whisper_loaded=True,
        dictating=False,
        llm_state="warm",
        seconds_since_listener_beat=status_format.LISTENER_STALL_SECONDS + 1,
    )
    assert "listener stalled" in dead


def test_a_deaf_mic_is_called_out_even_though_everything_else_is_healthy():
    # Stream running, callbacks on schedule, models loaded, device silent: only status can say so.
    deaf = status_format._status_line(
        enabled=True,
        mode="wake",
        whisper_loaded=True,
        dictating=False,
        llm_state="warm",
        input_silent=True,
    )
    assert "NO MIC SIGNAL" in deaf
    assert "Wake-word armed" in deaf  # still true, just no longer the whole truth


def test_a_deaf_mic_is_reported_during_a_conversation_too():
    # Orthogonal to the state name: a conversation can be open and deaf.
    line = status_format._status_line(
        enabled=True,
        mode="session_listening",
        whisper_loaded=True,
        dictating=False,
        llm_state="warm",
        input_silent=True,
    )
    assert "Conversation open" in line and "NO MIC SIGNAL" in line


def test_a_paused_mic_is_not_reported_as_a_fault():
    # Silence from a deliberately closed stream is correct, not a fault.
    line = status_format._status_line(
        enabled=False,
        mode="wake",
        whisper_loaded=True,
        dictating=False,
        llm_state="warm",
        input_silent=True,
    )
    assert "NO MIC SIGNAL" not in line
    assert "Paused" in line


def test_a_hud_render_error_is_surfaced():
    """Surfaces hud.last_render_error(); render exceptions are swallowed by design."""
    line = status_format._status_line(
        enabled=True,
        mode="wake",
        whisper_loaded=True,
        dictating=False,
        llm_state="warm",
        render_error="Traceback (most recent call last):\n  ...\nValueError: bad tuple shape",
    )
    assert "HUD render error" in line
    assert "ValueError: bad tuple shape" in line
    # The full traceback has no place in a one-line status reply.
    assert "Traceback (most recent call last)" not in line


def test_no_render_error_by_default():
    line = status_format._status_line(enabled=True, mode="wake", whisper_loaded=True, dictating=False, llm_state="warm")
    assert "render error" not in line


def test_the_silence_floor_sits_above_one_16_bit_lsb():
    # Wedged-driver signature is a constant 1/32768; a floor at or below it never fires.
    assert main.INPUT_SILENCE_FLOOR > 1.0 / 32768


def test_the_silence_window_outlasts_an_ordinary_quiet_stretch():
    # Long enough that a quiet room never trips it; short enough to catch a dead device.
    assert main.INPUT_SILENCE_SECONDS >= 60
    assert main.INPUT_SILENCE_SECONDS > main.INPUT_WATCHDOG_SECONDS


def test_the_stall_threshold_clears_the_worst_legitimate_block():
    # A transcribe + LLM fallback holds the heartbeat up to ~30s; a lower threshold cries wolf.
    assert status_format.LISTENER_STALL_SECONDS > 30


# --- _set_enabled: pause/resume against the real closure ---------------


class _FakeStream:
    """Records what was done to it, so a closed stream is provable.

    The tiny sleeps widen the window that test_concurrent_reopen_and_pause_resume_never_leaves_two_streams_open
    needs to exercise _stream_lock instead of getting lucky on GIL scheduling.
    """

    def __init__(self, **kwargs):
        self.started = False
        self.stopped = False
        self.closed = False

    def start(self):
        time.sleep(0.001)
        self.started = True

    def stop(self):
        time.sleep(0.001)
        self.stopped = True

    def close(self):
        self.closed = True


class _FakeWhisper:
    def transcribe(self, *args, **kwargs):
        return iter(()), None


class _FakeMatcher:
    _seeds = ["open chrome"]

    def match(self, text):
        raise AssertionError("not reached in this test")


class _FakeWakeWord:
    def predict(self, chunk):
        return {}

    def reset(self):
        pass


class _FakeVad:
    def __init__(self, rate):
        pass

    def speech_prob(self, frame):
        return 0.0

    def reset(self):
        pass


# Background threads _set_enabled starts; joined at teardown so none outlives the patches
# and reaches the real Whisper weights.
_BACKGROUND_THREAD_NAMES = ("resume-reload", "pause-unload")


@pytest.fixture
def live():
    """main()'s own locals, captured mid-construction.

    Everything heavy is faked and the run stops (_StopHere) at keyboard.on_press_key: late
    enough that _set_enabled and `state` exist, early enough that no listener thread starts.
    Patches stay up for the test body: _set_enabled spawns model-loading threads.
    """
    captured = {}

    class _StopHere(Exception):
        pass

    streams = []

    def _fake_input_stream(**kwargs):
        s = _FakeStream(**kwargs)
        streams.append(s)
        return s

    def _capture_and_stop(key, fn):
        captured["locals"] = sys._getframe(1).f_locals
        raise _StopHere

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(main.sd, "InputStream", _fake_input_stream)
        mp.setattr(main.keyboard, "on_press_key", _capture_and_stop)
        mp.setattr(main, "_acquire_single_instance_lock", lambda: None)
        mp.setattr(main, "_raise_process_priority", lambda: None)
        mp.setattr(main, "_log_event", lambda *a, **k: None)
        mp.setattr(main.hud, "init", lambda: None)
        mp.setattr(main, "speak", lambda *a, **k: None)
        mp.setattr(main.earcons, "play", lambda *a, **k: None)
        # Else boot calls the real morning_briefing (real windows, real COM), which polluted
        # virtual_desktop._thread_local for later tests.
        mp.setattr(main, "morning_briefing", lambda: "")
        mp.setattr(main, "WhisperModel", lambda *a, **k: _FakeWhisper())
        mp.setattr(main, "IntentMatcher", _FakeMatcher)
        mp.setattr(main, "WakeWordModel", lambda **k: _FakeWakeWord())
        mp.setattr(main, "SileroVAD", _FakeVad)
        # Keeps _start_llm_prewarm on its early return (no real GGUF load).
        mp.setattr(main.llm_intent, "prewarm_state", lambda: "warm")
        # Else boot starts a real output-monitor thread doing real COM calls; False unless a
        # test overrides is_output_playing.
        mp.setattr(main.output_monitor, "start", lambda: None)
        mp.setattr(main.output_monitor, "stop", lambda: None)
        mp.setattr(main.output_monitor, "is_output_playing", lambda: False)
        # Else the real start() loads livekit and opens WASAPI loopback; unstarted, coverage
        # reads (False, "unavailable") unless a test overrides it.
        mp.setattr(main.echo_canceller, "start", lambda: None)
        mp.setattr(main.echo_canceller, "stop", lambda: None)
        with pytest.raises(_StopHere):
            main.main()

        local = captured["locals"]
        yield {
            "state": local["state"],
            "set_enabled": local["_set_enabled"],
            "drain": local["_drain_audio_queue"],
            "audio_q": local["audio_q"],
            "callback": local["audio_callback"],
            "check_signal": local["_check_input_signal"],
            "check_output_gate": local["_check_output_gate"],
            "is_session_speech": local["_is_session_speech"],
            "reopen": local["_reopen_input_stream"],
            "lock": local["_processing_lock"],
            "hotwords": local["TRANSCRIBE_HOTWORDS"],
            "record_timing": local["_record_timing"],
            "record_stat": local["_record_stat"],
            "on_press": local["on_press"],
            "on_release": local["on_release"],
            "handle_transcript": local["_handle_transcript"],
            "matcher": local["matcher"],
            "confirm_hotkey_hold": local["_confirm_hotkey_hold"],
            "hotkey_pre_buffer": local["hotkey_pre_buffer"],
            "streams": streams,
        }

        for thread in threading.enumerate():
            if thread.name in _BACKGROUND_THREAD_NAMES:
                thread.join(timeout=10)


def test_hotwords_no_longer_carries_repo_name_hallucination_bait(live):
    # Hotword tail once came back as transcribed text from near-silence and caused bare-"bdk"
    # dispatches (docs/decisions/transcription.md); keep it out.
    hotwords = live["hotwords"].lower()
    for bait in ("bdk", "hashstack", "djed", "bitshala", "bitshaka", "bitcoin", "shu programming"):
        assert bait not in hotwords
    # The removal must not take real command vocabulary with it.
    for real in ("chrome", "how many"):
        assert real in hotwords


def test_pause_shuts_the_main_stream_and_resets_the_session_machine(live):
    state = live["state"]
    state["mode"] = "session_recording"
    state["dictating"] = True

    live["set_enabled"](False)

    assert state["enabled"] is False
    # Stops a later resume waking into a conversation nobody opened.
    assert state["mode"] == "wake"
    assert state["dictating"] is False
    # Stream 0 is the main listener; stream 1 is push-to-talk's and must stay untouched.
    assert live["streams"][0].closed is True
    assert live["streams"][1].closed is False


def test_pause_shuts_the_mic_even_while_the_processing_lock_is_held(live):
    # `jarvis pause` is the privacy control; its unload needs _processing_lock, which an in-flight
    # LLM call can hold ~30s. Standing on the lock here: the mic must still shut.
    held, release = threading.Event(), threading.Event()

    def _hog_the_lock():
        with live["lock"]:
            held.set()
            release.wait(10)

    hog = threading.Thread(target=_hog_the_lock, daemon=True)
    hog.start()
    assert held.wait(10), "could not acquire the processing lock to stand on"

    try:
        live["set_enabled"](False)
        assert live["state"]["enabled"] is False
        assert live["streams"][0].closed is True
    finally:
        release.set()
        hog.join(timeout=10)


def test_resume_comes_back_wake_armed_not_mid_conversation(live):
    state = live["state"]
    state["mode"] = "session_listening"
    state["dictating"] = True

    live["set_enabled"](False)
    live["set_enabled"](True)

    assert state["enabled"] is True
    assert state["mode"] == "wake"
    assert state["dictating"] is False
    # A fresh stream, not the closed one handed back.
    assert live["streams"][-1].started is True


def test_resume_rearms_the_watchdog_and_the_idle_timer_before_reopening(live):
    # Left stamped from before the pause, the 5s watchdog would tear down the new stream on its
    # first tick (cold-open glitch).
    state = live["state"]
    live["set_enabled"](False)
    state["main_last_chunk"] = 0.0
    state["last_activity"] = 0.0

    live["set_enabled"](True)

    assert state["main_last_chunk"] > 0.0
    assert state["last_activity"] > 0.0


def test_resume_asks_the_listener_to_reset_the_acoustic_models(live):
    # Wake word and Silero carry state across audio gaps; flagged, not reset inline, because the
    # listener thread owns them.
    state = live["state"]
    live["set_enabled"](False)
    state["reset_acoustic"] = False

    live["set_enabled"](True)

    assert state["reset_acoustic"] is True


def test_paused_implies_wake_mode_however_it_was_entered(live):
    # Whatever the listener was doing at pause, "not enabled" must mean mode "wake".
    state = live["state"]
    for mode in ("wake", "session_listening", "session_recording"):
        state["mode"] = mode
        live["set_enabled"](False)
        assert state["mode"] == "wake", f"pause from {mode} left mode {state['mode']!r}"
        live["set_enabled"](True)


def test_wake_mode_implies_dictation_is_off(live):
    # Dictation must not survive into a state where nothing routes utterances to the keyboard.
    state = live["state"]
    for enabled in (False, True):
        state["dictating"] = True
        live["set_enabled"](enabled)
        if state["mode"] == "wake":
            assert state["dictating"] is False


# --- the audio-queue drain --------------------------------------------


def test_drain_empties_the_queue_and_reports_how_much_it_dropped(live):
    audio_q, drain = live["audio_q"], live["drain"]
    while not audio_q.empty():
        audio_q.get_nowait()

    for _ in range(7):
        audio_q.put(object())

    assert drain() == 7
    assert audio_q.empty()


def test_drain_on_an_already_empty_queue_is_a_harmless_noop(live):
    audio_q, drain = live["audio_q"], live["drain"]
    while not audio_q.empty():
        audio_q.get_nowait()
    assert drain() == 0


def test_pause_and_resume_both_drop_whatever_was_captured_meanwhile(live):
    # Stale frames drained with the speaking-mute lifted once made Jarvis record its own
    # "One moment, sir" as the next command.
    audio_q = live["audio_q"]

    for _ in range(3):
        audio_q.put(object())
    live["set_enabled"](False)
    assert audio_q.empty()

    for _ in range(3):
        audio_q.put(object())
    live["set_enabled"](True)
    assert audio_q.empty()


def test_the_drained_queue_is_the_one_the_audio_callback_actually_feeds(live):
    # Guards against the fixture capturing some other local queue.
    audio_q, drain = live["audio_q"], live["drain"]
    assert isinstance(audio_q, queue.Queue)
    drain()

    frame = np.zeros((main.FRAME_SAMPLES, 1), dtype=np.float32)
    live["callback"](frame, main.FRAME_SAMPLES, None, None)

    assert audio_q.qsize() == 1
    assert drain() == 1


# --- the silence latch: a stream that runs but hears nothing -----------


def _frame(peak):
    """One callback-shaped frame whose loudest sample is `peak`."""
    frame = np.zeros((main.FRAME_SAMPLES, 1), dtype=np.float32)
    frame[0, 0] = peak
    return frame


def test_real_audio_keeps_the_signal_timestamp_fresh(live):
    state = live["state"]
    state["main_signal_at"] = 0.0

    # One loud frame is not enough (INPUT_SIGNAL_FRAMES): sustain a full onset run.
    for _ in range(main.INPUT_SIGNAL_FRAMES):
        live["callback"](_frame(0.5), main.FRAME_SAMPLES, None, None)

    assert state["main_signal_at"] > 0.0


def test_a_single_loud_frame_does_not_confirm_signal_on_its_own(live):
    # A reopen hands back one glitchy cold-open chunk; it must not read as "signal is back".
    state = live["state"]
    state["main_signal_at"] = 0.0

    live["callback"](_frame(0.5), main.FRAME_SAMPLES, None, None)

    assert state["main_signal_at"] == 0.0


def test_a_broken_run_of_loud_frames_never_confirms_signal(live):
    # Interleaved silence resets the run; an occasional spike is not signal.
    state = live["state"]
    state["main_signal_at"] = 0.0

    for _ in range(main.INPUT_SIGNAL_FRAMES - 1):
        live["callback"](_frame(0.5), main.FRAME_SAMPLES, None, None)
    live["callback"](_frame(0.0), main.FRAME_SAMPLES, None, None)  # breaks the run
    live["callback"](_frame(0.5), main.FRAME_SAMPLES, None, None)

    assert state["main_signal_at"] == 0.0


def test_a_wedged_driver_s_constant_one_lsb_does_not_count_as_signal(live):
    # Wedged-driver signature: 1/32768 every frame. Callbacks keep arriving, so only this
    # tracker can notice.
    state = live["state"]
    state["main_signal_at"] = 0.0

    for _ in range(50):
        live["callback"](_frame(1.0 / 32768), main.FRAME_SAMPLES, None, None)

    assert state["main_signal_at"] == 0.0


_ONE_LSB = 1.0 / 32768


def _go_frozen(live, frames=40):
    """Simulate a wedged converter: the same below-floor value on every frame."""
    for _ in range(frames):
        live["callback"](_frame(_ONE_LSB), main.FRAME_SAMPLES, None, None)
    live["state"]["main_signal_at"] = time.time() - (main.INPUT_SILENCE_SECONDS + 5)


def _go_quiet_but_alive(live, frames=40):
    """Simulate an ordinary quiet room: under the floor but dithering across 1-3 LSB."""
    for i in range(frames):
        live["callback"](_frame(_ONE_LSB * (1 + i % 3)), main.FRAME_SAMPLES, None, None)
    live["state"]["main_signal_at"] = time.time() - (main.INPUT_SILENCE_SECONDS + 5)


def test_an_ordinary_quiet_room_never_latches(live):
    # Amplitude alone cannot tell a dead device from a quiet room; a floor-only latch reopened
    # healthy streams.
    state, check = live["state"], live["check_signal"]
    before = len(live["streams"])

    _go_quiet_but_alive(live)
    for _ in range(10):
        check()

    assert state["input_silent"] is False
    assert len(live["streams"]) == before, "a healthy quiet stream must not be reopened"


def test_the_latch_sets_only_after_the_full_silence_window(live):
    state, check = live["state"], live["check_signal"]

    _go_frozen(live)
    state["main_signal_at"] = time.time() - (main.INPUT_SILENCE_SECONDS - 5)
    check()
    assert state["input_silent"] is False

    state["main_signal_at"] = time.time() - (main.INPUT_SILENCE_SECONDS + 5)
    check()
    assert state["input_silent"] is True


def test_the_latch_reopens_the_stream_exactly_once(live):
    # Reopening is tried once; a wedged driver survives it, so repeating would only bury the log.
    check = live["check_signal"]
    before = len(live["streams"])

    _go_frozen(live)
    check()
    opened_once = len(live["streams"])
    for _ in range(20):
        check()

    assert opened_once == before + 1
    assert len(live["streams"]) == opened_once


def test_the_reopen_does_not_clear_the_latch_it_just_set(live):
    # The reopen must not stamp main_signal_at, or the next check unlatches immediately (an
    # alarm that clears itself).
    state, check = live["state"], live["check_signal"]

    _go_frozen(live)
    check()
    assert state["input_silent"] is True

    for _ in range(10):
        check()
        assert state["input_silent"] is True, "latch cleared without any real audio"


def test_signal_coming_back_clears_the_latch(live):
    state, check = live["state"], live["check_signal"]
    _go_frozen(live)
    check()
    assert state["input_silent"] is True

    for _ in range(main.INPUT_SIGNAL_FRAMES):
        live["callback"](_frame(0.5), main.FRAME_SAMPLES, None, None)
    check()

    assert state["input_silent"] is False


# --- the persistent HUD indicator for a wedge, not just the flag ------


def test_a_latched_wedge_flashes_error_and_sets_the_indicator(live):
    state, check = live["state"], live["check_signal"]
    hud.set_input_blocked(None)
    hud.end_flash()
    try:
        _go_frozen(live)
        check()
        assert state["input_silent"] is True
        assert hud._hud._effective_state() == hud.ERROR
        assert hud._hud._input_blocked_reason == "NO MIC SIGNAL"
    finally:
        hud.end_flash()
        hud.set_input_blocked(None)


def test_signal_returning_clears_both_the_flash_and_the_indicator(live):
    state, check = live["state"], live["check_signal"]
    hud.set_input_blocked(None)
    hud.end_flash()
    try:
        _go_frozen(live)
        check()
        assert hud._hud._input_blocked_reason == "NO MIC SIGNAL"

        for _ in range(main.INPUT_SIGNAL_FRAMES):
            live["callback"](_frame(0.5), main.FRAME_SAMPLES, None, None)
        check()

        assert state["input_silent"] is False
        assert hud._hud._effective_state() != hud.ERROR
        assert hud._hud._input_blocked_reason is None
    finally:
        hud.end_flash()
        hud.set_input_blocked(None)


def test_recovery_does_not_claim_listening_again_while_still_gated(live):
    """If the hotkey is still held when the mic recovers, the indicator must not flip to "nothing wrong"."""
    state, check = live["state"], live["check_signal"]
    hud.set_input_blocked(None)
    hud.end_flash()
    try:
        _go_frozen(live)
        check()
        state["hotkey_active"] = True

        for _ in range(main.INPUT_SIGNAL_FRAMES):
            live["callback"](_frame(0.5), main.FRAME_SAMPLES, None, None)
        check()

        assert state["input_silent"] is False
        # The flash clears (the wedge is over) but the reason stays for the routine gating
        # check to re-assert.
        assert hud._hud._input_blocked_reason is not None
    finally:
        state["hotkey_active"] = False
        hud.end_flash()
        hud.set_input_blocked(None)


def test_real_audio_resets_the_frozen_value_tracking(live):
    # Else frozen frames before real speech leave lo/hi armed, and the next quiet stretch
    # latches on evidence already answered.
    state = live["state"]
    _go_frozen(live)
    assert state["quiet_peak_lo"] == state["quiet_peak_hi"]

    for _ in range(main.INPUT_SIGNAL_FRAMES):
        live["callback"](_frame(0.5), main.FRAME_SAMPLES, None, None)

    assert state["quiet_peak_lo"] is None and state["quiet_peak_hi"] is None


def test_a_paused_jarvis_never_latches(live):
    # A paused stream is deliberately closed, so silent; latching would report a hardware fault.
    state, check = live["state"], live["check_signal"]
    live["set_enabled"](False)
    state["main_signal_at"] = time.time() - (main.INPUT_SILENCE_SECONDS * 10)

    check()

    assert state["input_silent"] is False


def test_resume_rearms_the_silence_tracker_before_reopening(live):
    # Else the first chunk after a long pause latches "no mic signal" instantly (same class as
    # the 5s watchdog trip).
    state = live["state"]
    live["set_enabled"](False)
    state["main_signal_at"] = time.time() - (main.INPUT_SILENCE_SECONDS * 10)
    state["input_silent"] = True

    live["set_enabled"](True)

    assert state["input_silent"] is False
    assert time.time() - state["main_signal_at"] < 5


def test_resume_clears_a_wedge_flash_and_indicator_left_over_from_before_the_pause(live):
    """_check_input_signal's recovery never runs for pause/resume, so resume must clear a
    leftover ERROR flash and indicator itself.
    """
    state = live["state"]
    hud.set_input_blocked(None)
    hud.end_flash()
    try:
        live["set_enabled"](False)
        state["input_silent"] = True
        hud.begin_flash(hud.ERROR)
        hud.set_input_blocked("NO MIC SIGNAL")

        live["set_enabled"](True)

        assert hud._hud._effective_state() != hud.ERROR
        assert hud._hud._input_blocked_reason is None
    finally:
        hud.end_flash()
        hud.set_input_blocked(None)


def test_signal_confirmation_requires_more_than_one_frame():
    # The cold-open glitch is transient (1-2 frames); at 1 the fix would be a no-op.
    assert main.INPUT_SIGNAL_FRAMES > 1


# --- the output gate: system audio, not just Jarvis's own voice --------


def test_output_gate_reflects_the_current_reading(live, monkeypatch):
    monkeypatch.setattr(main.output_monitor, "is_output_playing", lambda: True)
    assert live["check_output_gate"]() is True

    monkeypatch.setattr(main.output_monitor, "is_output_playing", lambda: False)
    assert live["check_output_gate"]() is False


def test_output_was_playing_latches_true_while_output_plays(live, monkeypatch):
    state, check = live["state"], live["check_output_gate"]
    monkeypatch.setattr(main.output_monitor, "is_output_playing", lambda: True)

    check()

    assert state["output_was_playing"] is True


def test_the_falling_edge_drains_the_stale_backlog(live, monkeypatch):
    # This gate can hold for a whole playlist; without the drain, stale frames burst-process at
    # replay speed when output stops.
    state, check, audio_q = live["state"], live["check_output_gate"], live["audio_q"]
    monkeypatch.setattr(main.output_monitor, "is_output_playing", lambda: True)
    check()
    for _ in range(5):
        audio_q.put(object())  # frames that arrived while "playing" gated them out

    monkeypatch.setattr(main.output_monitor, "is_output_playing", lambda: False)
    check()

    assert state["output_was_playing"] is False
    assert audio_q.empty()


def test_no_drain_fires_when_output_was_never_playing(live, monkeypatch):
    # A drain on every quiet chunk (not just the transition) would discard real queued audio.
    audio_q, check = live["audio_q"], live["check_output_gate"]
    monkeypatch.setattr(main.output_monitor, "is_output_playing", lambda: False)
    audio_q.put(object())

    check()

    assert audio_q.qsize() == 1


# --- echo cancellation: the gate only holds while it isn't covering -----


def _coverage(monkeypatch, covering, reason):
    monkeypatch.setattr(main.echo_canceller, "coverage", lambda: (covering, reason))


def test_output_playing_with_echo_cancellation_covering_is_not_gated(live, monkeypatch):
    # Music playing with cancellation demonstrably working: frames go on to the wake word.
    state, check, audio_q = live["state"], live["check_output_gate"], live["audio_q"]
    monkeypatch.setattr(main.output_monitor, "is_output_playing", lambda: True)
    _coverage(monkeypatch, True, "covering")
    audio_q.put(object())

    assert check() is False
    assert state["output_was_playing"] is True
    assert audio_q.qsize() == 1


@pytest.mark.parametrize("reason", ["unavailable", "off", "converging", "residual_high", "unhealthy", "idle"])
def test_anything_short_of_covering_gates_exactly_as_before(live, monkeypatch, reason):
    # Fail closed: every non-covering state, including `jarvis aec off`,
    # is the old unconditional gate.
    monkeypatch.setattr(main.output_monitor, "is_output_playing", lambda: True)
    _coverage(monkeypatch, False, reason)
    assert live["check_output_gate"]() is True


def test_a_coverage_query_that_raises_gates_rather_than_lets_audio_through(live, monkeypatch):
    def explode():
        raise RuntimeError("boom")

    monkeypatch.setattr(main.output_monitor, "is_output_playing", lambda: True)
    monkeypatch.setattr(main.echo_canceller, "coverage", explode)
    assert live["check_output_gate"]() is True


def test_losing_and_regaining_coverage_mid_playback(live, monkeypatch):
    state, check, audio_q = live["state"], live["check_output_gate"], live["audio_q"]
    events = []
    monkeypatch.setattr(main, "_log_event", lambda kind, **kw: events.append((kind, kw)))
    monkeypatch.setattr(main.output_monitor, "is_output_playing", lambda: True)

    _coverage(monkeypatch, True, "covering")
    assert check() is False
    _coverage(monkeypatch, False, "residual_high")
    assert check() is True
    for _ in range(5):
        audio_q.put(object())
    state["reset_acoustic"] = False
    _coverage(monkeypatch, True, "covering")
    assert check() is False

    # Regaining coverage is a falling edge like any other: drain and reset the acoustic models.
    assert audio_q.empty()
    assert state["reset_acoustic"] is True
    coverage_events = [kw["covering"] for kind, kw in events if kind == "aec_coverage"]
    assert coverage_events == [False, True]


def test_playback_stop_reports_how_much_of_it_was_deaf(live, monkeypatch):
    events = []
    monkeypatch.setattr(main, "_log_event", lambda kind, **kw: events.append((kind, kw)))
    check = live["check_output_gate"]

    monkeypatch.setattr(main.output_monitor, "is_output_playing", lambda: True)
    _coverage(monkeypatch, True, "covering")
    check()
    monkeypatch.setattr(main.output_monitor, "is_output_playing", lambda: False)
    check()

    stopped = [kw for kind, kw in events if kind == "output_playing_stopped"]
    assert stopped and stopped[0]["gated_seconds"] == 0.0


def test_covered_playback_stopping_resets_the_acoustic_models(live, monkeypatch):
    # With coverage, Jarvis's own reply never gates, so the gate-release reset never fired and
    # Silero carried the residual into the next listen as speech.
    state, check, audio_q = live["state"], live["check_output_gate"], live["audio_q"]
    monkeypatch.setattr(main.output_monitor, "is_output_playing", lambda: True)
    _coverage(monkeypatch, True, "covering")
    check()
    state["reset_acoustic"] = False
    audio_q.put(object())

    monkeypatch.setattr(main.output_monitor, "is_output_playing", lambda: False)
    check()

    assert state["reset_acoustic"] is True
    assert audio_q.qsize() == 1  # never held back, so nothing stale to drain


def test_no_acoustic_reset_when_output_was_never_playing(live, monkeypatch):
    state, check = live["state"], live["check_output_gate"]
    monkeypatch.setattr(main.output_monitor, "is_output_playing", lambda: False)
    state["reset_acoustic"] = False

    check()

    assert state["reset_acoustic"] is False


# Loud enough to clear the silence floor, so the echo-floor tests below
# exercise the echo floor and nothing else.
_SPEECH_LEVEL_CHUNK = np.full(main.FRAME_SAMPLES, 0.05, dtype=np.float32)


def test_session_speech_needs_to_clear_the_echo_floor_only_while_output_plays(live, monkeypatch):
    state, is_speech = live["state"], live["is_session_speech"]
    chunk = _SPEECH_LEVEL_CHUNK
    monkeypatch.setattr(main.echo_canceller, "above_echo_floor", lambda frame: False)

    state["output_was_playing"] = False
    assert is_speech(chunk, 0.9) is True  # nothing playing: VAD alone, as ever

    state["output_was_playing"] = True
    assert is_speech(chunk, 0.9) is False  # residual echo, not the user

    monkeypatch.setattr(main.echo_canceller, "above_echo_floor", lambda frame: True)
    assert is_speech(chunk, 0.9) is True
    assert is_speech(chunk, 0.0) is False  # the floor never overrides VAD saying no


def test_echo_floor_rejections_are_logged_but_rate_limited(live, monkeypatch):
    state, is_speech = live["state"], live["is_session_speech"]
    events = []
    monkeypatch.setattr(main, "_log_event", lambda kind, **kw: events.append((kind, kw)))
    monkeypatch.setattr(main.echo_canceller, "above_echo_floor", lambda frame: False)
    state["output_was_playing"] = True
    chunk = _SPEECH_LEVEL_CHUNK

    for _ in range(50):
        is_speech(chunk, 0.9)

    rejected = [kw for kind, kw in events if kind == "echo_onset_rejected"]
    assert len(rejected) == 1
    assert state["echo_rejected_frames"] == 49  # banked for the next flush


def test_a_failing_echo_floor_check_refuses_the_frame(live, monkeypatch):
    state, is_speech = live["state"], live["is_session_speech"]

    def explode(frame):
        raise RuntimeError("boom")

    monkeypatch.setattr(main.echo_canceller, "above_echo_floor", explode)
    state["output_was_playing"] = True
    assert is_speech(_SPEECH_LEVEL_CHUNK, 0.9) is False


# --- the silence floor: digital silence is never session speech --------


_ONE_LSB = 1.0 / 32768


@pytest.mark.parametrize("output_playing", [False, True])
def test_digital_silence_is_never_session_speech_however_sure_silero_is(live, monkeypatch, output_playing):
    # Phantom recordings: raw peak 0.0 or 1-2 LSB scored as speech by a Silero still holding
    # the residual of Jarvis's own reply.
    state, is_speech = live["state"], live["is_session_speech"]
    monkeypatch.setattr(main.echo_canceller, "above_echo_floor", lambda frame: True)
    state["output_was_playing"] = output_playing
    one_lsb = np.zeros(main.FRAME_SAMPLES, dtype=np.float32)
    one_lsb[::7] = _ONE_LSB
    one_lsb[3::7] = -_ONE_LSB

    assert is_speech(np.zeros(main.FRAME_SAMPLES, dtype=np.float32), 0.9) is False
    assert is_speech(one_lsb, 0.9) is False


def test_a_frame_just_above_the_silence_floor_is_left_to_the_vad(live):
    state, is_speech = live["state"], live["is_session_speech"]
    state["output_was_playing"] = False
    chunk = np.zeros(main.FRAME_SAMPLES, dtype=np.float32)
    chunk[0] = main.INPUT_SILENCE_FLOOR * 2

    assert is_speech(chunk, 0.9) is True
    assert is_speech(chunk, 0.0) is False


def test_silent_frame_refusals_are_logged_but_rate_limited(live, monkeypatch):
    state, is_speech = live["state"], live["is_session_speech"]
    events = []
    monkeypatch.setattr(main, "_log_event", lambda kind, **kw: events.append((kind, kw)))
    state["output_was_playing"] = False
    chunk = np.zeros(main.FRAME_SAMPLES, dtype=np.float32)

    for _ in range(50):
        is_speech(chunk, 0.9)
    is_speech(chunk, 0.0)  # Silero saying no is not a refusal worth counting

    rejected = [kw for kind, kw in events if kind == "silent_vad_rejected"]
    assert len(rejected) == 1
    assert state["silent_rejected_frames"] == 49  # banked for the next flush


# --- social intents and the acoustic gate on their fast-path seeds ------
#
# _handle_transcript runs on live's matcher instance with match() stubbed per test.

_CLEAN_QUALITY = {"no_speech_prob": 0.02, "avg_logprob": -0.30, "compression_ratio": 1.30, "clipped_fraction": 0.0}
_NOISE_QUALITY = {"no_speech_prob": 0.02, "avg_logprob": -1.40, "compression_ratio": 1.30, "clipped_fraction": 0.0}


def _stub_match(live, monkeypatch, intent, score, closest_seed):
    """live's matcher is a trap (_FakeMatcher.match raises); override match() per test."""
    result = types.SimpleNamespace(intent=intent, score=score, closest_seed=closest_seed)
    monkeypatch.setattr(live["matcher"], "match", lambda text: result)


def test_a_confident_thank_you_gets_a_reply(live, monkeypatch):
    spoken = []
    monkeypatch.setattr(main, "speak", lambda text: spoken.append(text))
    _stub_match(live, monkeypatch, "social_thanks", 1.0, "thank you")

    should_close = live["handle_transcript"]("thank you", True, _CLEAN_QUALITY, via_session=True)

    assert should_close is False
    assert spoken and spoken[0] in main.phrases.PHRASES["social_thanks_reply"]


def test_a_low_confidence_thank_you_is_rejected_silently(live, monkeypatch):
    """_ACOUSTICALLY_GATED_SEEDS: "thank you" is a near-silence Whisper hallucination, so a
    cosine match alone must not be trusted.
    """
    spoken = []
    events = []
    monkeypatch.setattr(main, "speak", lambda text: spoken.append(text))
    monkeypatch.setattr(main, "_log_event", lambda kind, **kw: events.append((kind, kw)))
    _stub_match(live, monkeypatch, "social_thanks", 0.95, "thank you")

    should_close = live["handle_transcript"]("thank you", False, _NOISE_QUALITY, via_session=True)

    assert should_close is False
    assert spoken == [], "a rejected candidate must produce no speech at all, not a quieter reply"
    # "transcript" is logged before the gate runs, so the rejection event is not necessarily first.
    rejected_events = [kw for kind, kw in events if kind == "social_intent_rejected"]
    assert rejected_events, "expected a social_intent_rejected event"
    assert rejected_events[0]["intent"] == "social_thanks"


def test_a_confident_okay_gets_acknowledged(live, monkeypatch):
    spoken = []
    monkeypatch.setattr(main, "speak", lambda text: spoken.append(text))
    _stub_match(live, monkeypatch, "social_ack", 1.0, "okay")

    live["handle_transcript"]("okay", True, _CLEAN_QUALITY, via_session=True)

    assert spoken and spoken[0] in main.phrases.PHRASES["social_ack_reply"]


def test_a_confident_bye_closes_the_session_like_disable_listening(live, monkeypatch):
    """Saying "bye" to an assistant means end the conversation (a disable_listening seed)."""
    spoken = []
    monkeypatch.setattr(main, "speak", lambda text: spoken.append(text))
    _stub_match(live, monkeypatch, "disable_listening", 1.0, "bye")

    should_close = live["handle_transcript"]("bye", True, _CLEAN_QUALITY, via_session=True)

    assert should_close is True
    assert spoken and spoken[0] in main.phrases.PHRASES["session_close"]


def test_a_low_confidence_bye_does_not_close_a_real_session(live, monkeypatch):
    """The highest-stakes version of the gate: a hallucinated "bye" must not silently end a real conversation."""
    spoken = []
    monkeypatch.setattr(main, "speak", lambda text: spoken.append(text))
    _stub_match(live, monkeypatch, "disable_listening", 0.95, "bye")

    should_close = live["handle_transcript"]("bye", False, _NOISE_QUALITY, via_session=True)

    assert should_close is False
    assert spoken == []


def test_the_gate_does_not_touch_an_ungated_fast_path_intent(live, monkeypatch):
    """The gate is narrowly scoped to _ACOUSTICALLY_GATED_SEEDS.

    dispatch_llm_action is mocked because the real "mute" taps a real volume key.
    """
    spoken = []
    dispatched = []
    monkeypatch.setattr(main, "speak", lambda text: spoken.append(text))
    monkeypatch.setattr(main, "dispatch_llm_action", lambda parsed, text: dispatched.append(parsed) or actions.Outcome("Muted.", "ok"))
    _stub_match(live, monkeypatch, "toggle_mute", 0.9, "mute")

    live["handle_transcript"]("mute", True, _NOISE_QUALITY, via_session=True)

    assert dispatched and dispatched[0]["action"] == "toggle_mute"


def test_a_low_confidence_llm_bound_transcript_is_rejected_while_music_plays(live, monkeypatch):
    # Lyrics transcribed over music were answered or dispatched by the LLM
    # (docs/decisions/transcription.md).
    spoken, events, earcon = [], [], []
    monkeypatch.setattr(main, "speak", lambda text: spoken.append(text))
    monkeypatch.setattr(main, "_log_event", lambda kind, **kw: events.append((kind, kw)))
    monkeypatch.setattr(main.earcons, "play", lambda name: earcon.append(name))
    monkeypatch.setattr(main.llm_intent, "infer", lambda *a, **k: pytest.fail("LLM consulted for a low-confidence lyric"))
    _stub_match(live, monkeypatch, None, 0.4, "open chrome")
    live["state"]["output_was_playing"] = True

    live["handle_transcript"]("people are happy to your whole squad", False, _NOISE_QUALITY, via_session=False)

    assert spoken == []
    assert earcon == ["decline"]
    rejected = [kw for kind, kw in events if kind == "transcript_rejected"]
    assert rejected and rejected[0]["reason"] == "avg_logprob" and rejected[0]["output_playing"] is True


def test_the_same_transcript_still_reaches_the_llm_when_nothing_plays(live, monkeypatch):
    # Outside playback the gate stays shadow-only: real quiet-room commands overlap its threshold.
    events, consulted = [], []
    monkeypatch.setattr(main, "_log_event", lambda kind, **kw: events.append((kind, kw)))
    no_match = {"action": "no_match", "app": "none", "direction": "none", "repo": ""}
    monkeypatch.setattr(main.llm_intent, "infer", lambda *a, **k: consulted.append(a) or no_match)
    _stub_match(live, monkeypatch, None, 0.4, "open chrome")
    live["state"]["output_was_playing"] = False

    live["handle_transcript"]("people are happy to your whole squad", False, _NOISE_QUALITY, via_session=False)

    assert consulted
    shadow = [kw for kind, kw in events if kind == "transcript_would_reject"]
    assert shadow and shadow[0]["enforced"] is False


def test_a_named_place_dispatches_without_the_matcher_or_the_llm(live, monkeypatch):
    """live's matcher raises if consulted: places.resolve must answer first, and the LLM never runs."""
    dispatched = []
    monkeypatch.setattr(main, "dispatch_llm_action", lambda parsed, text: dispatched.append(parsed) or actions.Outcome("Done.", "ok"))
    monkeypatch.setattr(main.llm_intent, "infer", lambda *a, **k: pytest.fail("LLM consulted for a named place"))

    live["handle_transcript"]("open haystack", True, _CLEAN_QUALITY, via_session=True)
    live["handle_transcript"]("Open my Downloads folder.", True, _CLEAN_QUALITY, via_session=True)

    assert dispatched == [
        {"action": "focus_vscode_repo", "app": "vscode", "direction": "none", "repo": "haystack"},
        {"action": "focus_or_launch_app", "app": "downloads", "direction": "none", "repo": ""},
    ]
    # "minimize it" next: the LLM only knows file_explorer, not folder keys.
    assert live["state"]["last_app"] == "file_explorer"


def test_a_named_place_is_still_refused_while_paused(live, monkeypatch):
    dispatched = []
    monkeypatch.setattr(main, "dispatch_llm_action", lambda parsed, text: dispatched.append(parsed))
    live["state"]["enabled"] = False

    live["handle_transcript"]("open downloads", True, _CLEAN_QUALITY, via_session=False)

    assert dispatched == []


# --- push-to-talk hold threshold ----------------------------------------


def test_hotkey_pre_buffer_always_covers_the_full_hold_threshold():
    """HOTKEY_PRE_BUFFER_FRAMES must cover the hold threshold, or the start of every deliberate
    press is clipped.
    """
    buffered_seconds = main.HOTKEY_PRE_BUFFER_FRAMES * main.FRAME_SECONDS
    assert buffered_seconds > main.HOTKEY_HOLD_THRESHOLD_SECONDS


def test_a_tap_never_arms_capture_or_logs_anything(live, monkeypatch):
    events = []
    monkeypatch.setattr(main, "_log_event", lambda kind, **kw: events.append((kind, kw)))
    on_press, on_release, state = live["on_press"], live["on_release"], live["state"]

    on_press(None)
    on_release(None)  # released immediately -- well under the threshold

    assert state["hotkey_active"] is False
    assert events == [], "a tap must leave no trace at all, not a quieter one"


def test_a_tap_does_not_barge_in_on_a_reply(live, monkeypatch):
    """on_press once called interrupt_speech() unconditionally; a stray tap must not cut off a reply."""
    interrupted = []
    monkeypatch.setattr(main, "is_speaking", lambda: True)
    monkeypatch.setattr(main, "interrupt_speech", lambda: interrupted.append(True))
    on_press, on_release = live["on_press"], live["on_release"]

    on_press(None)
    on_release(None)

    assert interrupted == []


def test_a_confirmed_hold_arms_capture_and_seeds_from_the_pre_buffer(live):
    state, on_press = live["state"], live["on_press"]
    confirm, pre_buffer = live["confirm_hotkey_hold"], live["hotkey_pre_buffer"]
    # What the pre-buffer would hold during the hold-confirmation window.
    pre_buffer.append(np.zeros(main.FRAME_SAMPLES, dtype=np.float32))
    pre_buffer.append(np.ones(main.FRAME_SAMPLES, dtype=np.float32))

    on_press(None)
    confirm()  # called directly -- see the real-timer test below for the wiring itself

    assert state["hotkey_active"] is True
    assert len(state["hotkey_frames"]) == 2
    assert len(pre_buffer) == 0, "the pre-buffer must be drained once its contents are handed off"


def test_a_confirmed_hold_barges_in_on_a_reply(live, monkeypatch):
    interrupted = []
    monkeypatch.setattr(main, "is_speaking", lambda: True)
    monkeypatch.setattr(main, "interrupt_speech", lambda: interrupted.append(True))
    on_press, confirm = live["on_press"], live["confirm_hotkey_hold"]

    on_press(None)
    confirm()

    assert interrupted == [True]


def test_confirming_after_release_is_a_no_op(live):
    """Release (keyboard thread) racing confirmation (Timer thread): a release first leaves nothing armed."""
    state, on_press, on_release = live["state"], live["on_press"], live["on_release"]
    confirm = live["confirm_hotkey_hold"]

    on_press(None)
    on_release(None)  # released before the (never-fired, in this test) timer would confirm
    confirm()  # simulates the timer firing anyway, racing behind the release

    assert state["hotkey_active"] is False


def test_os_auto_repeat_does_not_restart_the_hold_window(live):
    """OS auto-repeat press events must not push the confirmation window out indefinitely."""
    state, on_press = live["state"], live["on_press"]
    on_press(None)
    first_pressed_at = state["hotkey_pressed_at"]

    on_press(None)  # simulated OS auto-repeat, key never actually released

    assert state["hotkey_pressed_at"] == first_pressed_at


def test_the_real_timer_confirms_a_hold_without_a_direct_call(live, monkeypatch):
    """The one end-to-end test of the threading.Timer wiring; a direct call would miss a mistake there."""
    monkeypatch.setattr(main, "HOTKEY_HOLD_THRESHOLD_SECONDS", 0.01)
    state, on_press = live["state"], live["on_press"]

    on_press(None)
    for _ in range(50):  # up to ~0.5s -- generous headroom over the 0.01s threshold
        if state["hotkey_active"]:
            break
        time.sleep(0.01)

    assert state["hotkey_active"] is True


def test_the_real_timer_is_cancelled_by_a_release_before_it_fires(live, monkeypatch):
    monkeypatch.setattr(main, "HOTKEY_HOLD_THRESHOLD_SECONDS", 0.05)
    state, on_press, on_release = live["state"], live["on_press"], live["on_release"]

    on_press(None)
    on_release(None)  # released well before the 0.05s threshold
    time.sleep(0.15)  # past where the timer would have fired, had it not been cancelled

    assert state["hotkey_active"] is False


def test_output_gate_does_not_touch_hotkey_processing(live, monkeypatch):
    # Push-to-talk works whatever else is true; _check_output_gate only informs the session
    # listener's skip condition.
    monkeypatch.setattr(main.output_monitor, "is_output_playing", lambda: True)
    live["state"]["hotkey_active"] = True

    # The gate must not raise or touch hotkey state; the two meet only in listener_loop.
    live["check_output_gate"]()

    assert live["state"]["hotkey_active"] is True


# --- _stream_lock: the race between two threads, not just two states --


def test_concurrent_reopen_and_pause_resume_never_leaves_two_streams_open(live):
    """Two threads touched `stream` unsynchronized: reopen (listener) vs pause/resume (control socket).

    Without _stream_lock a resume could open a second concurrent capture stream, orphaning the first.
    """
    reopen, set_enabled, streams = live["reopen"], live["set_enabled"], live["streams"]
    stop = threading.Event()
    errors = []

    def hammer_reopen():
        try:
            while not stop.is_set():
                reopen()
        except Exception as exc:  # pragma: no cover -- failure path only
            errors.append(exc)

    def hammer_pause_resume():
        try:
            while not stop.is_set():
                set_enabled(False)
                set_enabled(True)
        except Exception as exc:  # pragma: no cover -- failure path only
            errors.append(exc)

    t1 = threading.Thread(target=hammer_reopen, daemon=True)
    t2 = threading.Thread(target=hammer_pause_resume, daemon=True)
    t1.start()
    t2.start()
    time.sleep(0.5)
    stop.set()
    t1.join(timeout=5)
    t2.join(timeout=5)

    assert not errors, f"a stream operation raised under contention: {errors}"
    # Index 1 is hotkey_stream: opened once at boot, never touched by reopen/pause/resume;
    # excluded so it is not mistaken for a second main stream.
    open_count = sum(1 for i, s in enumerate(streams) if i != 1 and s.started and not s.closed)
    assert open_count <= 1, f"{open_count} main streams left open concurrently -- _stream_lock isn't serializing access"


def test_output_gate_transitions_are_logged_structurally(live, monkeypatch):
    # Structured logging (CLAUDE.md rule), not just a HUD line, so "why didn't hey jarvis work"
    # is reconstructable.
    events = []
    monkeypatch.setattr(main, "_log_event", lambda kind, **kw: events.append((kind, kw)))
    check = live["check_output_gate"]

    monkeypatch.setattr(main.output_monitor, "is_output_playing", lambda: True)
    check()
    monkeypatch.setattr(main.output_monitor, "is_output_playing", lambda: False)
    check()

    kinds = [k for k, _ in events]
    assert kinds == ["output_playing_started", "output_playing_stopped"]
    assert "seconds" in events[1][1]


# --- durable per-stage timings (current_timings: per-utterance snapshot in the outcome event) ---


def test_record_timing_populates_the_current_utterance_snapshot(live):
    state, record_timing = live["state"], live["record_timing"]
    state["current_timings"] = {}

    record_timing("transcribe", 0.42)
    record_timing("match", 0.01)

    assert state["current_timings"] == {"transcribe": 0.42, "match": 0.01}
    # The rolling per-stage view that jarvis stats reads keeps working alongside it.
    assert list(state["stats"]["timings"]["transcribe"]) == [0.42]


def test_record_stat_logs_the_current_utterance_timings(live, monkeypatch):
    state, record_stat = live["state"], live["record_stat"]
    events = []
    monkeypatch.setattr(main, "_log_event", lambda kind, **kw: events.append((kind, kw)))
    state["current_timings"] = {"transcribe": 0.4567, "action": 0.001}

    record_stat("fast_path", "open chrome", "focus_or_launch_app:chrome")

    kind, payload = events[-1]
    assert kind == "outcome"
    # Rounded for readability; fast-path stages can be single-digit milliseconds.
    assert payload["timings"] == {"transcribe": 0.457, "action": 0.001}


def test_record_stat_logs_an_empty_timings_dict_when_nothing_was_timed(live, monkeypatch):
    """A meta/off-duty/no-match exit never records timings; the field must still be an empty dict."""
    state, record_stat = live["state"], live["record_stat"]
    events = []
    monkeypatch.setattr(main, "_log_event", lambda kind, **kw: events.append((kind, kw)))
    state["current_timings"] = {}

    record_stat("off_duty", "hey jarvis")

    kind, payload = events[-1]
    assert payload["timings"] == {}


def test_pause_clears_stale_output_gate_bookkeeping(live, monkeypatch):
    # Else a pause over music resumes believing output is playing: a spurious drain and a
    # "System audio stopped" line.
    state = live["state"]
    monkeypatch.setattr(main.output_monitor, "is_output_playing", lambda: True)
    live["check_output_gate"]()
    assert state["output_was_playing"] is True

    live["set_enabled"](False)
    live["set_enabled"](True)

    assert state["output_was_playing"] is False


def test_the_output_gate_is_evaluated_on_both_listener_paths():
    # _check_output_gate must run on the queue-empty path too (a wedged device or a pause froze
    # it otherwise). Checked against source: listener_loop is a closure the fixture never runs.
    import inspect

    src = inspect.getsource(main.main)
    assert src.count("_check_output_gate()") >= 2, (
        "both the queue-empty path and the chunk path must evaluate the output gate"
    )


# --- crash containment: the listener thread must never just vanish ----


def test_everything_before_the_main_try_is_individually_contained():
    """Steps between the queue read and the main try run uncontained, so each needs its own try.

    An exception there kills the listener thread silently while `jarvis status` reports healthy.
    """
    import inspect

    src = inspect.getsource(main.main)
    body = src.split("except queue.Empty:")[1].split("            try:\n                if state[\"mode\"] == \"wake\":")[0]
    for call in ("_check_input_signal()", "_check_output_gate()", "_unload_heavy_models()"):
        assert call in body, f"{call} moved -- this guard needs updating"
    # Each of the three has its own `try:` in the uncontained region.
    assert body.count("try:") >= 3, (
        "a step between the queue read and the main try is no longer individually "
        "contained -- an exception in it would kill the listener thread"
    )


def test_a_dying_thread_is_logged_rather_than_vanishing():
    # Python's default hook prints to a stderr nobody reads under `jarvis start`.
    logged = []

    class _Args:
        thread = type("T", (), {"name": "listener"})()
        exc_type = ValueError
        exc_value = ValueError("boom")
        exc_traceback = None

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(main, "_log_event", lambda kind, **kw: logged.append((kind, kw)))
        mp.setattr(main.hud, "line", lambda *a, **k: None)
        main._log_dead_thread(_Args())

    assert logged and logged[0][0] == "thread_died"
    assert logged[0][1]["thread"] == "listener"
    assert logged[0][1]["exc_type"] == "ValueError"
