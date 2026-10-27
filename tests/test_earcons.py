"""
Tests for the synthesized audio cues, none about how they sound.
Waveforms must be valid (within [-1, 1], no NaN, float32). Every cue must go through
tts's speaking accounting: untracked playback is heard back through the mic.
"""

import numpy as np
import pytest

import earcons
import tts


@pytest.mark.parametrize("name", sorted(earcons._LIBRARY))
def test_every_cue_is_a_valid_playable_waveform(name):
    samples = earcons._LIBRARY[name]
    assert samples.dtype == np.float32
    assert samples.ndim == 1
    assert len(samples) > 0
    assert np.all(np.isfinite(samples))
    assert np.max(np.abs(samples)) <= 1.0


@pytest.mark.parametrize("name", sorted(earcons._LIBRARY))
def test_every_cue_is_short_enough_to_be_a_cue(name):
    """Cues sit in the wake path where latency is the point; near a second is a delay."""
    assert len(earcons._LIBRARY[name]) / earcons.RATE < 0.7


@pytest.mark.parametrize("name", sorted(earcons._LIBRARY))
def test_every_cue_starts_and_ends_near_silence(name):
    """The envelope isn't cosmetic: a nonzero first/last sample clicks, audibly so on a short tone."""
    samples = earcons._LIBRARY[name]
    assert abs(float(samples[0])) < 0.01
    assert abs(float(samples[-1])) < 0.01


def test_cue_matches_the_voice_sample_rate():
    """A rate mismatch makes every cue reopen the shared output stream (cold-open glitch)."""
    assert earcons.RATE == 22050


def test_play_mutes_the_listener_for_the_duration(monkeypatch):
    """The cue must already be counted as 'speaking' by the time audio reaches the device."""
    seen = {}

    def spy_write(data, samplerate):
        seen["speaking"] = tts.is_speaking()
        seen["rate"] = samplerate

    monkeypatch.setattr(tts, "_write_audio", spy_write)
    monkeypatch.setattr(tts, "_EARCON_TAIL_SECONDS", 0.0)
    earcons.play("wake", blocking=True)
    assert seen["speaking"] is True
    assert seen["rate"] == earcons.RATE
    # ...and released again once it's done.
    assert tts.is_speaking() is False


def test_play_samples_always_releases_the_speaking_count(monkeypatch):
    """A cue that fails to play must still release its count, or the listener stays muted."""
    def exploding_write(*args, **kwargs):
        raise RuntimeError("device gone")

    monkeypatch.setattr(tts, "_write_audio", exploding_write)
    before = tts.is_speaking()
    tts.play_samples(np.zeros(64, dtype=np.float32), earcons.RATE, blocking=True)
    assert tts.is_speaking() == before


def test_unknown_cue_is_a_no_op(monkeypatch):
    called = []
    monkeypatch.setattr(tts, "play_samples", lambda *a, **k: called.append(a))
    earcons.play("no_such_cue")
    assert called == []


def test_no_effect_is_acoustically_distinct_from_decline_and_error():
    """Outcome's three statuses need distinct sounds: no_effect must not be confusable with decline or error."""
    no_effect = earcons._LIBRARY["no_effect"]
    decline = earcons._LIBRARY["decline"]
    error = earcons._LIBRARY["error"]
    # Different overall length -- decline's double-tap and error's
    # two-part fall are both longer than one plain beep.
    assert len(no_effect) != len(decline)
    assert len(no_effect) != len(error)
    # Different peak frequency content -- a flat tone at a pitch none
    # of the others use should not share dominant energy with either.
    def dominant_bin(samples):
        spectrum = np.abs(np.fft.rfft(samples))
        return int(np.argmax(spectrum))
    assert dominant_bin(no_effect) != dominant_bin(decline)
    assert dominant_bin(no_effect) != dominant_bin(error)
