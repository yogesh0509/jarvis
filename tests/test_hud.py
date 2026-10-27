"""HUD tests.

Render paths run on a background thread and write escape sequences, so a bad format
string would only show as a garbled terminal. Force the enabled state against a StringIO
and assert they execute. Disabled mode (pythonw.exe: stdout is a log file) must emit no ANSI.
"""

import io
import re
import sys
import threading
import time

import pytest

import hud


# Bind hud's own _stream, not sys.stdout: pytest re-installs capture between fixture setup
# and the test call, so a patched sys.stdout is silently replaced.


@pytest.fixture(autouse=True)
def _reset_hud_state():
    """hud is a module-level singleton; reset flash/state/level so tests do not leak."""
    yield
    hud._hud._flash = None
    hud._hud._pending = None
    hud._hud.state = hud.DORMANT
    hud._hud._level = 0.0
    hud._hud._raw_level = 0.0
    hud._hud.debug = False
    hud._hud.last_render_error = None


@pytest.fixture
def captured(monkeypatch):
    """Force the HUD on, pointed at a buffer, with no render thread running."""
    buffer = io.StringIO()
    monkeypatch.setattr(hud._hud, "_stream", buffer)
    monkeypatch.setattr(hud._hud, "enabled", True)
    monkeypatch.setattr(hud._hud, "_size", (100, 30))
    yield buffer
    hud._hud._pending = None
    hud._hud._flash = None
    hud._hud.state = hud.DORMANT


@pytest.fixture
def disabled(monkeypatch):
    buffer = io.StringIO()
    monkeypatch.setattr(hud._hud, "_stream", buffer)
    monkeypatch.setattr(hud._hud, "enabled", False)
    return buffer


def test_every_content_method_renders_without_error(captured):
    hud.banner()
    hud.utterance("open chrome for me")
    hud.pending("consulting local model", spinner=True)
    hud.resolve("focus_or_launch_app   0.95")
    hud.reply("Already up on this desktop, sir.")
    hud.reply("Nothing to minimise.", ok=False)
    hud.line("system message", "system")
    out = captured.getvalue()
    assert "open chrome for me" in out
    assert "Already up on this desktop, sir." in out
    assert "\x1b[" in out


def test_raw_write_failure_is_swallowed_not_propagated(captured, monkeypatch):
    """hud.line() must never raise.

    An OSError from write() escaping into on_press killed keyboard's shared hook thread.
    """

    class _ExplodingStream:
        def write(self, text):
            raise OSError(1, "Incorrect function")

        def flush(self):
            pass

    monkeypatch.setattr(hud._hud, "_stream", _ExplodingStream())
    hud.line("this should not raise", "system")
    assert hud._hud.last_render_error is not None
    assert "Incorrect function" in hud._hud.last_render_error


def test_pending_is_rewritten_in_place_not_appended(captured):
    """The transcript echoes once; carriage return + erase-line redraws the status line."""
    hud.utterance("run ls command")
    hud.pending("consulting local model", spinner=True)
    hud.resolve("count_app_windows")
    out = captured.getvalue()
    assert out.count("run ls command") == 1
    assert "\r\x1b[2K" in out


def test_draw_bands_paints_reserved_rows_and_restores_the_cursor(captured):
    hud._hud._draw_bands()
    out = captured.getvalue()
    assert "\x1b7" in out and "\x1b8" in out          # DECSC / DECRC
    assert "\x1b[1;1H" in out                          # top band
    assert "\x1b[30;1H" in out                         # bottom band, rows=30


def test_scroll_region_reserves_top_and_bottom(captured):
    hud._hud._apply_scroll_region()
    # rows=30, one row reserved at the top and three at the bottom.
    assert "\x1b[2;27r" in captured.getvalue()


def test_flash_expires_back_to_the_steady_state():
    hud._hud.state = hud.SESSION
    hud.flash(hud.ACTING, seconds=0.0)
    assert hud._hud._effective_state() == hud.SESSION


def test_flash_does_not_clobber_a_steady_state_set_while_it_is_up():
    """A reply landing as the session closed must not revert the close."""
    hud._hud.state = hud.SESSION
    hud.begin_flash(hud.THINKING)
    hud.set_state(hud.ARMED)
    assert hud._hud._effective_state() == hud.THINKING
    hud.end_flash()
    assert hud._hud._effective_state() == hud.ARMED


def test_end_flash_leaves_a_timed_flash_alone():
    hud._hud.state = hud.ARMED
    hud.flash(hud.ERROR, seconds=5.0)
    hud.end_flash()
    assert hud._hud._effective_state() == hud.ERROR


def test_reply_with_ok_false_flashes_error_state(captured):
    """Pins hud.py's half of the Outcome fix: ok=False must flash ERROR."""
    hud._hud.state = hud.ARMED
    hud.reply("That didn't take, sir.", ok=False)
    assert hud._hud._effective_state() == hud.ERROR


def test_reply_with_ok_true_does_not_flash_error_state(captured):
    hud._hud.state = hud.ARMED
    hud.reply("Minimised, sir.", ok=True)
    assert hud._hud._effective_state() != hud.ERROR


def test_main_only_references_glyph_kinds_that_exist():
    """A hud.line kind with no _GLYPH entry silently degrades to dim grey; scan main.py for them."""
    import main

    source = open(main.__file__, encoding="utf-8").read()
    used = set(re.findall(r'hud\.line\(\s*[^,]+,\s*"([^"]+)"', source))
    assert used, "expected main.py to use hud.line's kind argument somewhere"
    missing = used - set(hud._GLYPH)
    assert not missing, f"main.py uses unknown hud.line kinds: {missing}"


def test_confidence_bar_colour_tracks_the_score():
    strong = hud.confidence_bar(0.95)
    weak = hud.confidence_bar(0.30)
    assert strong != weak
    assert strong.count("▰") == 10   # full at 0.95 -> rounds to 10 cells
    assert weak.count("▰") == 3


def test_meter_is_empty_when_silent_and_fills_when_loud():
    hud._hud._level = 0.0
    assert hud._hud._meter().strip() == ""
    hud._hud._level = 1.0
    assert "█" in hud._hud._meter()


def test_meter_goes_flat_when_input_is_blocked():
    """No live level while input is blocked: a quiet meter would read as still listening."""
    hud._hud._level = 1.0  # loud, would otherwise show a full meter
    hud.set_input_blocked("speaking")
    try:
        meter = hud._hud._meter()
        assert "█" not in meter
        assert "▁" not in meter
        # Distinct from an all-empty meter, so "blocked" differs from "just quiet".
        assert meter.strip() != ""
    finally:
        hud.set_input_blocked(None)


def test_status_text_shows_the_blocked_reason_and_clears_it():
    hud.set_input_blocked("push-to-talk held")
    try:
        assert "push-to-talk held" in hud._hud._status_text(120)
    finally:
        hud.set_input_blocked(None)
    assert "push-to-talk held" not in hud._hud._status_text(120)


def test_status_text_is_identical_whether_reason_was_ever_set_or_not():
    """Clearing the reason leaves no trace: byte-identical to a never-blocked status."""
    hud.set_input_blocked(None)
    never_blocked = hud._hud._status_text(120)
    hud.set_input_blocked("speaking")
    hud.set_input_blocked(None)
    was_blocked_then_cleared = hud._hud._status_text(120)
    assert never_blocked == was_blocked_then_cleared


def test_status_text_shows_the_timer_countdown_and_clears_it():
    hud.set_timer_countdown("9 minutes")
    try:
        assert "9 minutes" in hud._hud._status_text(120)
    finally:
        hud.set_timer_countdown(None)
    assert "9 minutes" not in hud._hud._status_text(120)


def test_status_text_is_identical_whether_a_timer_was_ever_set_or_not():
    hud.set_timer_countdown(None)
    never_had_one = hud._hud._status_text(120)
    hud.set_timer_countdown("5 minutes")
    hud.set_timer_countdown(None)
    had_one_then_cleared = hud._hud._status_text(120)
    assert never_had_one == had_one_then_cleared


def test_feed_level_never_allocates_or_raises_on_extremes():
    for value in (0.0, 1.0, 1e-9, 42.0):
        hud.feed_level(value)


def test_recording_band_brightness_tracks_level():
    """The room-lighting effect: band brightness follows the mic, not a constant."""
    hud._hud.state = hud.RECORDING
    hud._hud._colour = list(hud._STATES[hud.RECORDING][0])
    hud._hud._level = 0.0
    quiet = hud._hud._band_colour()
    hud._hud._level = 1.0
    loud = hud._hud._band_colour()
    assert sum(loud) > sum(quiet)


def test_asleep_and_armed_are_different_hues_not_just_brightness():
    """ASLEEP and ARMED must differ in hue, not just brightness, to be distinct on room lights."""
    asleep = hud._STATES[hud.ASLEEP][0]
    armed = hud._STATES[hud.ARMED][0]
    assert asleep != armed
    # ARMED is red-dominant; ASLEEP must not be merely a dimmer version of it.
    assert armed[0] == max(armed)
    assert asleep[0] != max(asleep)


def test_disabled_hud_emits_no_escape_sequences(disabled):
    hud.banner()
    hud.utterance("open chrome")
    # confidence_bar is embedded in a line, so it must respect disabled mode too.
    hud.resolve(f"focus_or_launch_app  {hud.confidence_bar(0.95)}")
    hud.reply("Done.")
    hud.line("something", "system")
    out = disabled.getvalue()
    assert "\x1b" not in out
    assert "open chrome" in out


def test_confidence_bar_is_unstyled_when_disabled(disabled):
    assert "\x1b" not in hud.confidence_bar(0.95)
    assert "\x1b" not in hud.confidence_bar(0.2)


def test_note_is_silent_unless_debug_is_on(disabled):
    hud.set_debug(False)
    hud.note("internal detail")
    assert disabled.getvalue() == ""
    hud.set_debug(True)
    hud.note("internal detail")
    assert "internal detail" in disabled.getvalue()
    hud.set_debug(False)


def test_boot_step_reports_failure_without_swallowing_the_exception(captured):
    with pytest.raises(ValueError):
        with hud.boot_step("transcription core", "detail"):
            raise ValueError("boom")
    assert "failed" in captured.getvalue()


def test_init_declines_when_stdout_is_not_a_terminal(monkeypatch):
    """Under pythonw.exe, stdout is logs/jarvis.log -- ANSI must not go there."""
    monkeypatch.setattr(sys, "stdout", io.StringIO())
    monkeypatch.setattr(hud._hud, "enabled", False)
    monkeypatch.setattr(hud._hud, "_stream", None)
    hud._hud.init()
    assert hud._hud.enabled is False
    assert hud._hud._stream is None


def test_render_loop_survives_a_burst_of_real_work(monkeypatch):
    """Run the real render thread while states, levels and sizes change.

    _render_loop swallows its own exceptions, so a broken format string would freeze the HUD
    silently; last_render_error must stay empty.
    """
    buffer = io.StringIO()
    monkeypatch.setattr(hud._hud, "_stream", buffer)
    monkeypatch.setattr(hud._hud, "enabled", True)
    monkeypatch.setattr(hud._hud, "last_render_error", None)
    hud._hud._stop.clear()
    thread = threading.Thread(target=hud._hud._render_loop, daemon=True)
    thread.start()
    try:
        for size in ((100, 30), (40, 12), (200, 60), (20, 6)):
            hud._hud._size = size
            for state in (hud.ARMED, hud.SESSION, hud.RECORDING, hud.THINKING, hud.OFFLINE):
                hud.set_state(state)
                hud.feed_level(0.2)
                hud.set_counters(cmds=7, llm=2)
                time.sleep(0.02)
        hud.pending("consulting local model", spinner=True)
        time.sleep(0.15)
    finally:
        hud._hud._stop.set()
        thread.join(timeout=1.0)
        hud._hud._stop.clear()
    assert hud._hud.last_render_error is None, hud._hud.last_render_error
    assert buffer.getvalue()


def test_bands_disable_autowrap_while_painting(captured):
    """The last band fills the bottom-right cell; with autowrap on, painting scrolls the display."""
    hud._hud._draw_bands()
    out = captured.getvalue()
    assert "\x1b[?7l" in out, "autowrap must be disabled before painting the bands"
    assert "\x1b[?7h" in out, "autowrap must be restored afterwards"
    # Order: save cursor, wrap off, paint, wrap on, restore cursor.
    assert (
        out.index("\x1b7")
        < out.index("\x1b[?7l")
        < out.index("\x1b[1;1H")
        < out.index("\x1b[?7h")
        < out.index("\x1b8")
    )


def test_pending_line_is_truncated_to_one_row(captured):
    """The pending line is rewritten in place, so a wrap would strand half of it."""
    hud._hud._size = (60, 30)
    hud.pending("x" * 500, spinner=True)
    painted = captured.getvalue().rsplit("\r\x1b[2K", 1)[-1]
    visible = re.sub(r"\x1b\[[0-9;?]*[a-zA-Z]", "", painted)
    assert len(visible) <= 60
