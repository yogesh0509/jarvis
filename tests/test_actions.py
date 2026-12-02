"""actions.py's pure parsing and dispatch_llm_action routing, against a patched ACTIONS table.

The real ACTIONS functions do OS work and are not covered here.
"""

import pytest

import actions
import phrases


def test_parse_fast_path_intent_app_action():
    assert actions.parse_fast_path_intent("focus_or_launch_app:chrome") == {
        "action": "focus_or_launch_app",
        "app": "chrome",
        "direction": "none",
        "repo": "",
    }


def test_parse_fast_path_intent_minimize():
    assert actions.parse_fast_path_intent("minimize_app:discord") == {
        "action": "minimize_app",
        "app": "discord",
        "direction": "none",
        "repo": "",
    }


def test_parse_fast_path_intent_switch_desktop():
    assert actions.parse_fast_path_intent("switch_desktop:next") == {
        "action": "switch_desktop",
        "app": "none",
        "direction": "next",
        "repo": "",
    }


def test_parse_fast_path_intent_maximize():
    assert actions.parse_fast_path_intent("maximize_app:vscode") == {
        "action": "maximize_app",
        "app": "vscode",
        "direction": "none",
        "repo": "",
    }


def test_parse_fast_path_intent_snap_window():
    assert actions.parse_fast_path_intent("snap_window:left") == {
        "action": "snap_window",
        "app": "none",
        "direction": "left",
        "repo": "",
    }


def test_parse_fast_path_intent_no_param_actions():
    for label in actions._NO_PARAM_ACTIONS:
        assert actions.parse_fast_path_intent(label) == {
            "action": label,
            "app": "none",
            "direction": "none",
            "repo": "",
        }


def test_parse_fast_path_intent_non_compound_label_returns_none():
    # Meta intents have no ":" and are handled in main.py, never routed here.
    assert actions.parse_fast_path_intent("disable_listening") is None


def test_parse_fast_path_intent_unknown_compound_action_returns_none():
    # Unrecognized compound prefix (count_app_windows is not a compound fast-path label).
    assert actions.parse_fast_path_intent("count_app_windows:chrome") is None


def test_dispatch_llm_action_routes_app_actions(monkeypatch):
    calls = []
    monkeypatch.setitem(actions.ACTIONS, "minimize_app", lambda app: calls.append(("minimize", app)) or "ok")
    result = actions.dispatch_llm_action({"action": "minimize_app", "app": "chrome", "direction": "none", "repo": ""})
    assert result == actions.Outcome("ok", "ok")
    assert calls == [("minimize", "chrome")]


def test_dispatch_llm_action_routes_focus_or_launch_app_with_hint_text(monkeypatch):
    # The one action called with two args: the app key and the utterance as a window hint.
    calls = []
    monkeypatch.setitem(
        actions.ACTIONS, "focus_or_launch_app", lambda app, hint_text: calls.append((app, hint_text)) or "ok"
    )
    result = actions.dispatch_llm_action(
        {"action": "focus_or_launch_app", "app": "chrome", "direction": "none", "repo": ""},
        "bring up the chrome with the football stream",
    )
    assert result == actions.Outcome("ok", "ok")
    assert calls == [("chrome", "bring up the chrome with the football stream")]


def test_dispatch_llm_action_defaults_hint_text_to_empty_string(monkeypatch):
    calls = []
    monkeypatch.setitem(actions.ACTIONS, "focus_or_launch_app", lambda app, hint_text: calls.append(hint_text) or "ok")
    actions.dispatch_llm_action({"action": "focus_or_launch_app", "app": "chrome", "direction": "none", "repo": ""})
    assert calls == [""]


def test_dispatch_llm_action_routes_switch_desktop(monkeypatch):
    calls = []
    monkeypatch.setitem(actions.ACTIONS, "switch_desktop", lambda direction: calls.append(direction) or "ok")
    result = actions.dispatch_llm_action({"action": "switch_desktop", "app": "none", "direction": "next", "repo": ""})
    assert result == actions.Outcome("ok", "ok")
    assert calls == ["next"]


def test_dispatch_llm_action_routes_focus_vscode_repo(monkeypatch):
    calls = []
    monkeypatch.setitem(actions.ACTIONS, "focus_vscode_repo", lambda repo: calls.append(repo) or "ok")
    result = actions.dispatch_llm_action({"action": "focus_vscode_repo", "app": "vscode", "direction": "none", "repo": "bdk_wallet"})
    assert result == actions.Outcome("ok", "ok")
    assert calls == ["bdk_wallet"]


def test_count_files_in_folder_is_no_longer_an_action():
    assert "count_files_in_folder" not in actions.ACTIONS
    result = actions.dispatch_llm_action({"action": "count_files_in_folder", "app": "none", "direction": "none", "repo": ""})
    assert result.status == "failed"


def test_dispatch_llm_action_routes_maximize_app(monkeypatch):
    calls = []
    monkeypatch.setitem(actions.ACTIONS, "maximize_app", lambda app: calls.append(app) or "ok")
    result = actions.dispatch_llm_action({"action": "maximize_app", "app": "vscode", "direction": "none", "repo": ""})
    assert result == actions.Outcome("ok", "ok")
    assert calls == ["vscode"]


def test_dispatch_llm_action_routes_snap_window(monkeypatch):
    calls = []
    monkeypatch.setitem(actions.ACTIONS, "snap_window", lambda direction: calls.append(direction) or "ok")
    result = actions.dispatch_llm_action({"action": "snap_window", "app": "none", "direction": "right", "repo": ""})
    assert result == actions.Outcome("ok", "ok")
    assert calls == ["right"]


# Special-cased in dispatch_llm_action to receive `text` as a hint, though they stay in
# _NO_PARAM_ACTIONS.
_TEXT_HINT_ACTIONS = (
    "describe_screen",
    "volume_up",
    "volume_down",
    "set_timer",
    "cancel_timer",
    "system_status",
    "restart_explorer",
    "screenshot_full",
)


def test_dispatch_llm_action_routes_no_param_actions_with_no_args(monkeypatch):
    for label in actions._NO_PARAM_ACTIONS:
        if label in _TEXT_HINT_ACTIONS or label == "move_to_monitor":
            continue
        calls = []
        monkeypatch.setitem(actions.ACTIONS, label, lambda calls=calls: calls.append(True) or "ok")
        result = actions.dispatch_llm_action({"action": label, "app": "none", "direction": "none", "repo": ""})
        assert result == actions.Outcome("ok", "ok")
        assert calls == [True]


@pytest.mark.parametrize("label", _TEXT_HINT_ACTIONS)
def test_dispatch_llm_action_routes_text_hint_actions_with_hint_text(monkeypatch, label):
    calls = []
    monkeypatch.setitem(actions.ACTIONS, label, lambda hint_text: calls.append(hint_text) or "ok")
    result = actions.dispatch_llm_action(
        {"action": label, "app": "none", "direction": "none", "repo": ""},
        "what's on my laptop screen",
    )
    assert result == actions.Outcome("ok", "ok")
    assert calls == ["what's on my laptop screen"]


@pytest.mark.parametrize("label", _TEXT_HINT_ACTIONS)
def test_dispatch_llm_action_defaults_text_hint_actions_to_empty_string(monkeypatch, label):
    calls = []
    monkeypatch.setitem(actions.ACTIONS, label, lambda hint_text: calls.append(hint_text) or "ok")
    actions.dispatch_llm_action({"action": label, "app": "none", "direction": "none", "repo": ""})
    assert calls == [""]


def test_dispatch_llm_action_unknown_action_declines_gracefully():
    # Assert against the phrase pool, not one wording, so phrasing tweaks do not break it.
    result = actions.dispatch_llm_action({"action": "delete_everything", "app": "none", "direction": "none", "repo": ""})
    assert result.text in phrases.PHRASES["unknown_action"]
    # An unrecognized action key is a real failure, not a soft "nothing to do".
    assert result.status == "failed"


def test_dispatch_llm_action_normalizes_a_bare_outcome_return_unchanged(monkeypatch):
    # An already-converted action returns Outcome; dispatch must not re-wrap it.
    monkeypatch.setitem(
        actions.ACTIONS, "maximize_app", lambda app: actions.Outcome("already maximised", "no_effect")
    )
    result = actions.dispatch_llm_action({"action": "maximize_app", "app": "vscode", "direction": "none", "repo": ""})
    assert result == actions.Outcome("already maximised", "no_effect")


# --- _best_fuzzy_repo_match (focus_vscode_repo's fallback) ---------------


def test_fuzzy_repo_match_finds_a_misheard_repo_name():
    candidates = [(111, "main.py - bitcoin wallet - visual studio code")]
    assert actions._best_fuzzy_repo_match("bit coin wallet", candidates) == 111


def test_fuzzy_repo_match_prefers_the_closer_of_two_open_repos():
    candidates = [
        (111, "readme.md - payments api - visual studio code"),
        (222, "main.py - bitcoin wallet - visual studio code"),
    ]
    assert actions._best_fuzzy_repo_match("bit coin wallet", candidates) == 222


def test_fuzzy_repo_match_returns_none_when_nothing_is_close():
    candidates = [(111, "main.py - jarvis - visual studio code")]
    assert actions._best_fuzzy_repo_match("completely unrelated phrase", candidates) is None


def test_fuzzy_repo_match_returns_none_with_no_open_windows():
    assert actions._best_fuzzy_repo_match("bitcoin wallet", []) is None


def test_fuzzy_repo_match_handles_single_word_repo_names():
    candidates = [(111, "main.py - jarvis - visual studio code")]
    assert actions._best_fuzzy_repo_match("jarviss", candidates) == 111


# --- system_status: topic detection and drive parsing -------------------


def test_detect_status_topics_battery_only():
    assert actions._detect_status_topics("how's my battery") == ["battery"]


def test_detect_status_topics_memory_only():
    assert actions._detect_status_topics("how much ram am i using") == ["memory"]


def test_detect_status_topics_disk_only():
    assert actions._detect_status_topics("is my disk full") == ["disk"]


def test_detect_status_topics_multiple_at_once():
    result = actions._detect_status_topics("battery and memory please")
    assert result == ["battery", "memory"]


def test_detect_status_topics_no_recognized_word_reports_all_three():
    # Err toward saying more rather than guessing or declining.
    assert actions._detect_status_topics("how am I doing") == ["battery", "memory", "disk"]


def test_disk_fact_uses_the_system_drive_by_default(monkeypatch):
    monkeypatch.setattr(actions.os, "environ", {"SystemDrive": "C:"})
    seen = []
    monkeypatch.setattr(
        actions.psutil,
        "disk_usage",
        lambda drive: seen.append(drive) or actions.psutil._ntuples.sdiskusage(100, 50, 50, 50.0),
    )
    actions._disk_fact("is my disk full")
    assert seen == ["C:/"]


def test_disk_fact_uses_a_named_drive_letter(monkeypatch):
    seen = []
    monkeypatch.setattr(
        actions.psutil,
        "disk_usage",
        lambda drive: seen.append(drive) or actions.psutil._ntuples.sdiskusage(100, 20, 80, 20.0),
    )
    actions._disk_fact("how much space is on the d drive")
    assert seen == ["D:/"]


def test_disk_fact_on_a_nonexistent_drive_degrades_honestly(monkeypatch):
    def _raise(drive):
        raise OSError("no such drive")

    monkeypatch.setattr(actions.psutil, "disk_usage", _raise)
    result = actions._disk_fact("how much space is on the z drive")
    assert "z" in result.lower() or "Z" in result


def test_battery_fact_reports_plugged_in(monkeypatch):
    monkeypatch.setattr(
        actions.psutil,
        "sensors_battery",
        lambda: actions.psutil._ntuples.sbattery(87, 0, True),
    )
    assert "87" in actions._battery_fact()
    assert "plugged in" in actions._battery_fact()


def test_battery_fact_reports_unplugged(monkeypatch):
    monkeypatch.setattr(
        actions.psutil,
        "sensors_battery",
        lambda: actions.psutil._ntuples.sbattery(42, 1000, False),
    )
    assert "unplugged" in actions._battery_fact()


def test_battery_fact_returns_none_when_no_battery_present(monkeypatch):
    monkeypatch.setattr(actions.psutil, "sensors_battery", lambda: None)
    assert actions._battery_fact() is None


def test_system_status_falls_back_honestly_with_no_battery_and_only_battery_asked(monkeypatch):
    monkeypatch.setattr(actions.psutil, "sensors_battery", lambda: None)
    result = actions.system_status("how's my battery")
    assert result.status == "ok"
    assert result.text in phrases.PHRASES["system_status_no_battery"]


def test_system_status_reports_other_topics_even_if_battery_is_missing(monkeypatch):
    monkeypatch.setattr(actions.psutil, "sensors_battery", lambda: None)
    monkeypatch.setattr(
        actions.psutil,
        "virtual_memory",
        lambda: actions.psutil._ntuples.svmem(100, 20, 50.0, 80, 20),
    )
    result = actions.system_status("battery and memory")
    assert "memory" in result.text.lower()


# --- proactive briefing: morning_briefing / save_current_layout ---------


def test_time_of_day_bucket_boundaries():
    assert actions._time_of_day_bucket(5) == "morning"
    assert actions._time_of_day_bucket(11) == "morning"
    assert actions._time_of_day_bucket(12) == "afternoon"
    assert actions._time_of_day_bucket(16) == "afternoon"
    assert actions._time_of_day_bucket(17) == "evening"
    assert actions._time_of_day_bucket(21) == "evening"
    assert actions._time_of_day_bucket(22) == "night"
    assert actions._time_of_day_bucket(4) == "night"
    assert actions._time_of_day_bucket(0) == "night"


_ALL_BRIEFING_GREETINGS = (
    phrases.PHRASES["briefing_greeting_morning"]
    + phrases.PHRASES["briefing_greeting_afternoon"]
    + phrases.PHRASES["briefing_greeting_evening"]
    + phrases.PHRASES["briefing_greeting_night"]
)


@pytest.fixture
def _isolated_memory(tmp_path, monkeypatch):
    """Keep memory.json out of the real store; only briefing/layout tests touch memory."""
    monkeypatch.setattr(actions.memory, "MEMORY_PATH", tmp_path / "memory.json")
    monkeypatch.setattr(actions.memory, "_cache", None)


def test_morning_briefing_is_just_a_greeting_with_no_battery_and_no_windows(monkeypatch, _isolated_memory):
    monkeypatch.setattr(actions.psutil, "sensors_battery", lambda: None)
    monkeypatch.setattr(actions, "_describe_screen_entries", lambda monitor_key: [])

    result = actions.morning_briefing()

    # The real wall-clock hour picks the bucket, so only assert some greeting came back.
    assert result in _ALL_BRIEFING_GREETINGS


def test_morning_briefing_includes_the_battery_fact(monkeypatch, _isolated_memory):
    monkeypatch.setattr(
        actions.psutil,
        "sensors_battery",
        lambda: actions.psutil._ntuples.sbattery(82, 0, True),
    )
    monkeypatch.setattr(actions, "_describe_screen_entries", lambda monitor_key: [])

    result = actions.morning_briefing()

    assert "82" in result
    assert "plugged in" in result


def test_morning_briefing_reports_current_layout_with_no_prior_snapshot(monkeypatch, _isolated_memory):
    monkeypatch.setattr(actions.psutil, "sensors_battery", lambda: None)
    monkeypatch.setattr(
        actions,
        "_describe_screen_entries",
        lambda monitor_key: [(None, "Widget"), (None, "Widget"), (None, "Gadget")],
    )

    result = actions.morning_briefing()

    expected = {t.format(summary="two Widget and Gadget") for t in phrases.PHRASES["briefing_layout_current"]}
    assert any(result.endswith(text) for text in expected)


def test_morning_briefing_reports_unchanged_when_the_layout_matches_the_last_snapshot(monkeypatch, _isolated_memory):
    monkeypatch.setattr(actions.psutil, "sensors_battery", lambda: None)
    monkeypatch.setattr(
        actions,
        "_describe_screen_entries",
        lambda monitor_key: [(None, "Widget"), (None, "Gadget")],
    )
    actions.memory.update("last_layout", lambda _current: "Widget and Gadget")

    result = actions.morning_briefing()

    expected = {t.format(summary="Widget and Gadget") for t in phrases.PHRASES["briefing_layout_unchanged"]}
    assert any(result.endswith(text) for text in expected)


def test_morning_briefing_never_invents_notes_or_preferences(monkeypatch, _isolated_memory):
    """memory.json "notes"/"preferences" must not leak into the briefing just by being non-empty."""
    monkeypatch.setattr(actions.psutil, "sensors_battery", lambda: None)
    monkeypatch.setattr(actions, "_describe_screen_entries", lambda monitor_key: [])
    actions.memory.update("notes", lambda _current: ["something"])
    actions.memory.update("preferences", lambda _current: {"honorific": "sir"})

    result = actions.morning_briefing()

    assert result in _ALL_BRIEFING_GREETINGS


def test_save_current_layout_writes_the_current_summary(monkeypatch, _isolated_memory):
    monkeypatch.setattr(
        actions,
        "_describe_screen_entries",
        lambda monitor_key: [(None, "Widget"), (None, "Widget")],
    )

    actions.save_current_layout()

    assert actions.memory.get("last_layout") == "two Widget"


# --- screenshots ----------------------------------------------------------


class _FakeImage:
    def __init__(self):
        self.saved_to = None

    def save(self, path):
        self.saved_to = path
        # A real Image.save() fails on a missing directory; proves mkdir ran first.
        with open(path, "wb") as fh:
            fh.write(b"fake-png-bytes")


def test_save_screenshot_creates_the_directory_and_a_timestamped_file(tmp_path, monkeypatch):
    monkeypatch.setattr(actions, "SCREENSHOTS_DIR", tmp_path / "Screenshots")
    image = _FakeImage()

    path = actions._save_screenshot(image, "test")

    assert path is not None
    assert path.exists()
    assert path.parent == tmp_path / "Screenshots"
    assert path.name.startswith("test_")
    assert path.suffix == ".png"


def test_save_screenshot_sanitizes_an_unsafe_prefix(tmp_path, monkeypatch):
    monkeypatch.setattr(actions, "SCREENSHOTS_DIR", tmp_path / "Screenshots")
    path = actions._save_screenshot(_FakeImage(), 'weird:/title"<>?')
    assert path is not None
    for bad_char in ':/"<>?':
        assert bad_char not in path.name


def test_save_screenshot_returns_none_on_failure(tmp_path, monkeypatch):
    monkeypatch.setattr(actions, "SCREENSHOTS_DIR", tmp_path / "Screenshots")

    class _ExplodingImage:
        def save(self, path):
            raise OSError("disk full")

    assert actions._save_screenshot(_ExplodingImage(), "test") is None


_LAPTOP = actions.monitors.MonitorInfo(
    device=r"\.\DISPLAY2", key="laptop", is_internal=True, is_primary=False, friendly_name="",
    rect=(697, 1080, 2233, 1944), work_rect=(697, 1080, 2233, 1896),
)
_MONITOR = actions.monitors.MonitorInfo(
    device=r"\.\DISPLAY1", key="monitor", is_internal=False, is_primary=True, friendly_name="DELL",
    rect=(0, 0, 1920, 1080), work_rect=(0, 0, 1920, 1032),
)
# Physical pixels, deliberately unlike the virtualized rects above (laptop at 125%).
_PHYSICAL = {r"\.\DISPLAY1": (0, 0, 1920, 1080), r"\.\DISPLAY2": (697, 1080, 2617, 2160)}


def _fake_screens(monkeypatch, tmp_path, monitors_list=(_MONITOR, _LAPTOP), focused="monitor"):
    """Returns the list every ImageGrab.grab call's kwargs land in."""
    monkeypatch.setattr(actions, "SCREENSHOTS_DIR", tmp_path / "Screenshots")
    monkeypatch.setattr(actions.monitors, "list_monitors", lambda **kw: list(monitors_list))
    monkeypatch.setattr(actions.monitors, "physical_rect", lambda device: _PHYSICAL.get(device))
    monkeypatch.setattr(actions.window_context, "foreground_monitor_key", lambda: focused)
    calls = []
    monkeypatch.setattr(actions.ImageGrab, "grab", lambda **kw: calls.append(kw) or _FakeImage())
    return calls


def test_screenshot_full_captures_only_the_focused_screen(tmp_path, monkeypatch):
    calls = _fake_screens(monkeypatch, tmp_path, focused="laptop")

    result = actions.screenshot_full("take a screenshot")

    assert result.status == "ok"
    assert calls == [{"bbox": _PHYSICAL[r"\.\DISPLAY2"], "all_screens": True}]
    assert "laptop" in result.text


@pytest.mark.parametrize(
    "text,device",
    [
        ("take a screenshot of my laptop screen", r"\.\DISPLAY2"),
        ("screenshot the monitor", r"\.\DISPLAY1"),
        ("screenshot the other screen", r"\.\DISPLAY2"),  # focused on the monitor
    ],
)
def test_screenshot_full_captures_a_named_screen(tmp_path, monkeypatch, text, device):
    calls = _fake_screens(monkeypatch, tmp_path, focused="monitor")

    result = actions.screenshot_full(text)

    assert result.status == "ok"
    assert calls == [{"bbox": _PHYSICAL[device], "all_screens": True}]


@pytest.mark.parametrize("text", ["take a screenshot of both screens", "screenshot all my screens"])
def test_screenshot_full_captures_every_screen_only_when_asked(tmp_path, monkeypatch, text):
    calls = _fake_screens(monkeypatch, tmp_path)

    result = actions.screenshot_full(text)

    assert result.status == "ok"
    assert calls == [{"all_screens": True}]


def test_screenshot_full_with_one_screen_just_takes_it(tmp_path, monkeypatch):
    calls = _fake_screens(monkeypatch, tmp_path, monitors_list=(_MONITOR,))
    assert actions.screenshot_full("take a screenshot").status == "ok"
    assert calls == [{"all_screens": True}]


def test_screenshot_full_falls_back_to_the_screen_under_the_mouse(tmp_path, monkeypatch):
    calls = _fake_screens(monkeypatch, tmp_path, focused=None)
    monkeypatch.setattr(actions.win32api, "GetCursorPos", lambda: (1000, 1500))  # on the laptop

    actions.screenshot_full("take a screenshot")

    assert calls == [{"bbox": _PHYSICAL[r"\.\DISPLAY2"], "all_screens": True}]


def test_screenshot_full_declines_a_numbered_screen_rather_than_guess(tmp_path, monkeypatch):
    calls = _fake_screens(monkeypatch, tmp_path)

    result = actions.screenshot_full("screenshot screen two")

    assert result.status == "no_effect"
    assert calls == []


def test_screenshot_full_reports_failure_honestly(tmp_path, monkeypatch):
    _fake_screens(monkeypatch, tmp_path)
    monkeypatch.setattr(actions.ImageGrab, "grab", lambda **kw: (_ for _ in ()).throw(OSError("no display")))

    result = actions.screenshot_full()

    assert result.status == "failed"


def test_screenshot_window_with_no_focused_window_fails_honestly(monkeypatch):
    monkeypatch.setattr(actions.win32gui, "GetForegroundWindow", lambda: 0)
    result = actions.screenshot_window()
    assert result.status == "failed"


def test_screenshot_window_names_the_file_after_the_window(monkeypatch):
    monkeypatch.setattr(actions.win32gui, "GetForegroundWindow", lambda: 12345)
    monkeypatch.setattr(actions.win32gui, "IsWindow", lambda hwnd: True)
    monkeypatch.setattr(actions.win32gui, "GetWindowRect", lambda hwnd: (0, 0, 800, 600))
    monkeypatch.setattr(actions.win32gui, "GetWindowText", lambda hwnd: "main.py - jarvis - Visual Studio Code")
    monkeypatch.setattr(actions, "_matches_app", lambda hwnd, key: key == "vscode")
    monkeypatch.setattr(actions.ImageGrab, "grab", lambda **kw: _FakeImage())
    prefixes = []
    monkeypatch.setattr(actions, "_save_screenshot", lambda image, prefix: prefixes.append(prefix) or actions.Path("x.png"))

    result = actions.screenshot_window()

    assert result.status == "ok"
    assert prefixes == [actions.app_titles.describe_title("vscode", "main.py - jarvis - Visual Studio Code")]


def test_screenshot_window_grabs_exactly_the_window_s_own_rect(monkeypatch):
    monkeypatch.setattr(actions.win32gui, "GetForegroundWindow", lambda: 12345)
    monkeypatch.setattr(actions.win32gui, "IsWindow", lambda hwnd: True)
    monkeypatch.setattr(actions.win32gui, "GetWindowRect", lambda hwnd: (10, 20, 300, 400))
    monkeypatch.setattr(actions.win32gui, "GetWindowText", lambda hwnd: "some window")
    monkeypatch.setattr(actions, "_matches_app", lambda hwnd, key: False)
    grabbed = []
    monkeypatch.setattr(actions.ImageGrab, "grab", lambda **kw: grabbed.append(kw) or _FakeImage())
    monkeypatch.setattr(actions, "_save_screenshot", lambda image, prefix: actions.Path("x.png"))

    actions.screenshot_window()

    assert grabbed == [{"bbox": (10, 20, 300, 400), "all_screens": True}]


# --- restart_explorer (every OS touchpoint faked; never take the real taskbar down) ---


class _FakeShell:
    """psutil.Process stand-in. `exits_cleanly` = honours the exit message; `on_exit` runs once it's gone."""

    def __init__(self, exits_cleanly=True, on_exit=lambda: None):
        self.exits_cleanly = exits_cleanly
        self.on_exit = on_exit
        self.killed = False

    def wait(self, timeout=None):
        if not self.exits_cleanly and not self.killed:
            raise actions.psutil.TimeoutExpired(timeout)
        self.on_exit()

    def kill(self):
        self.killed = True


def _fake_explorer(monkeypatch, shell, tray_hwnd=100):
    """Wires restart_explorer to a fake shell; returns (state, launches, posts)."""
    state = {"tray": tray_hwnd, "invalidated": False}
    launches, posts = [], []
    monkeypatch.setattr(actions, "_shell_tray_hwnd", lambda: state["tray"])
    monkeypatch.setattr(actions, "_poll_until", lambda predicate, **kw: predicate())
    monkeypatch.setattr(actions, "_user_environment", lambda: None)
    monkeypatch.setattr(actions.win32process, "GetWindowThreadProcessId", lambda hwnd: (1, 4242))
    monkeypatch.setattr(actions.psutil, "Process", lambda pid: shell)
    monkeypatch.setattr(actions.win32gui, "PostMessage", lambda *args: posts.append(args))
    monkeypatch.setattr(actions.virtual_desktop, "invalidate", lambda: state.update(invalidated=True))

    def _launch(args, **kw):
        launches.append(args)
        state["tray"] = 200

    monkeypatch.setattr(actions.subprocess, "Popen", _launch)
    return state, launches, posts


@pytest.mark.parametrize("text", ["restart my computer", "restart windows", "restart the computer", ""])
def test_restart_explorer_declines_when_the_shell_is_not_named(monkeypatch, text):
    shell = _FakeShell()
    state, launches, posts = _fake_explorer(monkeypatch, shell)

    result = actions.restart_explorer(text)

    assert result.status == "no_effect"
    assert result.text in phrases.PHRASES["restart_explorer_unclear"]
    assert posts == [] and launches == [] and not shell.killed


def test_restart_explorer_clean_exit_then_relaunches_it_itself(monkeypatch):
    shell = _FakeShell(exits_cleanly=True)
    state, launches, posts = _fake_explorer(monkeypatch, shell)
    shell.on_exit = lambda: state.update(tray=0)  # clean exit: winlogon does NOT bring it back

    result = actions.restart_explorer("restart windows explorer")

    assert result.status == "ok"
    assert posts == [(100, actions._WM_EXIT_EXPLORER, 0, 0)]
    assert not shell.killed
    assert len(launches) == 1 and launches[0][0].lower().endswith("explorer.exe")
    assert state["invalidated"] is True


def test_restart_explorer_kills_an_ignored_exit_and_leaves_the_relaunch_to_winlogon(monkeypatch):
    shell = _FakeShell(exits_cleanly=False)
    state, launches, posts = _fake_explorer(monkeypatch, shell)
    shell.on_exit = lambda: state.update(tray=300)  # killed: AutoRestartShell brings it straight back

    result = actions.restart_explorer("restart the taskbar")

    assert result.status == "ok"
    assert shell.killed
    assert launches == []  # a second explorer.exe would just open a stray folder window


def test_restart_explorer_starts_it_when_no_shell_is_running(monkeypatch):
    state, launches, posts = _fake_explorer(monkeypatch, _FakeShell(), tray_hwnd=0)

    result = actions.restart_explorer("restart explorer")

    assert result.status == "ok"
    assert posts == [] and len(launches) == 1


def test_restart_explorer_reports_honestly_when_it_never_comes_back(monkeypatch):
    shell = _FakeShell(exits_cleanly=True)
    state, launches, posts = _fake_explorer(monkeypatch, shell)
    shell.on_exit = lambda: state.update(tray=0)
    monkeypatch.setattr(actions.subprocess, "Popen", lambda args, **kw: None)  # launched, never shows a taskbar

    result = actions.restart_explorer("restart explorer")

    assert result.status == "failed"
    assert result.text in phrases.PHRASES["restart_explorer_not_back"]
    assert state["invalidated"] is False


def test_restart_explorer_that_cannot_be_stopped_changes_nothing(monkeypatch):
    shell = _FakeShell(exits_cleanly=False)
    shell.kill = lambda: (_ for _ in ()).throw(actions.psutil.AccessDenied(4242))
    state, launches, posts = _fake_explorer(monkeypatch, shell)

    result = actions.restart_explorer("restart explorer")

    assert result.status == "failed"
    assert result.text in phrases.PHRASES["restart_explorer_failed"]
    assert launches == []


def test_screenshots_dir_follows_a_redirected_pictures_folder(monkeypatch):
    # OneDrive moves Pictures; the shell's answer wins over Path.home().
    monkeypatch.setattr(actions.shell, "SHGetKnownFolderPath", lambda folder_id: r"C:\Users\x\OneDrive\Pictures\Screenshots")
    assert actions._screenshots_dir() == actions.Path(r"C:\Users\x\OneDrive\Pictures\Screenshots")


def test_screenshots_dir_falls_back_to_pictures_when_the_folder_is_not_known_yet(monkeypatch):
    def _lookup(folder_id):
        if folder_id == actions.shellcon.FOLDERID_Pictures:
            return r"C:\Users\x\OneDrive\Pictures"
        raise actions.pywintypes.com_error(-2147024894, "not found", None, None)

    monkeypatch.setattr(actions.shell, "SHGetKnownFolderPath", _lookup)
    assert actions._screenshots_dir() == actions.Path(r"C:\Users\x\OneDrive\Pictures\Screenshots")


# --- named repos (places.REPOS) ---


def test_parse_fast_path_intent_named_repo():
    assert actions.parse_fast_path_intent("focus_vscode_repo:haystack") == {
        "action": "focus_vscode_repo",
        "app": "vscode",
        "direction": "none",
        "repo": "haystack",
    }


def _fake_code_windows(monkeypatch, windows):
    """windows: mutable [(hwnd, title)]."""
    focused, launches = [], []
    monkeypatch.setattr(actions, "_code_windows", lambda: list(windows))
    monkeypatch.setattr(actions, "_force_foreground", focused.append)
    monkeypatch.setattr(actions, "is_window_on_current_desktop", lambda hwnd: True)
    monkeypatch.setattr(actions, "_poll_until", lambda predicate, **kw: predicate())
    monkeypatch.setattr(actions.subprocess, "Popen", lambda cmd, **kw: launches.append(cmd))
    return focused, launches


def test_named_repo_focuses_its_own_window_not_a_file_of_the_same_name(monkeypatch):
    windows = [
        (11, "notes.md - jarvis - Visual Studio Code"),
        (22, "address.md - notes [WSL: Ubuntu-24.04] - Visual Studio Code"),
    ]
    focused, launches = _fake_code_windows(monkeypatch, windows)

    result = actions.focus_vscode_repo("notes")

    assert result.status == "ok"
    assert focused == [22] and launches == []


def test_named_repo_opens_in_vscode_when_no_window_has_it(monkeypatch):
    windows = [(11, "main.py - jarvis - Visual Studio Code")]
    focused, launches = _fake_code_windows(monkeypatch, windows)

    def _launch(cmd, **kw):
        launches.append(cmd)
        windows.append((33, "Haystack [WSL: Ubuntu-24.04] - Visual Studio Code"))

    monkeypatch.setattr(actions.subprocess, "Popen", _launch)

    result = actions.focus_vscode_repo("haystack")

    assert result.status == "ok" and "Haystack" in result.text
    assert launches == [actions.places.repo_launch_command("haystack")]
    assert focused == [33]


def test_named_repo_reports_honestly_when_its_window_never_appears(monkeypatch):
    focused, launches = _fake_code_windows(monkeypatch, [])

    result = actions.focus_vscode_repo("haystack")

    assert result.status == "failed"
    assert len(launches) == 1 and focused == []


def test_an_unlisted_repo_name_still_only_focuses_and_never_launches(monkeypatch):
    windows = [(11, "bridge.sol - CrossChain Hub - Visual Studio Code")]
    focused, launches = _fake_code_windows(monkeypatch, windows)

    assert actions.focus_vscode_repo("crosschain").status == "ok"
    assert actions.focus_vscode_repo("payments_api").status == "failed"
    assert focused == [11] and launches == []


# --- play_music ---


def _fake_spotify(monkeypatch, titles, starts_on_post=1):
    """titles: mutable {hwnd: title}; the nth play post starts a track."""
    posts, launches = [], []

    def _post(*args):
        posts.append(args)
        if len(posts) >= starts_on_post:
            titles[args[0]] = "King - KODAK"

    monkeypatch.setattr(actions, "_spotify_windows", lambda: list(titles))
    monkeypatch.setattr(actions.win32gui, "GetWindowText", lambda hwnd: titles[hwnd])
    monkeypatch.setattr(actions.win32gui, "PostMessage", _post)
    monkeypatch.setattr(actions, "_poll_until", lambda predicate, **kw: predicate())
    monkeypatch.setattr(actions.subprocess, "Popen", lambda cmd, **kw: launches.append(cmd))
    return posts, launches


def test_play_music_tells_an_idle_spotify_to_play(monkeypatch):
    posts, launches = _fake_spotify(monkeypatch, {7: "Spotify Premium"})

    result = actions.play_music()

    assert result.status == "ok" and result.text in phrases.PHRASES["music_playing"]
    assert posts == [(7, actions._WM_APPCOMMAND, 7, actions._APPCOMMAND_MEDIA_PLAY << 16)]
    assert launches == []


def test_play_music_leaves_a_playing_spotify_alone(monkeypatch):
    # A toggle key would pause it.
    posts, launches = _fake_spotify(monkeypatch, {7: "King - KODAK"})

    result = actions.play_music()

    assert result.status == "no_effect"
    assert posts == [] and launches == []


def test_play_music_launches_spotify_first_when_it_is_not_running(monkeypatch):
    titles = {}
    posts, launches = _fake_spotify(monkeypatch, titles)

    def _launch(cmd, **kw):
        launches.append(cmd)
        titles[7] = "Spotify Premium"

    monkeypatch.setattr(actions.subprocess, "Popen", _launch)

    result = actions.play_music()

    assert result.status == "ok"
    assert launches == [actions.APPS["spotify"]["launch_command"]] and len(posts) == 1


def test_play_music_retries_while_a_starting_spotify_ignores_it(monkeypatch):
    posts, _ = _fake_spotify(monkeypatch, {7: "Spotify Premium"}, starts_on_post=3)

    assert actions.play_music().status == "ok"
    assert len(posts) == 3


def test_play_music_reports_honestly_when_nothing_starts(monkeypatch):
    posts, _ = _fake_spotify(monkeypatch, {7: "Spotify Premium"}, starts_on_post=99)

    result = actions.play_music()

    assert result.status == "failed" and result.text in phrases.PHRASES["music_not_started"]


def test_play_music_reports_honestly_when_spotify_never_comes_up(monkeypatch):
    posts, launches = _fake_spotify(monkeypatch, {})

    result = actions.play_music()

    assert result.status == "failed" and result.text in phrases.PHRASES["music_no_spotify_window"]
    assert len(launches) == 1 and posts == []


# --- the HUD's own terminal window ---


def test_the_hud_s_own_terminal_window_is_never_an_app_match(monkeypatch):
    monkeypatch.setattr(actions.win32gui, "IsWindowVisible", lambda hwnd: True)
    monkeypatch.setattr(actions.win32gui, "GetWindowText", lambda hwnd: "Jarvis")
    monkeypatch.setattr(actions.win32gui, "GetClassName", lambda hwnd: "CASCADIA_HOSTING_WINDOW_CLASS")
    monkeypatch.setattr(actions, "_process_exe_name", lambda hwnd: "windowsterminal.exe")
    monkeypatch.setattr(actions, "_own_terminal_window", lambda: 500)

    assert actions._matches_app(500, "terminal") is False
    assert actions._matches_app(501, "terminal") is True


def test_own_terminal_window_is_the_root_owner_of_the_console(monkeypatch):
    owners = {(40, actions.win32con.GA_ROOTOWNER): 500}
    monkeypatch.setattr(actions.win32console, "GetConsoleWindow", lambda: 40)
    monkeypatch.setattr(actions.win32gui, "GetAncestor", lambda hwnd, flag: owners.get((hwnd, flag), 0))
    assert actions._own_terminal_window() == 500

    monkeypatch.setattr(actions.win32console, "GetConsoleWindow", lambda: 0)
    assert actions._own_terminal_window() == 0


_SCREENS = [
    actions.monitors.MonitorInfo(r"\\.\DISPLAY1", "monitor", False, True, "", (0, 0, 1920, 1080), (0, 0, 1920, 1040)),
    actions.monitors.MonitorInfo(r"\\.\DISPLAY2", "laptop", True, False, "", (0, 1080, 1536, 1944), (0, 1080, 1536, 1904)),
]


def _window(hwnd, monitor_key, z_index, minimized=False):
    return actions.window_context.WindowInfo(hwnd, f"window {hwnd}", monitor_key, z_index, False, minimized, False, True)


@pytest.fixture
def fake_screens(monkeypatch):
    placed = []
    monkeypatch.setattr(actions.monitors, "list_monitors", lambda **kw: _SCREENS)
    monkeypatch.setattr(actions.window_context, "foreground_monitor_key", lambda: "laptop")
    monkeypatch.setattr(actions.win32gui, "GetForegroundWindow", lambda: 7)
    monkeypatch.setattr(actions.win32gui, "IsWindow", lambda hwnd: True)
    monkeypatch.setattr(actions.win32gui, "IsIconic", lambda hwnd: False)
    monkeypatch.setattr(actions, "_own_terminal_window", lambda: 500)
    monkeypatch.setattr(actions, "_resolve_app_key_for_window", lambda hwnd: "vscode" if hwnd == 7 else None)
    monkeypatch.setattr(actions, "_force_foreground", lambda hwnd: None)
    monkeypatch.setattr(actions, "_place_on_monitor", lambda hwnd, key, by_key: placed.append((hwnd, key)) or True)
    return placed


def test_move_to_monitor_moves_the_named_app_not_the_focused_window(fake_screens, monkeypatch):
    monkeypatch.setattr(actions, "_find_app_windows", lambda app, current_desktop_only=True: [21, 22])
    monkeypatch.setattr(
        actions.window_context, "enrich_windows", lambda hwnds: [_window(21, "laptop", 0), _window(22, "monitor", 1)]
    )
    result = actions.move_window_to_monitor("move one chrome to my laptop screen", "chrome")
    assert fake_screens == [(22, "laptop")]
    assert result.status == "ok" and "Chrome" in result.text


def test_move_to_monitor_reads_the_destination_not_the_source(fake_screens):
    result =actions.move_window_to_monitor("move this from a laptop screen to monitor")
    assert fake_screens == [(7, "monitor")]
    assert result.status == "ok" and "VS Code" in result.text


def test_move_to_monitor_finds_the_app_named_in_a_bare_fast_path_match(fake_screens, monkeypatch):
    # The move_to_monitor seed label carries no app: "move spotify to the other screen".
    looked_up = []
    monkeypatch.setattr(
        actions, "_find_app_windows", lambda app, current_desktop_only=True: looked_up.append(app) or [31]
    )
    monkeypatch.setattr(actions.window_context, "enrich_windows", lambda hwnds: [_window(31, "laptop", 0)])
    actions.move_window_to_monitor("move spotify to the other screen")
    assert looked_up == ["spotify"] and fake_screens == [(31, "monitor")]
    assert actions._app_named_in("move vs code".split()) == "vscode"
    assert actions._app_named_in("move it".split()) is None


def test_move_to_monitor_this_means_the_focused_window_even_with_an_app(fake_screens, monkeypatch):
    monkeypatch.setattr(actions, "_find_app_windows", lambda *a, **kw: pytest.fail("app windows looked up for 'this'"))
    actions.move_window_to_monitor("move this to the monitor", "chrome")
    assert fake_screens == [(7, "monitor")]


def test_move_to_monitor_named_app_not_open_never_launches(fake_screens, monkeypatch):
    monkeypatch.setattr(actions, "_find_app_windows", lambda app, current_desktop_only=True: [])
    monkeypatch.setattr(actions.window_context, "enrich_windows", lambda hwnds: [])
    monkeypatch.setattr(actions.subprocess, "Popen", lambda *a, **kw: pytest.fail("launched"))
    result = actions.move_window_to_monitor("move chrome to my laptop", "chrome")
    assert result.status == "no_effect" and result.text in [
        p.format(app="Chrome") for p in phrases.PHRASES["move_monitor_app_missing"]
    ]
    assert fake_screens == []


def test_move_and_snap_never_act_on_jarvis_s_own_window(fake_screens, monkeypatch):
    monkeypatch.setattr(actions.win32gui, "GetForegroundWindow", lambda: 500)
    monkeypatch.setattr(actions.win32api, "keybd_event", lambda *a: pytest.fail("snapped Jarvis's own window"))
    assert actions.move_window_to_monitor("move this to my laptop").text in phrases.PHRASES["own_window_focused"]
    assert actions.snap_window("left").text in phrases.PHRASES["own_window_focused"]
    assert fake_screens == []


def test_snap_window_names_what_it_snapped(fake_screens, monkeypatch):
    monkeypatch.setattr(actions.win32api, "keybd_event", lambda *a: None)
    monkeypatch.setattr(actions.time, "sleep", lambda s: None)
    result = actions.snap_window("left")
    assert result.text in [p.format(app="VS Code", direction="left") for p in phrases.PHRASES["snap_app"]]


def test_dispatch_passes_utterance_and_app_to_move_to_monitor(monkeypatch):
    calls = []
    monkeypatch.setitem(actions.ACTIONS, "move_to_monitor", lambda text, app: calls.append((text, app)) or "ok")
    actions.dispatch_llm_action({"action": "move_to_monitor", "app": "vscode", "direction": "none", "repo": ""}, "move vs code to my laptop")
    assert calls == [("move vs code to my laptop", "vscode")]
    assert actions.parse_fast_path_intent("move_to_monitor")["action"] == "move_to_monitor"


@pytest.mark.parametrize(
    "action, app, text, expected",
    [
        ("focus_or_launch_app", "chrome", "move one Chrome to my laptop screen", ("move_to_monitor", "chrome")),
        ("focus_or_launch_app", "chrome", "put chrome on my laptop screen", ("move_to_monitor", "chrome")),
        ("switch_desktop", "none", "move this window to my laptop", ("move_to_monitor", "none")),
        ("snap_window", "none", "move this to the other screen", ("move_to_monitor", "none")),
        ("switch_desktop", "none", "move this to the next desktop", ("switch_desktop", "none")),
        ("snap_window", "none", "snap this to the left", ("snap_window", "none")),
        ("focus_or_launch_app", "chrome", "open chrome on my laptop screen", ("focus_or_launch_app", "chrome")),
        ("describe_screen", "none", "move on, what's on my laptop screen", ("describe_screen", "none")),
    ],
)
def test_reroute_screen_move(action, app, text, expected):
    parsed = {"action": action, "app": app, "direction": "left" if action == "snap_window" else "none", "repo": ""}
    rerouted = actions.reroute_screen_move(parsed, text)
    assert (rerouted["action"], rerouted["app"]) == expected
