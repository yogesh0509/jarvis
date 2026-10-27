"""Earcons: short non-verbal audio cues, synthesized with numpy at import (13 cues, ~240KB).

Played through tts.play_samples, i.e. through _begin_speaking/_end_speaking, so the always-on
listener is mic-muted while a cue plays; never write cues straight to the device.
They exist for moments where speech is too slow (e.g. the ~115ms wake blip vs a ~1s "Yes, sir?").
Decisions: docs/decisions/voice-replies.md
"""

import numpy as np

import tts

RATE = 22050  # Piper medium's rate: the shared output stream is never re-opened

# Chirps, not alerts: audible over a keyboard, under the spoken voice.
_PEAK = 0.16


def _tone(freq_start, freq_end, seconds, attack=0.006, release=None, harmonic=0.25):
    """One swept sine plus a second harmonic, raised-cosine envelope on both ends (no edge clicks)."""
    n = max(1, int(seconds * RATE))
    freq = np.linspace(freq_start, freq_end, n, dtype=np.float32)
    phase = 2 * np.pi * np.cumsum(freq) / RATE
    wave = np.sin(phase) + harmonic * np.sin(2 * phase)

    release = seconds * 0.45 if release is None else release
    env = np.ones(n, dtype=np.float32)
    a = max(1, int(attack * RATE))
    r = max(1, int(release * RATE))
    env[:a] = 0.5 - 0.5 * np.cos(np.linspace(0, np.pi, a, dtype=np.float32))
    env[-r:] = np.minimum(env[-r:], 0.5 + 0.5 * np.cos(np.linspace(0, np.pi, r, dtype=np.float32)))
    return (wave * env).astype(np.float32)


def _gap(seconds):
    return np.zeros(int(seconds * RATE), dtype=np.float32)


def _seq(*parts):
    out = np.concatenate(parts)
    peak = float(np.max(np.abs(out))) or 1.0
    return (out / peak * _PEAK).astype(np.float32)


# Pentatonic-ish pitches, so cues landing close together sound intentional.
_A5, _CS6, _E6, _A6 = 880.0, 1108.7, 1318.5, 1760.0
_E4, _A4, _CS5, _E5 = 329.6, 440.0, 554.4, 659.3

_LIBRARY = {
    # Wake word caught -- the fastest possible "I heard you".
    "wake": _seq(_tone(_A5, _A5, 0.045), _tone(_E6, _E6, 0.070)),
    # An utterance was resolved and is about to be acted on.
    "understood": _seq(_tone(_E6, _A6, 0.055)),
    # Something went wrong, or an action couldn't be carried out.
    "error": _seq(_tone(_CS5, _CS5, 0.055), _gap(0.02), _tone(_A4, _E4, 0.110)),
    # Understood, but deliberately not doing it (desktop numbers, off duty).
    "decline": _seq(_tone(_A4, _A4, 0.050), _gap(0.025), _tone(_A4, _A4, 0.050)),
    # actions.Outcome "no_effect": one flat tone at a pitch no other cue uses, so it can't be
    # mistaken for "decline" (double-tap) or "error" (falling second part).
    "no_effect": _seq(_tone(_E5, _E5, 0.090)),
    # Session closed on its own or on request.
    "session_close": _seq(_tone(_E6, _A5, 0.120)),
    # Dropping the heavy models -- arc reactor easing down.
    "sleep": _seq(_tone(_A5, _E4, 0.340, harmonic=0.15)),
    # Models back, full power.
    "wake_up": _seq(_tone(_E4, _A5, 0.300, harmonic=0.15)),
    # Boot complete -- the one flourish, once per process.
    "boot": _seq(
        _tone(_A4, _A4, 0.060),
        _gap(0.015),
        _tone(_CS5, _CS5, 0.060),
        _gap(0.015),
        _tone(_E6, _E6, 0.075),
        _gap(0.01),
        _tone(_A6, _A6, 0.180),
    ),
    # Shutting down -- the spin-down, deliberately the longest cue here.
    "power_down": _seq(_tone(_A6, _E4, 0.520, harmonic=0.12)),
    "dictation_on": _seq(_tone(_A5, _CS6, 0.070)),
    "dictation_off": _seq(_tone(_CS6, _A5, 0.070)),
    # A timer or reminder went off: three flat beeps (kitchen-timer cadence), unlike the glides.
    "timer_done": _seq(
        _tone(_A6, _A6, 0.080), _gap(0.050), _tone(_A6, _A6, 0.080), _gap(0.050), _tone(_A6, _A6, 0.080)
    ),
}


def play(name, blocking=False):
    """Plays a cue by name; unknown names are ignored.

    blocking=True only for "power_down" at shutdown (the process exits right after). The wake
    cue must stay non-blocking: a blocking call took tts._playback_lock and froze the listener.
    """
    samples = _LIBRARY.get(name)
    if samples is None:
        return
    tts.play_samples(samples, RATE, blocking=blocking)
