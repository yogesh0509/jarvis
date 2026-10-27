"""Exact speaker volume and read-only mic level via IAudioEndpointVolume.

Render endpoint (speakers) is read/write: actions.py needs "reduce the volume by 10", not key taps.
Capture endpoint (mic) is read-only by design: that slider may be tuned for a call this process
knows nothing about, and silently changing a system setting is what the allowlist prevents.
Called synchronously from whichever thread dispatches an action, so the enumerator is
thread-local (one CoCreateInstance per thread, never a shared global), as virtual_desktop.py.
Decisions: docs/decisions/system-actions.md
"""

import threading
from ctypes import POINTER, c_float, c_uint32, c_void_p

import comtypes
from comtypes import COMMETHOD, CLSCTX_ALL, GUID, HRESULT, IUnknown

CLSID_MMDeviceEnumerator = GUID("{BCDE0395-E52F-467C-8E3D-C4579291692E}")
IID_IMMDevice = GUID("{D666063F-1587-4E43-81F1-B948E807363F}")
IID_IMMDeviceEnumerator = GUID("{A95664D2-9614-4F35-A746-DE8DB63617E6}")
IID_IAudioEndpointVolume = GUID("{5CDF2C82-841E-4546-9722-0CF74078229A}")

_E_RENDER = 0
_E_CAPTURE = 1
_E_CONSOLE = 0


class IAudioEndpointVolume(IUnknown):
    """Hand-declared vtable up through GetMasterVolumeLevelScalar.

    The earlier slots are declared (signatures from endpointvolume.h) only so later slots land at
    the right offset; only Set/GetMasterVolumeLevelScalar are ever called.
    """

    _iid_ = IID_IAudioEndpointVolume
    _methods_ = [
        COMMETHOD([], HRESULT, "RegisterControlChangeNotify", (["in"], c_void_p, "notify")),
        COMMETHOD([], HRESULT, "UnregisterControlChangeNotify", (["in"], c_void_p, "notify")),
        COMMETHOD([], HRESULT, "GetChannelCount", (["out"], POINTER(c_uint32), "count")),
        COMMETHOD(
            [],
            HRESULT,
            "SetMasterVolumeLevel",
            (["in"], c_float, "levelDB"),
            (["in"], c_void_p, "eventContext"),
        ),
        COMMETHOD(
            [],
            HRESULT,
            "SetMasterVolumeLevelScalar",
            (["in"], c_float, "level"),
            (["in"], c_void_p, "eventContext"),
        ),
        COMMETHOD([], HRESULT, "GetMasterVolumeLevel", (["out"], POINTER(c_float), "levelDB")),
        COMMETHOD([], HRESULT, "GetMasterVolumeLevelScalar", (["out"], POINTER(c_float), "level")),
    ]


class IMMDevice(IUnknown):
    """OpenPropertyStore/GetId are declared for loopback.py, which reuses this class.

    GetId returns a raw c_void_p, not c_wchar_p: the string is CoTaskMemAlloc'd and the caller must
    free it; comtypes' automatic conversion would leak it (loopback polls it every second).
    """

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
        COMMETHOD(
            [],
            HRESULT,
            "OpenPropertyStore",
            (["in"], c_uint32, "access"),
            (["out"], POINTER(POINTER(IUnknown)), "properties"),
        ),
        COMMETHOD([], HRESULT, "GetId", (["out"], POINTER(c_void_p), "id")),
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


def _clamp_scalar(value: float) -> float:
    """Clamps into 0.0-1.0; COM-free so it is testable without an audio stack."""
    return max(0.0, min(1.0, value))


_thread_local = threading.local()


def _get_enumerator():
    """Thread-local enumerator: a COM pointer can't safely cross threads (see virtual_desktop)."""
    if not hasattr(_thread_local, "enumerator"):
        comtypes.CoInitialize()
        _thread_local.enumerator = comtypes.CoCreateInstance(
            CLSID_MMDeviceEnumerator, interface=IMMDeviceEnumerator, clsctx=CLSCTX_ALL
        )
    return _thread_local.enumerator


def _endpoint_volume(data_flow: int):
    device = _get_enumerator().GetDefaultAudioEndpoint(data_flow, _E_CONSOLE)
    raw = device.Activate(IID_IAudioEndpointVolume, CLSCTX_ALL, None)
    return raw.QueryInterface(IAudioEndpointVolume)


def get_output_volume():
    """Current speaker volume as a 0.0-1.0 scalar, or None if it couldn't be read."""
    try:
        return float(_endpoint_volume(_E_RENDER).GetMasterVolumeLevelScalar())
    except Exception:
        return None


def set_output_volume(scalar: float):
    """Set speaker volume to a 0.0-1.0 scalar. Returns the clamped value applied, or None on failure.

    Callers word their reply from the returned value, not the requested one.
    """
    clamped = _clamp_scalar(scalar)
    try:
        _endpoint_volume(_E_RENDER).SetMasterVolumeLevelScalar(clamped, None)
        return clamped
    except Exception:
        return None


def step_output_volume(delta: float):
    """Adjust speaker volume by a signed amount (read-then-write), clamped. Returns the new value or None.

    Only for "by N"; actions.py keeps VK_VOLUME_UP/DOWN taps for the no-amount case.
    """
    current = get_output_volume()
    if current is None:
        return None
    return set_output_volume(current + delta)


def get_input_volume():
    """Mic level (Settings -> Sound -> Input volume) as 0.0-1.0, or None. Read-only by design.

    Not the driver's separate "Microphone Boost", which this can't see: clipping can occur with a
    low reading here. main.py's per-utterance clipped-sample fraction is the authoritative signal.
    """
    try:
        return float(_endpoint_volume(_E_CAPTURE).GetMasterVolumeLevelScalar())
    except Exception:
        return None
