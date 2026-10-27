"""
Ranks already-matched candidate windows for "which one did you mean" (hint words, visibility,
monitor, recency). Knows nothing about apps or apps_registry: decision logic (extract_hints,
rank_windows, CycleTracker) is pure; win32 is confined to enrich_windows/foreground_monitor_key.

Decisions: docs/decisions/window-context.md
"""

import ctypes
import re
from dataclasses import dataclass
from typing import Optional

import win32gui

import monitors
from virtual_desktop import is_window_on_current_desktop

# DWM cloaks windows on other desktops and suspended/ghost UWP windows that IsWindowVisible still
# reports. Not used by rank_windows: it filters ghost windows out of screen descriptions;
# is_window_on_current_desktop stays the fail-closed authority.
_DWM_CLOAKED = 14


def _is_cloaked(hwnd: int) -> bool:
    try:
        value = ctypes.c_int(0)
        ctypes.windll.dwmapi.DwmGetWindowAttribute(hwnd, _DWM_CLOAKED, ctypes.byref(value), ctypes.sizeof(value))
        return bool(value.value)
    except Exception:
        return False


@dataclass(frozen=True)
class WindowInfo:
    hwnd: int
    title: str
    monitor_key: Optional[str]
    z_index: int  # position in the input list -- see enrich_windows
    is_foreground: bool
    is_minimized: bool
    is_cloaked: bool
    on_current_desktop: bool


def enrich_windows(hwnds: "list[int]") -> "list[WindowInfo]":
    """
    Ranking metadata for already-matched hwnds. z_index is the input order, assumed to be
    EnumWindows Z-order (topmost/most recent first; observed, undocumented): a cheap MRU proxy.
    A stale/closed hwnd is dropped, never fatal to the others.
    """
    result = []
    for z_index, hwnd in enumerate(hwnds):
        try:
            if not win32gui.IsWindow(hwnd):
                continue
            # Not GetWindowRect: a minimized window reports an off-screen iconic rect that maps to
            # no monitor; rcNormalPosition is the restored position regardless of state.
            rect = win32gui.GetWindowPlacement(hwnd)[4]
            result.append(
                WindowInfo(
                    hwnd=hwnd,
                    title=win32gui.GetWindowText(hwnd),
                    monitor_key=monitors.monitor_key_for_rect(rect),
                    z_index=z_index,
                    is_foreground=(hwnd == win32gui.GetForegroundWindow()),
                    is_minimized=win32gui.IsIconic(hwnd),
                    is_cloaked=_is_cloaked(hwnd),
                    on_current_desktop=is_window_on_current_desktop(hwnd),
                )
            )
        except Exception:
            continue
    return result


def foreground_monitor_key() -> Optional[str]:
    """
    Monitor of the foreground window (rank_windows' "current screen" bias). None on a 0 or stale
    handle: GetForegroundWindow can return either and win32gui raises on them.
    """
    fg_hwnd = win32gui.GetForegroundWindow()
    if not fg_hwnd or not win32gui.IsWindow(fg_hwnd):
        return None
    try:
        return monitors.monitor_key_for_rect(win32gui.GetWindowRect(fg_hwnd))
    except Exception:
        return None


# Command verbs/fillers, not a general stopword list. A missed one is harmless: a token matching
# every window is dropped by rank_windows.
_STOPWORDS = frozenset(
    {
        "the",
        "a",
        "an",
        "my",
        "me",
        "please",
        "can",
        "you",
        "could",
        "would",
        "open",
        "bring",
        "pull",
        "switch",
        "go",
        "up",
        "to",
        "over",
        "on",
        "in",
        "window",
        "tab",
        "with",
        "that",
        "one",
        "for",
        "and",
    }
)

_WORD_RE = re.compile(r"[a-z0-9]+")


def _words(text: str) -> "list[str]":
    return _WORD_RE.findall(text.lower().replace("_", " ").replace("-", " "))


def extract_hints(text: str, extra_stopwords: "frozenset[str]" = frozenset()) -> "set[str]":
    """
    Tokens left after dropping command fillers and extra_stopwords (the app's own name):
    "bring up the chrome window with the football" -> {"football"}. Tokens under 3 chars are
    dropped. An empty set means no title preference.
    """
    stop = _STOPWORDS | extra_stopwords
    return {word for word in _words(text) if len(word) >= 3 and word not in stop}


def _score(window: WindowInfo, hint_tokens: "set[str]", preferred_monitor: Optional[str]) -> tuple:
    """
    Lexicographic, sorted high-first: hint matches, not minimized, on the preferred monitor,
    recency (z-order). A tuple, not a weighted sum, so a spoken hint always wins.
    """
    title_words = set(_words(window.title))
    hint_matches = len(hint_tokens & title_words) if hint_tokens else 0
    return (
        hint_matches,
        not window.is_minimized,
        window.monitor_key is not None and window.monitor_key == preferred_monitor,
        -window.z_index,
    )


def rank_windows(
    windows: "list[WindowInfo]",
    *,
    hint_tokens: "set[str]" = frozenset(),
    preferred_monitor: Optional[str] = None,
) -> "list[WindowInfo]":
    """Best guess first. Hint tokens present in every candidate discriminate nothing: dropped."""
    if hint_tokens and windows:
        titles = [set(_words(w.title)) for w in windows]
        hint_tokens = {token for token in hint_tokens if not all(token in title for title in titles)}
    return sorted(windows, key=lambda w: _score(w, hint_tokens, preferred_monitor), reverse=True)


class CycleTracker:
    """
    Repeating the same request within CYCLE_WINDOW_SECONDS cycles to the next-best candidate.

    The candidate list is frozen on the first request and never re-ranked on a repeat: focusing
    reorders Z-order and "the other one" would oscillate between two windows. `now` is a
    parameter for testability.
    """

    CYCLE_WINDOW_SECONDS = 12.0

    def __init__(self) -> None:
        self._key: Optional[tuple] = None
        self._hwnds: "tuple[int, ...]" = ()
        self._index = 0
        self._last_ts = 0.0

    def choose(self, key: tuple, ranked: "list[WindowInfo]", now: float) -> Optional[WindowInfo]:
        """
        `key` identifies "the same ask", e.g. (action, app_key, frozenset(hint_tokens)); a new key
        restarts at index 0. Returns None if `ranked` is empty.
        """
        if not ranked:
            self._key = None
            return None

        by_hwnd = {w.hwnd: w for w in ranked}
        is_repeat = key == self._key and (now - self._last_ts) <= self.CYCLE_WINDOW_SECONDS and self._hwnds

        if is_repeat:
            # Prune hwnds closed since the list was frozen; keep order and position.
            surviving = [h for h in self._hwnds if h in by_hwnd]
            if surviving:
                self._index = (self._index + 1) % len(surviving)
                self._hwnds = tuple(surviving)
            else:
                is_repeat = False  # everything from the old cycle is gone -- start over below

        if not is_repeat:
            self._key = key
            self._hwnds = tuple(w.hwnd for w in ranked)
            self._index = 0

        self._last_ts = now
        chosen_hwnd = self._hwnds[self._index]
        return by_hwnd.get(chosen_hwnd, ranked[0])
