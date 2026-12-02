r"""
Names each physical display ("laptop", "monitor", ...) so window code and voice commands can say
"my monitor" instead of Windows' renumbering-prone `\\.\DISPLAYn` names.

Laptop-vs-external comes from QueryDisplayConfig's outputTechnology (raw ctypes), NOT the primary
flag (the primary is the external screen on the reference machine). If that query fails, fall back
to neutral "screen_N" names: never guess which one is the laptop.

Decisions: docs/decisions/screens-windows.md
"""

import contextlib
import ctypes
import re
import time
from ctypes import wintypes
from dataclasses import dataclass
from typing import Optional

import win32api

# DISPLAYCONFIG_OUTPUT_TECHNOLOGY_INTERNAL (wingdi.h); ctypes has no named constant.
_OUTPUT_TECHNOLOGY_INTERNAL = 0x80000000
_QDC_ONLY_ACTIVE_PATHS = 2
_DISPLAYCONFIG_DEVICE_INFO_GET_TARGET_NAME = 2


class _LUID(ctypes.Structure):
    _fields_ = [("LowPart", wintypes.DWORD), ("HighPart", wintypes.LONG)]


class _DISPLAYCONFIG_PATH_SOURCE_INFO(ctypes.Structure):
    _fields_ = [
        ("adapterId", _LUID),
        ("id", wintypes.UINT),
        ("modeInfoIdx", wintypes.UINT),
        ("statusFlags", wintypes.UINT),
    ]


class _DISPLAYCONFIG_PATH_TARGET_INFO(ctypes.Structure):
    _fields_ = [
        ("adapterId", _LUID),
        ("id", wintypes.UINT),
        ("modeInfoIdx", wintypes.UINT),
        ("outputTechnology", wintypes.UINT),
        ("rotation", wintypes.UINT),
        ("scaling", wintypes.UINT),
        ("refreshRateNumerator", wintypes.UINT),
        ("refreshRateDenominator", wintypes.UINT),
        ("scanLineOrdering", wintypes.UINT),
        ("targetAvailable", wintypes.BOOL),
        ("statusFlags", wintypes.UINT),
    ]


class _DISPLAYCONFIG_PATH_INFO(ctypes.Structure):
    _fields_ = [
        ("sourceInfo", _DISPLAYCONFIG_PATH_SOURCE_INFO),
        ("targetInfo", _DISPLAYCONFIG_PATH_TARGET_INFO),
        ("flags", wintypes.UINT),
    ]


class _DISPLAYCONFIG_MODE_INFO(ctypes.Structure):
    # Union past the header is never read; a fixed blob keeps the array stride correct.
    _fields_ = [
        ("infoType", wintypes.UINT),
        ("id", wintypes.UINT),
        ("adapterId", _LUID),
        ("_blob", ctypes.c_byte * 64),
    ]


class _DISPLAYCONFIG_DEVICE_INFO_HEADER(ctypes.Structure):
    _fields_ = [
        ("type", wintypes.UINT),
        ("size", wintypes.UINT),
        ("adapterId", _LUID),
        ("id", wintypes.UINT),
    ]


class _DISPLAYCONFIG_TARGET_DEVICE_NAME(ctypes.Structure):
    _fields_ = [
        ("header", _DISPLAYCONFIG_DEVICE_INFO_HEADER),
        ("flags", wintypes.UINT),
        ("outputTechnology", wintypes.UINT),
        ("edidManufactureId", wintypes.USHORT),
        ("edidProductCodeId", wintypes.USHORT),
        ("connectorInstance", wintypes.UINT),
        ("monitorFriendlyDeviceName", wintypes.WCHAR * 64),
        ("monitorDevicePath", wintypes.WCHAR * 128),
    ]


class _DISPLAYCONFIG_SOURCE_DEVICE_NAME(ctypes.Structure):
    _fields_ = [
        ("header", _DISPLAYCONFIG_DEVICE_INFO_HEADER),
        ("viewGdiDeviceName", wintypes.WCHAR * 32),
    ]


@dataclass(frozen=True)
class MonitorInfo:
    device: str  # GDI name, e.g. r"\\.\DISPLAY1" -- NOT stable across replug, join key only
    key: str  # stable spoken name: "laptop", "monitor" (or "monitor_2", ...), or "screen_N" on fallback
    is_internal: bool
    is_primary: bool
    friendly_name: str  # "" for an internal panel or when unavailable
    rect: "tuple[int, int, int, int]"  # (left, top, right, bottom), DPI-virtualized coords
    work_rect: "tuple[int, int, int, int]"


def _query_output_technologies() -> "dict[str, int]":
    """
    GDI device name -> outputTechnology for every active path. Returns {} on any failure; the
    caller then falls back to neutral naming.
    """
    try:
        user32 = ctypes.windll.user32
        num_paths = wintypes.UINT()
        num_modes = wintypes.UINT()
        if user32.GetDisplayConfigBufferSizes(
            _QDC_ONLY_ACTIVE_PATHS, ctypes.byref(num_paths), ctypes.byref(num_modes)
        ):
            return {}
        paths = (_DISPLAYCONFIG_PATH_INFO * num_paths.value)()
        modes = (_DISPLAYCONFIG_MODE_INFO * num_modes.value)()
        if user32.QueryDisplayConfig(
            _QDC_ONLY_ACTIVE_PATHS,
            ctypes.byref(num_paths),
            paths,
            ctypes.byref(num_modes),
            modes,
            None,
        ):
            return {}

        result: "dict[str, int]" = {}
        for i in range(num_paths.value):
            path = paths[i]
            source = _DISPLAYCONFIG_SOURCE_DEVICE_NAME()
            source.header.type = 1  # DISPLAYCONFIG_DEVICE_INFO_GET_SOURCE_NAME
            source.header.size = ctypes.sizeof(source)
            source.header.adapterId = path.sourceInfo.adapterId
            source.header.id = path.sourceInfo.id
            if user32.DisplayConfigGetDeviceInfo(ctypes.byref(source)):
                continue
            result[source.viewGdiDeviceName] = path.targetInfo.outputTechnology
        return result
    except Exception:
        return {}


def _classify(
    raw_monitors: "list[tuple[str, tuple, tuple, bool]]",
    output_technologies: "dict[str, int]",
) -> "list[MonitorInfo]":
    """
    Pure. `raw_monitors` is (device, rect, work_rect, is_primary); `output_technologies` may be {}.

    The internal panel is "laptop"; externals are "monitor", "monitor_2", ... If technologies are
    missing for any device, every monitor gets "screen_1", "screen_2", ... (fails closed).
    """
    known = output_technologies and all(device in output_technologies for device, *_ in raw_monitors)
    if not known:
        return [
            MonitorInfo(
                device=device,
                key=f"screen_{i + 1}",
                is_internal=False,
                is_primary=is_primary,
                friendly_name="",
                rect=rect,
                work_rect=work_rect,
            )
            for i, (device, rect, work_rect, is_primary) in enumerate(raw_monitors)
        ]

    external_count = 0
    result = []
    for device, rect, work_rect, is_primary in raw_monitors:
        is_internal = output_technologies[device] == _OUTPUT_TECHNOLOGY_INTERNAL
        if is_internal:
            key = "laptop"
        else:
            external_count += 1
            key = "monitor" if external_count == 1 else f"monitor_{external_count}"
        result.append(
            MonitorInfo(
                device=device,
                key=key,
                is_internal=is_internal,
                is_primary=is_primary,
                friendly_name="",
                rect=rect,
                work_rect=work_rect,
            )
        )
    return result


# Short TTL instead of a display-change event (needs a message pump); called per candidate window.
_CACHE_TTL_SECONDS = 10.0
_cache: "Optional[list[MonitorInfo]]" = None
_cache_ts = 0.0


def list_monitors(*, force_refresh: bool = False) -> "list[MonitorInfo]":
    """All active monitors, classified, cached for _CACHE_TTL_SECONDS."""
    global _cache, _cache_ts
    now = time.monotonic()
    if not force_refresh and _cache is not None and (now - _cache_ts) < _CACHE_TTL_SECONDS:
        return _cache

    raw = []
    for handle, _hdc, _rect in win32api.EnumDisplayMonitors():
        info = win32api.GetMonitorInfo(handle)
        raw.append((info["Device"], info["Monitor"], info["Work"], bool(info["Flags"] & 1)))

    technologies = _query_output_technologies()
    _cache = _classify(raw, technologies)
    _cache_ts = now
    return _cache


# --- physical pixels, for screen grabs only ---------------------------------
# Rects here are DPI-virtualized (process is DPI-unaware); PIL ImageGrab uses physical pixels.
# Switch awareness per thread only around the grab, never process-wide (see plan_move_rect).
# See docs/decisions/system-actions.md
_DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
_user32_dpi = ctypes.WinDLL("user32")  # own function objects, so these argtypes stay local
_user32_dpi.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p
_user32_dpi.SetThreadDpiAwarenessContext.argtypes = [ctypes.c_void_p]


@contextlib.contextmanager
def physical_pixels():
    """Win32 geometry calls inside this block return physical pixels, matching ImageGrab's own coordinates."""
    previous = _user32_dpi.SetThreadDpiAwarenessContext(_DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2)
    try:
        yield
    finally:
        if previous:
            _user32_dpi.SetThreadDpiAwarenessContext(previous)


def physical_rect(device: str) -> "Optional[tuple[int, int, int, int]]":
    """A monitor's full bounds in physical pixels, by its GDI device name (MonitorInfo.device); None if it's gone."""
    with physical_pixels():
        for handle, _hdc, _rect in win32api.EnumDisplayMonitors():
            info = win32api.GetMonitorInfo(handle)
            if info["Device"] == device:
                return tuple(info["Monitor"])
    return None


def monitor_key_for_point(x: int, y: int) -> Optional[str]:
    """The key of whichever monitor contains (x, y), or None if it's off every screen."""
    for monitor in list_monitors():
        left, top, right, bottom = monitor.rect
        if left <= x < right and top <= y < bottom:
            return monitor.key
    return None


def monitor_key_for_rect(rect: "tuple[int, int, int, int]") -> Optional[str]:
    """The key of whichever monitor contains the rect's center point."""
    left, top, right, bottom = rect
    return monitor_key_for_point((left + right) // 2, (top + bottom) // 2)


# --- spoken-mention resolution --------------------------------------------
# Word -> monitor key, shared by describe_screen and any command naming a screen.
# Numbered forms are deliberately absent: enumeration order has no user-facing meaning.
_LAPTOP_WORDS = {"laptop", "internal", "builtin", "notebook"}
_EXTERNAL_WORDS = {"monitor", "external", "display", "big"}
_OTHER_WORDS = {"other", "another", "opposite", "second"}
_THIS_WORDS = {"this", "here", "current"}
_SCREEN_NOUNS = {"screen", "monitor", "display", "laptop"}
_NUMBER_WORDS = {
    "one", "two", "three", "four", "five", "1", "2", "3", "4", "5",
    "first", "second", "third", "fourth", "fifth",
}
_DESTINATION_MARKERS = {"to", "onto", "into"}
_WORD_RE = re.compile(r"[a-z0-9]+")


def spoken_words(text: str) -> "list[str]":
    """Lowercase tokens; apostrophes dropped, punctuation ignored."""
    return _WORD_RE.findall(text.lower().replace("'", ""))


def destination_clause(text: str) -> str:
    """
    Pure. Words after the last "to"/"onto"/"into", cut at "from", so a named source screen is never
    the target: "from my laptop to the monitor" -> "the monitor".
    """
    words = spoken_words(text)
    markers = [i for i, word in enumerate(words) if word in _DESTINATION_MARKERS]
    clause = words[markers[-1] + 1:] if markers else words
    if "from" in clause:
        clause = clause[: clause.index("from")]
    return " ".join(clause)


def mentions_screen(text: str) -> bool:
    """Pure. True if text names a physical screen; "desktop" is not one."""
    return bool(set(spoken_words(text)) & (_SCREEN_NOUNS | _LAPTOP_WORDS | {"external"}))


def resolve_monitor_mention(
    text: str, monitors_list: "list[MonitorInfo]", current_key: "Optional[str]" = None
) -> "tuple[Optional[str], str]":
    """
    Pure. Resolve a spoken screen mention ("my laptop", "the other monitor") to a monitor key.
    Returns (key, "ok") or (None, reason):
      "none" no screen word (not an error); "unnamed" word used but no monitor matches (incl.
      fail-closed screen_N naming); "numbered" declined, never guessed; "single" "other" with one
      monitor; "ambiguous" "other" with 3+ monitors.
    """
    words = set(spoken_words(text))
    if words & _NUMBER_WORDS:
        return None, "numbered"
    if not words & (_SCREEN_NOUNS | _OTHER_WORDS | _THIS_WORDS):
        return None, "none"

    by_key = {m.key: m for m in monitors_list}

    # "other" is checked before the laptop/external words: "my other monitor" said while on the
    # monitor means the laptop, not "stay here".
    if words & _OTHER_WORDS:
        if len(monitors_list) <= 1:
            return None, "single"
        if current_key and len(monitors_list) == 2:
            other = next((m for m in monitors_list if m.key != current_key), None)
            return (other.key, "ok") if other else (None, "unnamed")
        return None, "ambiguous"

    if words & _LAPTOP_WORDS:
        laptop = next((m for m in monitors_list if m.is_internal), None)
        return (laptop.key, "ok") if laptop else (None, "unnamed")

    if words & _EXTERNAL_WORDS:
        external = by_key.get("monitor")
        return (external.key, "ok") if external else (None, "unnamed")

    if words & _THIS_WORDS and current_key:
        return current_key, "ok"

    return None, "none"


# --- move-target geometry --------------------------------------------------


def plan_move_rect(
    window_rect: "tuple[int, int, int, int]",
    source_work: "tuple[int, int, int, int]",
    target_work: "tuple[int, int, int, int]",
    min_size: "tuple[int, int]" = (320, 200),
) -> "tuple[int, int, int, int]":
    """
    Pure. Proportionally remap window_rect from source_work into target_work (relative position
    and size preserved, like Win+Shift+Arrow), clamped inside target_work with a min_size floor.
    Zero-area work rects fall back to an inset placement.

    Not DPI compensation: the process is DPI-unaware, so all rects share one virtualized space.
    Never add SetProcessDpiAwareness; it would change every rect this module and window_context
    produce.
    """
    sl, st, sr, sb = source_work
    sw, sh = sr - sl, sb - st
    tl, tt, tr, tb = target_work
    tw, th = tr - tl, tb - tt

    if sw <= 0 or sh <= 0 or tw <= 0 or th <= 0:
        margin = 40
        new_l, new_t = tl + margin, tt + margin
        new_r = max(new_l + min_size[0], tr - margin)
        new_b = max(new_t + min_size[1], tb - margin)
        return (new_l, new_t, new_r, new_b)

    wl, wt, wr, wb = window_rect
    ww, wh = wr - wl, wb - wt

    rel_x = (wl - sl) / sw
    rel_y = (wt - st) / sh
    rel_w = ww / sw
    rel_h = wh / sh

    new_w = max(min_size[0], min(tw, rel_w * tw))
    new_h = max(min_size[1], min(th, rel_h * th))
    new_l = tl + rel_x * tw
    new_t = tt + rel_y * th

    new_l = max(tl, min(new_l, tr - new_w))
    new_t = max(tt, min(new_t, tb - new_h))

    return (int(new_l), int(new_t), int(new_l + new_w), int(new_t + new_h))
