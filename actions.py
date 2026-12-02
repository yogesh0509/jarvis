"""
Execution layer: every action the matcher/LLM can trigger is a plain function reachable only via
ACTIONS; callers look up a key, never run a generated string or command. App-targeted actions also
re-check `app_key in APPS` here (apps_registry.APPS is the boundary for "apps in general"), so a
malformed grammar output still can't name an unregistered app.

Decisions: docs/decisions/system-actions.md
"""

import ctypes
import datetime
import difflib
import os
import re
import subprocess
import time
from pathlib import Path

import psutil
import pywintypes
import win32api
import win32con
import win32console
import win32gui
import win32process
import win32profile
import win32security
from pathvalidate import sanitize_filename
from win32com.shell import shell, shellcon
from PIL import ImageGrab

import app_titles
import audio_endpoint
import fuzzy_match
import memory
import monitors
import phrases
import places
import slots
import timers
import virtual_desktop
import window_context
from apps_registry import APPS
from virtual_desktop import is_window_on_current_desktop
from typing import NamedTuple


class Outcome(NamedTuple):
    """
    What an action did, not just what it says; every ACTIONS entry returns one.

    "ok": worked. "no_effect": understood, nothing to do (already focused, nothing to minimise) -- not
    a failure. "failed": attempted and didn't, or couldn't be serviced (unregistered app, no window).
    dispatch_llm_action wraps a bare str as Outcome(text, "ok"); tests mock ACTIONS with plain lambdas.
    See docs/decisions/feedback-outcome.md.
    """

    text: str
    status: str = "ok"  # "ok" | "no_effect" | "failed"


def _process_exe_name(hwnd) -> str:
    try:
        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        return psutil.Process(pid).name().lower()
    except (psutil.NoSuchProcess, psutil.AccessDenied, OSError):
        return ""


def _own_terminal_window() -> int:
    """The terminal window hosting Jarvis's own console (the HUD): never a voice target. 0 if none."""
    try:
        console = win32console.GetConsoleWindow()
        return win32gui.GetAncestor(console, win32con.GA_ROOTOWNER) if console else 0
    except Exception:
        return 0


def _matches_app(hwnd, app_key: str) -> bool:
    entry = APPS[app_key]
    if not win32gui.IsWindowVisible(hwnd) or not win32gui.GetWindowText(hwnd):
        return False
    if hwnd == _own_terminal_window():
        return False
    # Chrome_WidgetWin_1 is shared by every Electron app (VS Code, Discord, ...), so the window class
    # alone can't identify Chrome; the owning exe name must match too.
    if entry.get("window_class") and win32gui.GetClassName(hwnd) != entry["window_class"]:
        return False
    if _process_exe_name(hwnd) not in [p.lower() for p in entry["process_names"]]:
        return False
    title_contains = entry.get("title_contains")
    if title_contains and title_contains.lower() not in win32gui.GetWindowText(hwnd).lower():
        return False
    return True


def _find_app_windows(app_key: str, current_desktop_only: bool = True) -> list[int]:
    found: list[int] = []
    win32gui.EnumWindows(lambda hwnd, _: found.append(hwnd) if _matches_app(hwnd, app_key) else None, None)
    if current_desktop_only:
        found = [hwnd for hwnd in found if is_window_on_current_desktop(hwnd)]
    return found


def _force_foreground(hwnd: int) -> None:
    """
    Raise hwnd to the foreground; never raises.

    AttachThreadInput borrows the listener's recent-input status to get past the foreground lock, but
    fails "Access denied" against elevated windows -- hence the fallback to plain SetForegroundWindow,
    then BringWindowToTop. No synthetic Alt tap: it toggles menu-bar focus in VS Code and others.
    See docs/decisions/screens-windows.md.
    """
    if win32gui.IsIconic(hwnd):
        win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)

    fg_hwnd = win32gui.GetForegroundWindow()
    fg_thread = win32process.GetWindowThreadProcessId(fg_hwnd)[0] if fg_hwnd else 0
    target_thread = win32process.GetWindowThreadProcessId(hwnd)[0]
    current_thread = win32api.GetCurrentThreadId()

    attached_fg = attached_target = False
    try:
        try:
            if fg_thread and fg_thread != current_thread:
                win32process.AttachThreadInput(current_thread, fg_thread, True)
                attached_fg = True
            if target_thread != current_thread:
                win32process.AttachThreadInput(current_thread, target_thread, True)
                attached_target = True
            win32gui.SetForegroundWindow(hwnd)
        finally:
            if attached_fg:
                win32process.AttachThreadInput(current_thread, fg_thread, False)
            if attached_target:
                win32process.AttachThreadInput(current_thread, target_thread, False)
    except Exception:
        try:
            win32gui.SetForegroundWindow(hwnd)
        except Exception:
            try:
                win32gui.BringWindowToTop(hwnd)
            except Exception:
                pass


# One shared tracker across every focus_or_launch_app call (see window_context.CycleTracker).
_cycle = window_context.CycleTracker()


def _app_hint_stopwords(app_key: str) -> "frozenset[str]":
    """
    Words to strip from a voice hint before matching window titles: the app's own name and
    process-name stems appear in every candidate title, so they carry no disambiguating information.
    """
    words = {app_key.replace("_", " ")}
    for name in APPS.get(app_key, {}).get("process_names", ()):
        words.add(os.path.splitext(name)[0].lower())
    stopwords: "set[str]" = set()
    for phrase in words:
        stopwords.update(phrase.split())
    return frozenset(stopwords)


def _choose_window(app_key: str, windows: "list[int]", hint_text: str) -> int:
    """
    Pick among several windows of one app: title hint, visibility, current monitor, recency
    (window_context.rank_windows). A repeated request cycles to the next-best candidate.
    """
    infos = window_context.enrich_windows(windows)
    if not infos:
        # Every candidate went stale between enumeration and here; _force_foreground tolerates a dead hwnd.
        return windows[0]

    hint_tokens = window_context.extract_hints(hint_text, _app_hint_stopwords(app_key))
    ranked = window_context.rank_windows(
        infos, hint_tokens=hint_tokens, preferred_monitor=window_context.foreground_monitor_key()
    )
    chosen = _cycle.choose((app_key, frozenset(hint_tokens)), ranked, time.time())
    return chosen.hwnd if chosen is not None else windows[0]


def focus_or_launch_app(app_key: str, hint_text: str = "") -> Outcome:
    """
    Only the *current* virtual desktop counts: a window on another desktop isn't "already up"
    (focusing it would switch desktops), so a fresh instance opens here. hint_text (raw utterance)
    only picks which window to raise when several are open, never whether to launch.
    """
    if app_key not in APPS:
        return Outcome(phrases.pick("app_not_registered", app=app_key), "failed")

    windows = _find_app_windows(app_key, current_desktop_only=True)
    if windows:
        target = _choose_window(app_key, windows, hint_text) if len(windows) > 1 else windows[0]
        _force_foreground(target)
        return Outcome(phrases.pick("focus_already_here"), "no_effect")

    was_running_elsewhere = bool(_find_app_windows(app_key, current_desktop_only=False))

    subprocess.Popen(APPS[app_key]["launch_command"], shell=True)
    for _ in range(20):
        time.sleep(0.25)
        windows = _find_app_windows(app_key, current_desktop_only=True)
        if windows:
            _force_foreground(windows[0])
            if was_running_elsewhere:
                return Outcome(phrases.pick("focus_other_desktop"), "ok")
            return Outcome(phrases.pick("focus_launched"), "ok")
    return Outcome(phrases.pick("focus_launched_no_window"), "failed")


def minimize_app(app_key: str) -> Outcome:
    if app_key not in APPS:
        return Outcome(phrases.pick("app_not_registered", app=app_key), "failed")
    windows = _find_app_windows(app_key, current_desktop_only=True)
    if not windows:
        return Outcome(phrases.pick("minimize_nothing"), "no_effect")
    for hwnd in windows:
        win32gui.ShowWindow(hwnd, win32con.SW_MINIMIZE)
    return Outcome(phrases.pick("minimize_ok"), "ok")


def maximize_app(app_key: str) -> Outcome:
    """Like minimize_app: only acts on an already-open window on the current desktop, never launches."""
    if app_key not in APPS:
        return Outcome(phrases.pick("app_not_registered", app=app_key), "failed")
    windows = _find_app_windows(app_key, current_desktop_only=True)
    if not windows:
        return Outcome(phrases.pick("maximize_nothing"), "no_effect")
    for hwnd in windows:
        win32gui.ShowWindow(hwnd, win32con.SW_MAXIMIZE)
    return Outcome(phrases.pick("maximize_ok"), "ok")


_REPO_FUZZY_CUTOFF = 0.72
# Looser than fuzzy_match's 0.80: candidates are only open VS Code windows, so a wrong pick just
# focuses another real repo. See docs/decisions/transcription.md.


def _best_fuzzy_repo_match(normalized_query: str, candidates: "list[tuple[int, str]]"):
    """
    Pure matching logic for focus_vscode_repo's fallback (testable with no window manager).
    candidates: (hwnd, normalized_title) pairs the exact substring check failed to place. Returns the
    hwnd of the best title n-gram scoring >= _REPO_FUZZY_CUTOFF, else None.
    """
    best_hwnd = None
    best_ratio = 0.0
    for hwnd, title in candidates:
        for phrase in fuzzy_match.ngrams(title.split()):
            ratio = difflib.SequenceMatcher(None, normalized_query, phrase).ratio()
            if ratio > best_ratio:
                best_ratio = ratio
                best_hwnd = hwnd
    if best_hwnd is not None and best_ratio >= _REPO_FUZZY_CUTOFF:
        return best_hwnd
    return None


def _code_windows() -> "list[tuple[int, str]]":
    """(hwnd, title) of every visible VS Code window, all desktops."""
    found: "list[tuple[int, str]]" = []

    def _enum(hwnd, _):
        title = win32gui.GetWindowText(hwnd)
        if win32gui.IsWindowVisible(hwnd) and title and _process_exe_name(hwnd) == "code.exe":
            found.append((hwnd, title))

    win32gui.EnumWindows(_enum, None)
    return found


def _repo_windows(repo_key: str) -> "list[int]":
    folder = places.REPOS[repo_key]["folder"].lower()
    return [hwnd for hwnd, title in _code_windows() if (app_titles.vscode_root(title) or "").lower() == folder]


_REPO_OPEN_TIMEOUT = 20.0


def _focus_or_open_repo(repo_key: str) -> Outcome:
    """A places.REPOS entry: raise its window (any desktop), else open it; ok once the window exists."""
    spoken = places.REPOS[repo_key]["spoken"]
    windows = _repo_windows(repo_key)
    if windows:
        current_desktop = [hwnd for hwnd in windows if is_window_on_current_desktop(hwnd)]
        _force_foreground((current_desktop or windows)[0])
        return Outcome(phrases.pick("vscode_switching", repo=spoken), "ok")

    subprocess.Popen(places.repo_launch_command(repo_key), shell=True)
    if not _poll_until(lambda: bool(_repo_windows(repo_key)), timeout=_REPO_OPEN_TIMEOUT, interval=0.25):
        return Outcome(phrases.pick("vscode_open_no_window", repo=spoken), "failed")
    _force_foreground(_repo_windows(repo_key)[0])
    return Outcome(phrases.pick("vscode_opening", repo=spoken), "ok")


def focus_vscode_repo(repo_name: str) -> Outcome:
    """
    A places.REPOS name focuses or opens that repo. Any other repo_name is free text substring-matched
    against open Code.exe titles (worst case: the wrong window), crossing virtual desktops, with a
    fuzzy fallback against real windows only; priming Whisper with repo names caused false
    dispatches (docs/decisions/transcription.md).
    """
    repo_key = places.find_repo(repo_name)
    if repo_key is not None:
        return _focus_or_open_repo(repo_key)

    normalized = repo_name.lower().replace("_", " ").replace("-", " ")
    all_code_windows = [(hwnd, title.lower().replace("_", " ").replace("-", " ")) for hwnd, title in _code_windows()]
    found = [hwnd for hwnd, title in all_code_windows if normalized in title]

    if not found:
        fuzzy_hwnd = _best_fuzzy_repo_match(normalized, all_code_windows)
        if fuzzy_hwnd is not None:
            found = [fuzzy_hwnd]

    if not found:
        return Outcome(phrases.pick("vscode_no_window", repo=repo_name), "failed")

    current_desktop = [hwnd for hwnd in found if is_window_on_current_desktop(hwnd)]
    target = current_desktop or found
    _force_foreground(target[0])
    return Outcome(phrases.pick("vscode_switching", repo=repo_name), "ok")


def switch_desktop(direction: str) -> Outcome:
    """Synthesizes the built-in Ctrl+Win+Left/Right; no absolute desktop numbers (no stable public API)."""
    vk_arrow = win32con.VK_RIGHT if direction == "next" else win32con.VK_LEFT
    win32api.keybd_event(win32con.VK_LWIN, 0, 0, 0)
    win32api.keybd_event(win32con.VK_CONTROL, 0, 0, 0)
    win32api.keybd_event(vk_arrow, 0, 0, 0)
    time.sleep(0.05)
    win32api.keybd_event(vk_arrow, 0, win32con.KEYEVENTF_KEYUP, 0)
    win32api.keybd_event(win32con.VK_CONTROL, 0, win32con.KEYEVENTF_KEYUP, 0)
    win32api.keybd_event(win32con.VK_LWIN, 0, win32con.KEYEVENTF_KEYUP, 0)
    return Outcome(phrases.pick("switch_desktop", direction=direction), "ok")


def snap_window(direction: str) -> Outcome:
    """Synthesizes Win+Left/Right on whatever has focus (no app parameter); names it in the reply."""
    fg_hwnd = win32gui.GetForegroundWindow()
    if fg_hwnd and fg_hwnd == _own_terminal_window():
        return Outcome(phrases.pick("own_window_focused"), "no_effect")
    vk_arrow = win32con.VK_LEFT if direction == "left" else win32con.VK_RIGHT
    win32api.keybd_event(win32con.VK_LWIN, 0, 0, 0)
    win32api.keybd_event(vk_arrow, 0, 0, 0)
    time.sleep(0.05)
    win32api.keybd_event(vk_arrow, 0, win32con.KEYEVENTF_KEYUP, 0)
    win32api.keybd_event(win32con.VK_LWIN, 0, win32con.KEYEVENTF_KEYUP, 0)
    app_key = _resolve_app_key_for_window(fg_hwnd) if fg_hwnd else None
    if app_key:
        return Outcome(phrases.pick("snap_app", app=_spoken_app_name(app_key), direction=direction), "ok")
    return Outcome(phrases.pick("snap", direction=direction), "ok")


def _tap_media_key(vk_code: int) -> None:
    win32api.keybd_event(vk_code, 0, 0, 0)
    win32api.keybd_event(vk_code, 0, win32con.KEYEVENTF_KEYUP, 0)


def _apply_volume_amount(hint_text: str, step_sign: int) -> "Outcome | None":
    """
    Shared by volume_up/volume_down. Returns the Outcome if the utterance carried a parseable amount,
    else None (caller falls back to a single key tap). An absolute amount ("set the volume to 30") is
    applied as given whatever step_sign is -- it fast-path matches volume_up's seeds by surface
    similarity only; step_sign matters just for relative amounts ("by 10").
    """
    amount = slots.parse_amount(hint_text)
    if amount is None:
        return None

    if amount.mode == "absolute":
        result = audio_endpoint.set_output_volume(amount.value / 100.0)
    else:
        result = audio_endpoint.step_output_volume(step_sign * amount.value / 100.0)

    if result is None:
        return Outcome(phrases.pick("volume_unavailable"), "failed")
    return Outcome(phrases.pick("volume_at", percent=round(result * 100)), "ok")


def volume_up(hint_text: str = "") -> Outcome:
    outcome = _apply_volume_amount(hint_text, +1)
    if outcome is not None:
        return outcome
    _tap_media_key(win32con.VK_VOLUME_UP)
    return Outcome(phrases.pick("volume_up"), "ok")


def volume_down(hint_text: str = "") -> Outcome:
    outcome = _apply_volume_amount(hint_text, -1)
    if outcome is not None:
        return outcome
    _tap_media_key(win32con.VK_VOLUME_DOWN)
    return Outcome(phrases.pick("volume_down"), "ok")


def toggle_mute() -> Outcome:
    _tap_media_key(win32con.VK_VOLUME_MUTE)
    return Outcome(phrases.pick("mute"), "ok")


def media_play_pause() -> Outcome:
    _tap_media_key(win32con.VK_MEDIA_PLAY_PAUSE)
    return Outcome(phrases.pick("play_pause"), "ok")


_WM_APPCOMMAND = 0x0319
_APPCOMMAND_MEDIA_PLAY = 46


def _spotify_windows() -> "list[int]":
    return _find_app_windows("spotify", current_desktop_only=False)


def _spotify_is_playing() -> bool:
    return any(app_titles.describe_spotify(win32gui.GetWindowText(hwnd)) for hwnd in _spotify_windows())


def play_music() -> Outcome:
    """
    Start Spotify playing, launching it first if it isn't running. "Play" is posted to Spotify's own
    window: it never toggles, and the global media key lands on whichever app holds the media
    session. ok only once the title shows a track. See docs/decisions/places.md.
    """
    if "spotify" not in APPS:
        return Outcome(phrases.pick("now_playing_no_spotify"), "failed")
    if not _spotify_windows():
        subprocess.Popen(APPS["spotify"]["launch_command"], shell=True)
        if not _poll_until(lambda: bool(_spotify_windows()), timeout=15, interval=0.25):
            return Outcome(phrases.pick("music_no_spotify_window"), "failed")
    elif _spotify_is_playing():
        return Outcome(phrases.pick("music_already_playing"), "no_effect")

    # Re-posted while it stays idle: a Spotify still starting up drops the first one.
    for _ in range(4):
        for hwnd in _spotify_windows():
            try:
                win32gui.PostMessage(hwnd, _WM_APPCOMMAND, hwnd, _APPCOMMAND_MEDIA_PLAY << 16)
            except Exception:
                pass
        if _poll_until(_spotify_is_playing, timeout=3, interval=0.1):
            return Outcome(phrases.pick("music_playing"), "ok")
    return Outcome(phrases.pick("music_not_started"), "failed")


def media_next_track() -> Outcome:
    _tap_media_key(win32con.VK_MEDIA_NEXT_TRACK)
    return Outcome(phrases.pick("next_track"), "ok")


def media_previous_track() -> Outcome:
    _tap_media_key(win32con.VK_MEDIA_PREV_TRACK)
    return Outcome(phrases.pick("prev_track"), "ok")


def lock_workstation() -> Outcome:
    """user32!LockWorkStation directly, not a simulated Win+L."""
    ctypes.windll.user32.LockWorkStation()
    return Outcome(phrases.pick("lock"), "ok")


# Must actually be *said* before restart_explorer acts (see its docstring).
_EXPLORER_WORDS = {"explorer", "taskbar", "shell"}

# Undocumented but stable: what the taskbar's Ctrl+Shift+right-click "Exit Explorer" posts to itself
# (a clean exit that saves tray state, not a kill).
_WM_EXIT_EXPLORER = win32con.WM_USER + 436


def _poll_until(predicate, timeout=0.5, interval=0.02):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


def _shell_tray_hwnd() -> int:
    """The taskbar's own window -- present exactly while an explorer.exe is running *as the shell*, not just as a folder window."""
    try:
        return win32gui.FindWindow("Shell_TrayWnd", None)
    except Exception:
        return 0


def _user_environment() -> "dict[str, str] | None":
    """
    Default environment built from the user's profile, not this process's (a relaunched shell would
    hand ours to every taskbar-launched app). None (inherit) if it can't be built.
    """
    try:
        token = win32security.OpenProcessToken(
            win32api.GetCurrentProcess(), win32security.TOKEN_QUERY | win32security.TOKEN_DUPLICATE
        )
        return win32profile.CreateEnvironmentBlock(token, False)
    except Exception:
        return None


def restart_explorer(hint_text: str = "") -> Outcome:
    """
    Restart the shell like Task Manager's Restart: stop explorer.exe, bring it back.

    Acts only when the utterance names the shell (_EXPLORER_WORDS or "start menu"): "restart my
    computer/the computer/windows" (0.84/0.86/0.91) clear the 0.80 fast-path threshold, so the guard
    lives here to cover both paths. Clean exit first, kill only if ignored; Winlogon's AutoRestartShell
    respawns only a killed shell, so wait before launching one (a second explorer.exe opens a stray
    folder window). ok only once the taskbar is back, then virtual_desktop.invalidate(). Open folder
    windows go down with the shell. See docs/decisions/system-actions.md.
    """
    lowered = hint_text.lower()
    if not (set(re.findall(r"[a-z]+", lowered)) & _EXPLORER_WORDS or "start menu" in lowered):
        return Outcome(phrases.pick("restart_explorer_unclear"), "no_effect")

    old_hwnd = _shell_tray_hwnd()
    if old_hwnd:
        try:
            _, pid = win32process.GetWindowThreadProcessId(old_hwnd)
            shell = psutil.Process(pid)
            win32gui.PostMessage(old_hwnd, _WM_EXIT_EXPLORER, 0, 0)
            try:
                shell.wait(timeout=5)
            except psutil.TimeoutExpired:
                shell.kill()
                shell.wait(timeout=3)
        except psutil.NoSuchProcess:
            pass
        except Exception:
            return Outcome(phrases.pick("restart_explorer_failed"), "failed")
        _poll_until(lambda: _shell_tray_hwnd() != 0, timeout=2, interval=0.1)

    if not _shell_tray_hwnd():
        explorer_exe = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "explorer.exe")
        try:
            subprocess.Popen([explorer_exe], env=_user_environment(), close_fds=True)
        except OSError:
            return Outcome(phrases.pick("restart_explorer_not_back"), "failed")

    if not _poll_until(lambda: _shell_tray_hwnd() != 0, timeout=15, interval=0.25):
        return Outcome(phrases.pick("restart_explorer_not_back"), "failed")
    virtual_desktop.invalidate()
    return Outcome(phrases.pick("restart_explorer_ok"), "ok")


def set_timer(hint_text: str = "") -> Outcome:
    """
    "Set a timer for ten minutes" / "remind me in an hour to stretch": duration and optional label are
    lexical hints from the raw utterance (slots.parse_duration/extract_reminder_label); scheduling
    lives in timers.py, a leaf module.
    """
    seconds = slots.parse_duration(hint_text)
    if seconds is None:
        return Outcome(phrases.pick("timer_no_duration"), "no_effect")
    label = slots.extract_reminder_label(hint_text)
    timers.set_timer(seconds, label)
    return Outcome(phrases.pick("timer_set", duration=slots.format_duration(seconds)), "ok")


def cancel_timer(hint_text: str = "") -> Outcome:
    """"Cancel the timer" / "cancel my stretch reminder"; a bare cancel's choice: timers.cancel_most_recent."""
    label = slots.extract_reminder_label(hint_text)
    cancelled = timers.cancel_most_recent(label)
    if cancelled is None:
        return Outcome(phrases.pick("timer_none_to_cancel"), "no_effect")
    return Outcome(phrases.pick("timer_cancelled"), "ok")


def list_timers() -> Outcome:
    """Read-only: "how much time is left" / "what timers do I have"."""
    active = timers.list_active()
    if not active:
        return Outcome(phrases.pick("timer_list_none"), "ok")
    remaining = max(0, round(active[0]["fires_at"] - time.time()))
    duration = slots.format_duration(remaining)
    if len(active) == 1:
        return Outcome(phrases.pick("timer_list_one", duration=duration), "ok")
    return Outcome(phrases.pick("timer_list_many", count=len(active), duration=duration), "ok")


_BATTERY_WORDS = {"battery", "charge", "charged", "charging"}
_MEMORY_WORDS = {"memory", "ram"}
_DISK_WORDS = {"disk", "storage", "space", "drive"}


def _detect_status_topics(hint_text: str) -> "list[str]":
    """Which of battery/memory/disk the utterance names (lexical hint); no topic word -> all three."""
    words = set(re.findall(r"[a-z]+", hint_text.lower()))
    topics = []
    if words & _BATTERY_WORDS:
        topics.append("battery")
    if words & _MEMORY_WORDS:
        topics.append("memory")
    if words & _DISK_WORDS:
        topics.append("disk")
    return topics or ["battery", "memory", "disk"]


def _format_bytes_gb(num_bytes: int) -> str:
    return f"{num_bytes / (1024 ** 3):.0f} GB"


def _battery_fact() -> "str | None":
    battery = psutil.sensors_battery()
    if battery is None:
        return None  # desktops/some VMs report no battery at all -- honest omission, not a guess
    percent = round(battery.percent)
    if battery.power_plugged:
        return f"battery at {percent} percent, plugged in"
    return f"battery at {percent} percent, unplugged"


def _memory_fact() -> str:
    vmem = psutil.virtual_memory()
    return f"memory at {round(vmem.percent)} percent used"


def _disk_fact(hint_text: str) -> str:
    # A named drive letter ("space on D") wins; else the system drive (SystemDrive), not assumed C.
    named = re.search(r"\b([a-z])\s*(?:drive|:)\b", hint_text.lower())
    drive = f"{named.group(1).upper()}:/" if named else os.environ.get("SystemDrive", "C:") + "/"
    try:
        usage = psutil.disk_usage(drive)
    except OSError:
        return f"couldn't read {drive}, sir -- that drive may not exist"
    return f"the {drive[:2]} drive at {round(usage.percent)} percent full, {_format_bytes_gb(usage.free)} free"


def system_status(hint_text: str = "") -> Outcome:
    """
    "How's my battery" / "how much memory am I using" / "is my disk full" via psutil, by topic word
    (_detect_status_topics). Always "ok": a true answer, even bad news, is a successful query; a
    missing battery still reports the other topics asked about.
    """
    topics = _detect_status_topics(hint_text)
    facts = []
    for topic in topics:
        if topic == "battery":
            fact = _battery_fact()
            if fact is not None:
                facts.append(fact)
            elif len(topics) == 1:
                return Outcome(phrases.pick("system_status_no_battery"), "ok")
        elif topic == "memory":
            facts.append(_memory_fact())
        elif topic == "disk":
            facts.append(_disk_fact(hint_text))
    if not facts:
        return Outcome(phrases.pick("system_status_no_battery"), "ok")
    return Outcome(phrases.pick("system_status", summary="; ".join(facts)), "ok")


# Windows' default screenshot folder, asked of the shell (known folder), not Path.home(): OneDrive
# folder backup relocates Pictures, so a hardcoded path saves where nobody looks.
# See docs/decisions/system-actions.md.
_FOLDERID_SCREENSHOTS = "{B7BEDE81-DF94-4682-A7D8-57A52620B86F}"


def _screenshots_dir() -> Path:
    try:
        return Path(shell.SHGetKnownFolderPath(pywintypes.IID(_FOLDERID_SCREENSHOTS)))
    except Exception:
        pass  # not created yet on this profile -- the Pictures folder still resolves
    try:
        return Path(shell.SHGetKnownFolderPath(shellcon.FOLDERID_Pictures)) / "Screenshots"
    except Exception:
        return Path.home() / "Pictures" / "Screenshots"


SCREENSHOTS_DIR = _screenshots_dir()


def open_snipping_tool() -> Outcome:
    """
    Win+Shift+S (the region-select overlay), not the Snipping Tool exe. Always "ok": synthetic keys
    give no OS feedback to verify.
    """
    win32api.keybd_event(win32con.VK_LWIN, 0, 0, 0)
    win32api.keybd_event(win32con.VK_SHIFT, 0, 0, 0)
    win32api.keybd_event(ord("S"), 0, 0, 0)
    time.sleep(0.05)
    win32api.keybd_event(ord("S"), 0, win32con.KEYEVENTF_KEYUP, 0)
    win32api.keybd_event(win32con.VK_SHIFT, 0, win32con.KEYEVENTF_KEYUP, 0)
    win32api.keybd_event(win32con.VK_LWIN, 0, win32con.KEYEVENTF_KEYUP, 0)
    return Outcome(phrases.pick("snip_tool_opened"), "ok")


def _save_screenshot(image, prefix: str) -> "Path | None":
    try:
        SCREENSHOTS_DIR.mkdir(parents=True, exist_ok=True)
        filename = sanitize_filename(f"{prefix}_{datetime.datetime.now():%Y-%m-%d_%H-%M-%S}.png")
        path = SCREENSHOTS_DIR / filename
        image.save(path)
        return path
    except Exception:
        return None


# "Screenshot both screens" / "all my screens": the one way to capture every monitor in one image.
_ALL_SCREENS_WORDS = {"both", "all", "every"}


def _screenshot_target(hint_text: str, monitors_list: "list") -> "tuple[str | None, str | None]":
    """
    (monitor_key, decline_phrase_key); key None with no decline = every screen. Precedence: named
    screen (monitors.resolve_monitor_mention), focused window's monitor, monitor under the mouse; if
    none can be told, every screen rather than a guess.
    """
    words = set(hint_text.lower().replace("'", "").split())
    if len(monitors_list) <= 1 or words & _ALL_SCREENS_WORDS:
        return None, None

    current_key = window_context.foreground_monitor_key()
    if current_key is None:
        try:
            current_key = monitors.monitor_key_for_point(*win32api.GetCursorPos())
        except Exception:
            current_key = None

    named_key, reason = monitors.resolve_monitor_mention(hint_text, monitors_list, current_key)
    if reason in ("numbered", "unnamed"):
        return None, "screen_unnamed"
    if reason == "ambiguous":
        return None, "screen_ambiguous"
    return (named_key if reason == "ok" else current_key), None


def screenshot_full(hint_text: str = "") -> Outcome:
    """
    Silent grab of one screen saved with no UI (unlike open_snipping_tool); which screen:
    _screenshot_target. hint_text is the raw utterance.
    """
    monitors_list = monitors.list_monitors()
    target_key, decline = _screenshot_target(hint_text, monitors_list)
    if decline is not None:
        return Outcome(phrases.pick(decline), "no_effect")

    target = next((m for m in monitors_list if m.key == target_key), None)
    try:
        if target is None:
            image = ImageGrab.grab(all_screens=True)
        else:
            bbox = monitors.physical_rect(target.device)
            if bbox is None:
                return Outcome(phrases.pick("screenshot_failed"), "failed")
            image = ImageGrab.grab(bbox=bbox, all_screens=True)
    except Exception:
        return Outcome(phrases.pick("screenshot_failed"), "failed")

    path = _save_screenshot(image, f"screenshot_{target.key}" if target else "screenshot")
    if path is None:
        return Outcome(phrases.pick("screenshot_failed"), "failed")
    if target is None:
        return Outcome(phrases.pick("screenshot_saved"), "ok")
    monitor_label = _MONITOR_SPOKEN_NAMES.get(target.key, "that screen")
    return Outcome(phrases.pick("screenshot_saved_screen", monitor=monitor_label), "ok")


def screenshot_window() -> Outcome:
    """
    Screenshot of the focused window's own bounds, named by app_titles.describe_title. The rect is read
    in physical pixels (monitors.physical_pixels) and grabbed from all screens: a DPI-virtualized rect
    with a primary-only grab saved solid black for windows on the laptop.
    """
    fg_hwnd = win32gui.GetForegroundWindow()
    if not fg_hwnd or not win32gui.IsWindow(fg_hwnd):
        return Outcome(phrases.pick("screenshot_no_window"), "failed")
    try:
        with monitors.physical_pixels():
            rect = win32gui.GetWindowRect(fg_hwnd)
        image = ImageGrab.grab(bbox=rect, all_screens=True)
    except Exception:
        return Outcome(phrases.pick("screenshot_failed"), "failed")

    title = win32gui.GetWindowText(fg_hwnd)
    app_key = next((key for key in APPS if _matches_app(fg_hwnd, key)), None)
    descriptor = app_titles.describe_title(app_key, title) or title or "window"
    path = _save_screenshot(image, descriptor)
    if path is None:
        return Outcome(phrases.pick("screenshot_failed"), "failed")
    return Outcome(phrases.pick("screenshot_saved"), "ok")


def count_app_windows(app_key: str) -> Outcome:
    """Counts across all desktops ("how many X are open" is system-wide)."""
    if app_key not in APPS:
        return Outcome(phrases.pick("app_not_registered", app=app_key), "failed")
    count = len(_find_app_windows(app_key, current_desktop_only=False))
    if count == 0:
        return Outcome(phrases.pick("count_none"), "ok")
    if count == 1:
        return Outcome(phrases.pick("count_one"), "ok")
    return Outcome(phrases.pick("count_many", count=count), "ok")


def now_playing() -> Outcome:
    """
    "What's playing": Spotify's title carries "Artist - Track" only while playing
    (app_titles.describe_spotify); paused vs nothing queued is indistinguishable, so both reply "can't
    tell". Checked on all desktops. Every branch is "ok" except unregistered: an honest answer is a
    successful query.
    """
    if "spotify" not in APPS:
        return Outcome(phrases.pick("now_playing_no_spotify"), "failed")
    windows = _find_app_windows("spotify", current_desktop_only=False)
    if not windows:
        return Outcome(phrases.pick("now_playing_not_open"), "ok")
    for hwnd in windows:
        track = app_titles.describe_spotify(win32gui.GetWindowText(hwnd))
        if track:
            return Outcome(phrases.pick("now_playing_track", track=track), "ok")
    return Outcome(phrases.pick("now_playing_unknown"), "ok")


_MONITOR_SPOKEN_NAMES = {
    "laptop": "your laptop screen",
    "monitor": "your monitor",
    "monitor_2": "your second monitor",
}

# Registry key -> spoken name; unlisted keys (discovered apps) get _spoken_app_name's title-casing.
_APP_SPOKEN_NAMES = {
    "chrome": "Chrome",
    "discord": "Discord",
    "vscode": "VS Code",
    "file_explorer": "File Explorer",
    "settings": "Settings",
    "local_disk_d": "the D drive",
    "local_disk_c": "the C drive",
    "desktop_folder": "the Desktop folder",
    "terminal": "the terminal",
    "spotify": "Spotify",
}


def _spoken_app_name(app_key: str) -> str:
    return _APP_SPOKEN_NAMES.get(app_key, app_key.replace("_", " ").title())


# Reverse of APPS (exe name -> app keys), built once: avoids an O(windows x apps) scan per call.
def _build_exe_to_app_keys() -> "dict[str, list[str]]":
    index: "dict[str, list[str]]" = {}
    for key, entry in APPS.items():
        for proc in entry.get("process_names", ()):
            index.setdefault(proc.lower(), []).append(key)
    return index


_EXE_TO_APP_KEYS = _build_exe_to_app_keys()


def _resolve_app_key_for_window(hwnd) -> "str | None":
    exe = _process_exe_name(hwnd)
    for key in _EXE_TO_APP_KEYS.get(exe, ()):
        if _matches_app(hwnd, key):
            return key
    return None


def _enumerate_all_windows() -> "list[int]":
    """Every visible, titled top-level window -- _matches_app's first gate, for any app."""
    found: "list[int]" = []
    win32gui.EnumWindows(
        lambda hwnd, _: found.append(hwnd) if win32gui.IsWindowVisible(hwnd) and win32gui.GetWindowText(hwnd) else None,
        None,
    )
    return found


# Visible+titled shell windows that aren't "apps": Program Manager (the desktop) is neither cloaked
# nor registered, so window_context's cloak filter misses it.
_SHELL_WINDOW_CLASSES = {"Progman", "WorkerW"}


def _describe_screen_entries(monitor_key: "str | None") -> "list[tuple[str | None, str]]":
    """(app_key_or_None, cleaned_descriptor) for every real window on `monitor_key` (every monitor if None), current desktop only."""
    infos = window_context.enrich_windows(_enumerate_all_windows())
    entries: "list[tuple[str | None, str]]" = []
    for info in infos:
        if info.is_cloaked or not info.on_current_desktop:
            continue
        if monitor_key is not None and info.monitor_key != monitor_key:
            continue
        try:
            if win32gui.GetClassName(info.hwnd) in _SHELL_WINDOW_CLASSES:
                continue
        except Exception:
            continue
        app_key = _resolve_app_key_for_window(info.hwnd)
        descriptor = app_titles.describe_title(app_key, info.title) or info.title
        entries.append((app_key, descriptor))
    return entries


def _count_by_app(entries: "list[tuple[str | None, str]]") -> "list[tuple[str, int]]":
    """
    [(label, count), ...] in first-seen order. Registered apps group by spoken name; unregistered
    windows count individually by descriptor.
    """
    counts: "dict[str, int]" = {}
    order: "list[str]" = []
    for app_key, descriptor in entries:
        label = _spoken_app_name(app_key) if app_key else descriptor
        if label not in counts:
            order.append(label)
        counts[label] = counts.get(label, 0) + 1
    return [(label, counts[label]) for label in order]


_SPOKEN_COUNTS = {1: "one", 2: "two", 3: "three", 4: "four", 5: "five"}


def _phrase_app_counts(counts: "list[tuple[str, int]]") -> str:
    """[("Chrome", 2), ("VS Code", 1)] -> 'two Chrome and VS Code' -- natural comma+and join."""
    parts = []
    for label, count in counts:
        parts.append(label if count <= 1 else f"{_SPOKEN_COUNTS.get(count, str(count))} {label}")
    if not parts:
        return ""
    if len(parts) == 1:
        return parts[0]
    if len(parts) == 2:
        return f"{parts[0]} and {parts[1]}"
    return ", ".join(parts[:-1]) + f", and {parts[-1]}"


def _summarize_other_monitor(current_monitor: "str | None", monitors_list: "list") -> str:
    """One short trailing clause about the other screen's contents, or '' when there isn't a single clear 'other' screen to mention."""
    others = [m for m in monitors_list if m.key != current_monitor]
    if len(others) != 1:
        return ""  # 0 (single-screen machine) or 2+ (which "other"?) -- keep the default reply simple either way
    other = others[0]
    entries = _describe_screen_entries(other.key)
    if not entries:
        return ""
    summary = _phrase_app_counts(_count_by_app(entries))
    label = _MONITOR_SPOKEN_NAMES.get(other.key, "your other screen")
    return phrases.pick("screen_other_summary", monitor=label, summary=summary)


def _describe_focused_window(fg_hwnd: int, current_monitor: "str | None", monitors_list: "list") -> Outcome:
    if not fg_hwnd or not win32gui.IsWindow(fg_hwnd):
        return Outcome(phrases.pick("screen_unknown"), "failed")
    title = win32gui.GetWindowText(fg_hwnd)
    if not title:
        return Outcome(phrases.pick("screen_unknown"), "failed")

    app_key = next((key for key in APPS if _matches_app(fg_hwnd, key)), None)
    descriptor = app_titles.describe_title(app_key, title) or title
    monitor_label = _MONITOR_SPOKEN_NAMES.get(current_monitor, "your screen")

    if app_key:
        base = phrases.pick("screen_summary_known", app=_spoken_app_name(app_key), title=descriptor, monitor=monitor_label)
    else:
        base = phrases.pick("screen_summary_unknown", title=descriptor, monitor=monitor_label)

    other_summary = _summarize_other_monitor(current_monitor, monitors_list)
    text = f"{base} {other_summary}" if other_summary else base
    return Outcome(text, "ok")


def _describe_named_screen(monitor_key: str) -> Outcome:
    entries = _describe_screen_entries(monitor_key)
    label = _MONITOR_SPOKEN_NAMES.get(monitor_key, "that screen")
    if not entries:
        return Outcome(phrases.pick("screen_empty", monitor=label), "ok")
    summary = _phrase_app_counts(_count_by_app(entries))
    return Outcome(phrases.pick("screen_named_summary", monitor=label, summary=summary), "ok")


def describe_screen(hint_text: str = "") -> Outcome:
    """
    "What's on my screen" -- read-only. No screen named: the focused window plus a one-line summary of
    the other screen (_describe_focused_window). A screen named (including the focused window's own):
    that screen's windows grouped by app (_describe_named_screen). hint_text only detects the name.
    """
    monitors_list = monitors.list_monitors()
    current_monitor = window_context.foreground_monitor_key()

    named_key, reason = monitors.resolve_monitor_mention(hint_text, monitors_list, current_monitor)
    if reason == "numbered":
        return Outcome(phrases.pick("screen_unnamed"), "no_effect")
    if reason == "unnamed":
        return Outcome(phrases.pick("screen_unnamed"), "no_effect")
    if reason == "ambiguous":
        return Outcome(phrases.pick("screen_ambiguous"), "no_effect")
    if reason == "single":
        return Outcome(phrases.pick("screen_single"), "ok")

    if named_key is not None:
        return _describe_named_screen(named_key)

    fg_hwnd = win32gui.GetForegroundWindow()
    return _describe_focused_window(fg_hwnd, current_monitor, monitors_list)


def save_current_layout() -> None:
    """
    One-line snapshot of what's open, stored as memory "last_layout" at shutdown (main._shutdown) so
    the next boot's morning_briefing can say whether anything changed. An unclean exit just leaves a
    stale snapshot.
    """
    entries = _describe_screen_entries(None)
    summary = _phrase_app_counts(_count_by_app(entries))
    memory.update("last_layout", lambda _current: summary)


def _time_of_day_bucket(hour: int) -> str:
    """
    Pure (takes the hour, no clock mock needed); boundaries follow common usage, not sunrise. Returns
    a bucket name: morning_briefing picks phrases with literal keys so test_phrases.py's source scan
    (which matches only a quoted string inside the call) can see them.
    """
    if 5 <= hour < 12:
        return "morning"
    if 12 <= hour < 17:
        return "afternoon"
    if 17 <= hour < 22:
        return "evening"
    return "night"


def morning_briefing() -> str:
    """
    Boot greeting composed from real state; not an ACTIONS entry. "Still where you left them" is said
    only when the layout matches save_current_layout's snapshot from the previous shutdown. memory
    "notes"/"preferences" are never mentioned: nothing writes them, and inventing facts is a guess.
    See docs/decisions/control-lifecycle.md.
    """
    bucket = _time_of_day_bucket(datetime.datetime.now().hour)
    if bucket == "morning":
        sentences = [phrases.pick("briefing_greeting_morning")]
    elif bucket == "afternoon":
        sentences = [phrases.pick("briefing_greeting_afternoon")]
    elif bucket == "evening":
        sentences = [phrases.pick("briefing_greeting_evening")]
    else:
        sentences = [phrases.pick("briefing_greeting_night")]

    battery = _battery_fact()
    if battery is not None:
        sentences.append(f"{battery[0].upper()}{battery[1:]}.")

    entries = _describe_screen_entries(None)
    summary = _phrase_app_counts(_count_by_app(entries))
    if summary:
        previous_layout = memory.get("last_layout")
        if summary == previous_layout:
            sentences.append(phrases.pick("briefing_layout_unchanged", summary=summary))
        else:
            sentences.append(phrases.pick("briefing_layout_current", summary=summary))

    return " ".join(sentences)


def llm_screen_context() -> "str | None":
    """
    Terse one-line description of the focused window for the LLM fallback's Context message
    (llm_intent._build_messages); never spoken. None when there's no usable foreground window. Kept
    minimal: it costs prefill tokens (main.py's deictic gate decides whether to call it).
    """
    fg_hwnd = win32gui.GetForegroundWindow()
    if not fg_hwnd or not win32gui.IsWindow(fg_hwnd):
        return None
    title = win32gui.GetWindowText(fg_hwnd)
    if not title:
        return None
    app_key = next((key for key in APPS if _matches_app(fg_hwnd, key)), None)
    descriptor = app_titles.describe_title(app_key, title) or title
    monitor_key = window_context.foreground_monitor_key()
    monitor_label = _MONITOR_SPOKEN_NAMES.get(monitor_key, "the current screen")
    app_label = _spoken_app_name(app_key) if app_key else "an unregistered app"
    return f'{app_label} -- "{descriptor}" on {monitor_label}'


def _place_on_monitor(hwnd: int, target_key: str, by_key: dict) -> bool:
    """SetWindowPos into the target's work_rect; True only once it has landed there (else restored)."""
    original_placement = win32gui.GetWindowPlacement(hwnd)
    is_maximized = original_placement[1] == win32con.SW_SHOWMAXIMIZED

    # ShowWindow/SetWindowPos only POST to the target's queue: poll for each step's effect before the
    # next, or re-maximizing picks the monitor the window is still on.
    try:
        source_rect = original_placement[4]  # rcNormalPosition -- correct even while maximized/minimized
        source_monitor = by_key.get(monitors.monitor_key_for_rect(source_rect))
        source_work = source_monitor.work_rect if source_monitor else source_rect
        new_rect = monitors.plan_move_rect(source_rect, source_work, by_key[target_key].work_rect)

        if is_maximized:
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
            _poll_until(lambda: win32gui.GetWindowPlacement(hwnd)[1] != win32con.SW_SHOWMAXIMIZED)

        win32gui.SetWindowPos(
            hwnd,
            0,
            new_rect[0],
            new_rect[1],
            new_rect[2] - new_rect[0],
            new_rect[3] - new_rect[1],
            win32con.SWP_NOZORDER | win32con.SWP_NOACTIVATE,
        )
        _poll_until(lambda: monitors.monitor_key_for_rect(win32gui.GetWindowRect(hwnd)) == target_key)

        if is_maximized:
            win32gui.ShowWindow(hwnd, win32con.SW_MAXIMIZE)
            _poll_until(lambda: win32gui.GetWindowPlacement(hwnd)[1] == win32con.SW_SHOWMAXIMIZED)
    except Exception:
        try:
            win32gui.SetWindowPlacement(hwnd, original_placement)
        except Exception:
            pass
        return False

    # GetWindowRect (current bounds), not rcNormalPosition, which is meaningless while maximized.
    return _poll_until(lambda: monitors.monitor_key_for_rect(win32gui.GetWindowRect(hwnd)) == target_key)


_DEICTIC_SUBJECT_WORDS = {"this", "here", "current", "focused"}


def _app_named_in(words: "list[str]") -> "str | None":
    """Registered app named in words (key or spoken name); longest wins."""
    padded = f" {' '.join(words)} "
    best: "tuple[int, str] | None" = None
    for key in APPS:
        for name in (key.replace("_", " "), _spoken_app_name(key).lower().removeprefix("the ")):
            if f" {name} " in padded and (best is None or len(name) > best[0]):
                best = (len(name), key)
    return best[1] if best else None


def _move_subject_words(text: str) -> "list[str]":
    """Words before the destination or source: what is being moved."""
    words = monitors.spoken_words(text)
    for i, word in enumerate(words):
        if word in ("to", "onto", "into", "from"):
            return words[:i]
    return words


def move_window_to_monitor(hint_text: str = "", app_key: str = "none") -> Outcome:
    """
    Moves a named app's best window, or for "this"/no app the foreground one (never Jarvis's own), to
    the screen in monitors.destination_clause. See docs/decisions/screens-windows.md.
    """
    monitors_list = monitors.list_monitors(force_refresh=True)
    by_key = {m.key: m for m in monitors_list}
    subject = _move_subject_words(hint_text)
    deictic = bool(set(subject) & _DEICTIC_SUBJECT_WORDS)
    if app_key not in APPS and not deictic:
        app_key = _app_named_in(subject) or app_key
    named_app = app_key in APPS and not deictic

    if named_app:
        app_name = _spoken_app_name(app_key)
        infos = window_context.enrich_windows(_find_app_windows(app_key, current_desktop_only=True))
        if not infos:
            return Outcome(phrases.pick("move_monitor_app_missing", app=app_name), "no_effect")
        hints = window_context.extract_hints(" ".join(subject), _app_hint_stopwords(app_key))
        ranked = window_context.rank_windows(
            infos, hint_tokens=hints, preferred_monitor=window_context.foreground_monitor_key()
        )
        current_key = ranked[0].monitor_key
    else:
        fg_hwnd = win32gui.GetForegroundWindow()
        if not fg_hwnd or not win32gui.IsWindow(fg_hwnd):
            return Outcome(phrases.pick("move_monitor_no_window"), "failed")
        if fg_hwnd == _own_terminal_window():
            return Outcome(phrases.pick("own_window_focused"), "no_effect")
        fg_app = _resolve_app_key_for_window(fg_hwnd)
        app_name = _spoken_app_name(fg_app) if fg_app else None
        current_key = window_context.foreground_monitor_key()

    destination = monitors.destination_clause(hint_text)
    target_key, reason = monitors.resolve_monitor_mention(destination, monitors_list, current_key)
    if reason in ("numbered", "unnamed") or (target_key is not None and target_key not in by_key):
        return Outcome(phrases.pick("move_monitor_unnamed"), "no_effect")
    if reason == "single":
        return Outcome(phrases.pick("move_monitor_single"), "no_effect")
    if target_key is None:
        return Outcome(phrases.pick("move_monitor_unclear"), "no_effect")
    monitor_name = _MONITOR_SPOKEN_NAMES.get(target_key, "that screen")

    if named_app:
        movable = [info for info in ranked if info.monitor_key != target_key]
        if not movable:
            return Outcome(phrases.pick("move_monitor_already_there", monitor=monitor_name), "no_effect")
        if movable[0].is_minimized:
            return Outcome(phrases.pick("move_monitor_minimized"), "no_effect")
        hwnd = movable[0].hwnd
    else:
        if target_key == current_key:
            return Outcome(phrases.pick("move_monitor_already_there", monitor=monitor_name), "no_effect")
        if win32gui.IsIconic(fg_hwnd):
            return Outcome(phrases.pick("move_monitor_minimized"), "no_effect")
        hwnd = fg_hwnd

    if not _place_on_monitor(hwnd, target_key, by_key):
        return Outcome(phrases.pick("move_monitor_failed"), "failed")
    if named_app:
        _force_foreground(hwnd)
    if app_name:
        return Outcome(phrases.pick("move_monitor_app_ok", app=app_name, monitor=monitor_name), "ok")
    return Outcome(phrases.pick("move_monitor_ok", monitor=monitor_name), "ok")


ACTIONS = {
    "focus_or_launch_app": focus_or_launch_app,
    "minimize_app": minimize_app,
    "maximize_app": maximize_app,
    "focus_vscode_repo": focus_vscode_repo,
    "switch_desktop": switch_desktop,
    "snap_window": snap_window,
    "count_app_windows": count_app_windows,
    "describe_screen": describe_screen,
    "now_playing": now_playing,
    "move_to_monitor": move_window_to_monitor,
    "volume_up": volume_up,
    "volume_down": volume_down,
    "toggle_mute": toggle_mute,
    "media_play_pause": media_play_pause,
    "play_music": play_music,
    "media_next_track": media_next_track,
    "media_previous_track": media_previous_track,
    "lock_workstation": lock_workstation,
    "restart_explorer": restart_explorer,
    "set_timer": set_timer,
    "cancel_timer": cancel_timer,
    "list_timers": list_timers,
    "system_status": system_status,
    "open_snipping_tool": open_snipping_tool,
    "screenshot_full": screenshot_full,
    "screenshot_window": screenshot_window,
}

# Actions with no schema parameter; shared by dispatch_llm_action and parse_fast_path_intent so they
# stay in sync.
_NO_PARAM_ACTIONS = (
    "volume_up",
    "volume_down",
    "toggle_mute",
    "media_play_pause",
    "play_music",
    "media_next_track",
    "media_previous_track",
    "lock_workstation",
    "restart_explorer",
    "describe_screen",
    "now_playing",
    "move_to_monitor",
    "set_timer",
    "cancel_timer",
    "list_timers",
    "system_status",
    "open_snipping_tool",
    "screenshot_full",
    "screenshot_window",
)

_MOVE_VERBS = {"move", "send", "shift", "put"}
_APP_CARRYING_ACTIONS = ("focus_or_launch_app", "minimize_app", "maximize_app", "move_to_monitor")


def reroute_screen_move(parsed: dict, text: str) -> dict:
    """Pure. Move verb + screen destination -> move_to_monitor, keeping the app. See screens-windows.md."""
    if parsed["action"] not in (*_APP_CARRYING_ACTIONS, "switch_desktop", "snap_window"):
        return parsed
    if not set(monitors.spoken_words(text)) & _MOVE_VERBS:
        return parsed
    if not monitors.mentions_screen(monitors.destination_clause(text)):
        return parsed
    app = parsed["app"] if parsed["action"] in _APP_CARRYING_ACTIONS else "none"
    return {"action": "move_to_monitor", "app": app, "direction": "none", "repo": ""}


def dispatch_llm_action(parsed: dict, text: str = "") -> Outcome:
    """
    Dispatch an llm_intent.infer()-validated dict (action/app/direction/repo) to its ACTIONS entry;
    the one place that knows each calling convention. text is the raw utterance, passed as a free-text
    hint (never schema-carried) to actions taking hint_text (see the elif list); some _NO_PARAM_ACTIONS
    take it in Python though not in the schema. Always returns an Outcome (a bare str -> "ok").
    """
    action = parsed["action"]
    if action == "focus_or_launch_app":
        result = ACTIONS[action](parsed["app"], text)
    elif action == "move_to_monitor":
        result = ACTIONS[action](text, parsed["app"])
    elif action in (
        "describe_screen",
        "volume_up",
        "volume_down",
        "set_timer",
        "cancel_timer",
        "system_status",
        "restart_explorer",
        "screenshot_full",
    ):
        result = ACTIONS[action](text)
    elif action in ("minimize_app", "maximize_app", "count_app_windows"):
        result = ACTIONS[action](parsed["app"])
    elif action in ("switch_desktop", "snap_window"):
        result = ACTIONS[action](parsed["direction"])
    elif action == "focus_vscode_repo":
        result = ACTIONS[action](parsed["repo"])
    elif action in _NO_PARAM_ACTIONS:
        result = ACTIONS[action]()
    else:
        return Outcome(phrases.pick("unknown_action"), "failed")
    return result if isinstance(result, Outcome) else Outcome(result, "ok")


def parse_fast_path_intent(label: str) -> dict | None:
    """
    Converts a compound embedding-matcher label ("focus_or_launch_app:chrome",
    "switch_desktop:next") -- or, for a no-parameter action, a bare
    label ("volume_up") -- into the same dict shape llm_intent.infer()
    produces, so both paths dispatch through dispatch_llm_action()
    uniformly. Returns None for labels that aren't one of these shapes
    (meta intents like disable_listening, handled separately in main.py).
    """
    if label in _NO_PARAM_ACTIONS:
        return {"action": label, "app": "none", "direction": "none", "repo": ""}
    if ":" not in label:
        return None
    action, param = label.split(":", 1)
    if action in ("focus_or_launch_app", "minimize_app", "maximize_app"):
        return {"action": action, "app": param, "direction": "none", "repo": ""}
    if action in ("switch_desktop", "snap_window"):
        return {"action": action, "app": "none", "direction": param, "repo": ""}
    if action == "focus_vscode_repo":
        return {"action": action, "app": "vscode", "direction": "none", "repo": param}
    return None
