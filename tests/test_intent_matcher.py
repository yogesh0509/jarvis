"""
Light integration coverage for the fast embedding-matcher path, using the real
local BGE model (not mocked: the embedding behavior is the point).
"""

import pytest

from intent_matcher import IntentMatcher


@pytest.fixture(scope="module")
def matcher():
    return IntentMatcher()


@pytest.mark.parametrize(
    "phrase,expected_intent",
    [
        ("open chrome", "focus_or_launch_app:chrome"),
        ("can you open chrome for me", "focus_or_launch_app:chrome"),
        ("bring up discord", "focus_or_launch_app:discord"),
        ("close vs code", "minimize_app:vscode"),
        ("go to the next desktop", "switch_desktop:next"),
        ("stop listening", "disable_listening"),
        ("start listening", "enable_listening"),
        ("take dictation", "start_dictation"),
        ("start dictation", "start_dictation"),
        ("open the terminal", "focus_or_launch_app:terminal"),
        ("snap left", "snap_window:left"),
        ("snap to the right", "snap_window:right"),
        ("turn the volume up", "volume_up"),
        ("turn the volume down", "volume_down"),
        ("mute", "toggle_mute"),
        ("next track", "media_next_track"),
        ("lock my computer", "lock_workstation"),
        ("restart windows explorer", "restart_explorer"),
        ("can you restart explorer", "restart_explorer"),
        ("the taskbar is frozen restart it", "restart_explorer"),
        ("open file explorer", "focus_or_launch_app:file_explorer"),
        ("close file explorer", "minimize_app:file_explorer"),
        ("what's on my screen", "describe_screen"),
        ("what am I looking at right now", "describe_screen"),
        ("play some music", "play_music"),
        ("play the song", "play_music"),
        ("play music on spotify", "play_music"),
        # Bare transport words and every way of stopping must stay on the toggle key.
        ("play", "media_play_pause"),
        ("pause the music", "media_play_pause"),
        ("stop the music", "media_play_pause"),
        ("open d drive", "focus_or_launch_app:local_disk_d"),
    ],
)
def test_known_phrases_match_expected_intent(matcher, phrase, expected_intent):
    result = matcher.match(phrase)
    assert result.intent == expected_intent


def test_unrelated_phrase_does_not_match(matcher):
    result = matcher.match("what's the weather like today")
    assert result.intent is None


def test_desktop_number_phrase_still_false_positives_on_next_desktop(matcher):
    # Documents the known false positive main.py's number guard catches; if the match changes, look.
    result = matcher.match("switch to desktop 2")
    assert result.intent == "switch_desktop:next"
    assert result.score >= 0.80
