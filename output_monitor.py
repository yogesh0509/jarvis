"""Detects whether the default audio output is producing sound (any app, including Jarvis's own voice).

Reads IAudioMeterInformation's peak on the default render endpoint, post system volume, so
muted output never counts. main.py's output gate holds wake-word detection and session dispatch
only while this says playing AND echo_canceller.coverage() isn't `covering`. Push-to-talk is
exempt. The meter also sees Jarvis's own TTS; overlap with tts.is_speaking() is harmless.
Decisions: docs/decisions/system-output-aec.md
"""

import threading
from ctypes import POINTER, c_float, c_uint32, c_void_p

import comtypes
from comtypes import COMMETHOD, CLSCTX_ALL, GUID, HRESULT, IUnknown

import hud

CLSID_MMDeviceEnumerator = GUID("{BCDE0395-E52F-467C-8E3D-C4579291692E}")
IID_IAudioMeterInformation = GUID("{C02216F6-8C67-4B5B-9D00-D008E73E0064}")
IID_IMMDevice = GUID("{D666063F-1587-4E43-81F1-B948E807363F}")
IID_IMMDeviceEnumerator = GUID("{A95664D2-9614-4F35-A746-DE8DB63617E6}")
_E_RENDER = 0
_E_CONSOLE = 0


class IAudioMeterInformation(IUnknown):
    _iid_ = IID_IAudioMeterInformation
    _methods_ = [
        COMMETHOD([], HRESULT, "GetPeakValue", (["out"], POINTER(c_float), "peak")),
    ]


class IMMDevice(IUnknown):
    _iid_ = IID_IMMDevice
    _methods_ = [
        COMMETHOD(
            [],
            HRESULT,
            "Activate",
            (["in"], POINTER(GUID), "iid"),
            (["in"], c_uint32, "clsctx"),
            (["in"], c_void_p, "params"),
            (["out"], POINTER(POINTER(IUnknown)), "iface"),
        ),
    ]


class IMMDeviceEnumerator(IUnknown):
    _iid_ = IID_IMMDeviceEnumerator
    _methods_ = [
        COMMETHOD(
            [],
            HRESULT,
            "EnumAudioEndpoints",
            (["in"], c_uint32, "dataFlow"),
            (["in"], c_uint32, "stateMask"),
            (["out"], POINTER(POINTER(IUnknown)), "devices"),
        ),
        COMMETHOD(
            [],
            HRESULT,
            "GetDefaultAudioEndpoint",
            (["in"], c_uint32, "dataFlow"),
            (["in"], c_uint32, "role"),
            (["out"], POINTER(POINTER(IMMDevice)), "device"),
        ),
    ]


# Provisional, not measured. Peak is post-volume, so muted/near-silent output never trips it.
PEAK_THRESHOLD = 0.01
POLL_SECONDS = 0.05
# Debounced per direction, asymmetric on purpose: engage fast (catch loud audio before it
# false-triggers), release slow (bridge a quiet beat or song gap without flapping).
ON_SECONDS = 0.15
OFF_SECONDS = 1.0

class EdgeDebouncer:
    """Debounces per-poll peak readings: `on_polls` consecutive above-threshold readings flip to
    playing, `off_polls` consecutive at-or-below flip back. COM-free so it is testable.
    """

    def __init__(self, on_polls: int, off_polls: int):
        self.on_polls = max(1, on_polls)
        self.off_polls = max(1, off_polls)
        self.above_run = 0
        self.below_run = 0
        self.playing = False

    def update(self, peak: float, threshold: float) -> bool:
        """Feed one poll's peak reading; returns the (possibly unchanged) playing state."""
        if peak > threshold:
            self.above_run += 1
            self.below_run = 0
            if self.above_run >= self.on_polls:
                self.playing = True
        else:
            self.below_run += 1
            self.above_run = 0
            if self.below_run >= self.off_polls:
                self.playing = False
        return self.playing


_lock = threading.Lock()
_playing = False
_thread: "threading.Thread | None" = None
_stop = threading.Event()


def is_output_playing() -> bool:
    with _lock:
        return _playing


def _set_playing(value: bool) -> None:
    global _playing
    with _lock:
        if _playing != value:
            _playing = value
            hud.note(f"system output {'started' if value else 'stopped'} playing")


def _make_meter():
    enumerator = comtypes.CoCreateInstance(
        CLSID_MMDeviceEnumerator, interface=IMMDeviceEnumerator, clsctx=CLSCTX_ALL
    )
    device = enumerator.GetDefaultAudioEndpoint(_E_RENDER, _E_CONSOLE)
    raw = device.Activate(IID_IAudioMeterInformation, CLSCTX_ALL, None)
    return raw.QueryInterface(IAudioMeterInformation)


def _poll_loop() -> None:
    # This thread's own COM apartment; the only thread that ever calls into COM here.
    comtypes.CoInitialize()
    meter = None
    gate = EdgeDebouncer(
        on_polls=round(ON_SECONDS / POLL_SECONDS),
        off_polls=round(OFF_SECONDS / POLL_SECONDS),
    )

    while not _stop.is_set():
        try:
            if meter is None:
                meter = _make_meter()
            peak = meter.GetPeakValue()
            _set_playing(gate.update(peak, PEAK_THRESHOLD))
        except Exception:
            # The device can vanish mid-poll; rebuild next iteration and never kill this thread.
            # Deliberately fails to "not playing": a broken meter must not deafen the listener.
            meter = None
            gate.above_run = 0
            gate.playing = False
            _set_playing(False)
        _stop.wait(POLL_SECONDS)


def start() -> None:
    """Idempotent -- safe to call more than once (main.py calls it once at boot)."""
    global _thread
    if _thread is not None and _thread.is_alive():
        return
    _stop.clear()
    _thread = threading.Thread(target=_poll_loop, name="output-monitor", daemon=True)
    _thread.start()


def stop() -> None:
    _stop.set()
    if _thread is not None:
        _thread.join(timeout=2.0)
