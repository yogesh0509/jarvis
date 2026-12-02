"""
Regression tests for the two sounddevice input callbacks.

An exception escaping a callback returns paAbort and permanently stops the stream
(docs/decisions/audio-reliability.md), so neither callback may ever let one escape.
"""

import inspect

import numpy as np
import pytest
import sounddevice

import main


def test_sounddevice_still_aborts_the_stream_on_a_callback_exception():
    # The premise of the "callbacks never raise" rule; if it changes, revisit it.
    assert "error=_lib.paAbort" in inspect.getsource(sounddevice)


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


def _callbacks_from_a_live_main(monkeypatch):
    """
    Run the real main() far enough to capture both callbacks, then bail.
    Everything heavy is faked and a sentinel raised from the second stream open
    stops main(); faked, not skipped, so the guarded property is really asserted.
    """
    captured = {}

    class _StopHere(Exception):
        pass

    class FakeInputStream:
        def __init__(self, **kwargs):
            captured.setdefault("callbacks", []).append(kwargs["callback"])
            if len(captured["callbacks"]) == 2:
                raise _StopHere

        def start(self):
            pass

    monkeypatch.setattr(main.sd, "InputStream", FakeInputStream)
    monkeypatch.setattr(main, "_acquire_single_instance_lock", lambda: None)
    monkeypatch.setattr(main, "_raise_process_priority", lambda: None)
    monkeypatch.setattr(main, "_log_event", lambda *a, **k: None)
    monkeypatch.setattr(main.hud, "init", lambda: None)
    monkeypatch.setattr(main, "speak", lambda *a, **k: None)
    monkeypatch.setattr(main.earcons, "play", lambda *a, **k: None)
    # Else boot calls the real morning_briefing(), which enumerates real windows over COM.
    monkeypatch.setattr(main, "morning_briefing", lambda: "")
    monkeypatch.setattr(main, "WhisperModel", lambda *a, **k: _FakeWhisper())
    monkeypatch.setattr(main, "IntentMatcher", _FakeMatcher)
    monkeypatch.setattr(main, "WakeWordModel", lambda **k: _FakeWakeWord())
    monkeypatch.setattr(main, "SileroVAD", _FakeVad)
    # Boot starts this before either InputStream call; unstubbed it is a real COM polling thread.
    monkeypatch.setattr(main.output_monitor, "start", lambda: None)
    monkeypatch.setattr(main.output_monitor, "is_output_playing", lambda: False)
    # Real start() loads livekit and opens a WASAPI loopback; unstarted, echo_canceller is a no-op.
    monkeypatch.setattr(main.echo_canceller, "start", lambda: None)
    with pytest.raises(_StopHere):
        main.main()
    assert len(captured["callbacks"]) == 2
    return captured["callbacks"]


@pytest.mark.parametrize("index", [0, 1])
def test_a_callback_that_blows_up_internally_does_not_raise(monkeypatch, index):
    """
    Whatever fails inside either callback must not reach PortAudio.
    Injected at hud.note with a truthy `status`, the one line both callbacks always
    run; feed_level would pass vacuously for push-to-talk (reached only while held).
    """
    callbacks = _callbacks_from_a_live_main(monkeypatch)
    callback = callbacks[index]

    def explode(*args, **kwargs):
        raise RuntimeError("boom")

    reached = []
    monkeypatch.setattr(main.hud, "note", explode)
    monkeypatch.setattr(main, "_log_event", lambda *a, **k: reached.append(True))

    # Must simply return, not raise.
    callback(
        np.zeros((main.FRAME_SAMPLES, 1), dtype=np.float32),
        main.FRAME_SAMPLES,
        None,
        "input overflow",  # truthy status -> hud.note -> boom
    )
    assert reached, "the failure should have been recorded, not silently dropped"


def _main_audio_q(callback):
    # audio_q is a local of main(); reach it through the callback's closure.
    return next(
        cell.cell_contents
        for cell in callback.__closure__
        if hasattr(cell.cell_contents, "put") and hasattr(cell.cell_contents, "get_nowait")
    )


def test_a_failing_echo_canceller_still_queues_the_raw_frame(monkeypatch):
    # echo_canceller.process() never raises by contract; if it did, the callback must
    # neither leak it to PortAudio nor lose the frame (raw audio is the fallback).
    callbacks = _callbacks_from_a_live_main(monkeypatch)
    logged = []
    monkeypatch.setattr(main, "_log_event", lambda kind, **k: logged.append(kind))

    def explode(block):
        raise RuntimeError("aec boom")

    monkeypatch.setattr(main.echo_canceller, "process", explode)
    raw = np.full((main.FRAME_SAMPLES, 1), 0.125, dtype=np.float32)
    callbacks[0](raw, main.FRAME_SAMPLES, None, None)

    assert logged == ["aec_process_error"]
    assert np.array_equal(_main_audio_q(callbacks[0]).get_nowait(), raw[:, 0])


def test_the_main_callback_queues_what_the_echo_canceller_returns(monkeypatch):
    callbacks = _callbacks_from_a_live_main(monkeypatch)
    cleaned = np.full(main.FRAME_SAMPLES, 0.25, dtype=np.float32)
    monkeypatch.setattr(main.echo_canceller, "process", lambda block: cleaned)
    callbacks[0](np.zeros((main.FRAME_SAMPLES, 1), dtype=np.float32), main.FRAME_SAMPLES, None, None)
    assert _main_audio_q(callbacks[0]).get_nowait() is cleaned


@pytest.mark.parametrize("index", [0, 1])
def test_a_healthy_callback_records_no_error(monkeypatch, index):
    """Guards against the try/except turning every frame into a logged failure."""
    callbacks = _callbacks_from_a_live_main(monkeypatch)
    logged = []
    monkeypatch.setattr(main, "_log_event", lambda *a, **k: logged.append(a))
    callbacks[index](
        np.zeros((main.FRAME_SAMPLES, 1), dtype=np.float32), main.FRAME_SAMPLES, None, None
    )
    assert logged == []
