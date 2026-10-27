"""The terminal HUD: the single locked writer for everything the user sees.

A DECSTBM scroll region reserves row 1 and the last three rows (state-colour band, status line
and two more bands) so ordinary printing scrolls only the middle. The full-width bands feed the
monitor-sync room lights; state colour eases toward its target. When stdout isn't a TTY it
degrades to plain print() and starts no render thread. Audio callbacks only call feed_level():
nothing here may block them.
Decisions: docs/decisions/hud.md
"""

import os
import shutil
import sys
import threading
import time
import traceback

# --- state -> colour/label ------------------------------------------
# Matches the "Jarvis HUD" terminal scheme: red rest, cyan listening, amber thinking, gold success.
DORMANT = "dormant"
ARMED = "armed"
SESSION = "session"
RECORDING = "recording"
THINKING = "thinking"
ACTING = "acting"
ERROR = "error"
ASLEEP = "asleep"
OFFLINE = "offline"
# Dictation is its own state, not SESSION: speech is typed, not matched, and "power down" does
# not close it, so it needs a distinct colour.
DICTATING = "dictating"

_STATES = {
    DORMANT: ((60, 16, 10), "STANDBY"),
    ARMED: ((120, 28, 16), "ARMED"),
    SESSION: ((0, 140, 190), "SESSION OPEN"),
    RECORDING: ((0, 217, 255), "LISTENING"),
    THINKING: ((255, 160, 40), "THINKING"),
    ACTING: ((255, 190, 90), "ACTING"),
    ERROR: ((255, 42, 31), "PROBLEM"),
    # A different hue from ARMED, not a dimmer red: the two must stay distinguishable on the lights.
    ASLEEP: ((14, 10, 34), "LOW POWER"),
    OFFLINE: ((70, 70, 78), "OFF DUTY"),
    DICTATING: ((120, 190, 120), "DICTATING"),
}

# Foreground accents for scrolling content, independent of the state colour.
_GOLD = (255, 216, 168)
_CYAN = (0, 217, 255)
_AMBER = (255, 176, 64)
_RED = (255, 82, 68)
_DIM = (122, 96, 88)
_WHITE = (240, 230, 225)
_GREEN = (110, 220, 130)

_GLYPH = {
    "user": ("⟩", _CYAN),
    "reply": ("◂", _GOLD),
    "intent": ("▸", _AMBER),
    "system": ("◇", _DIM),
    "warn": ("⚠", _RED),
    "dim": ("·", _DIM),
    # Every kind main.py passes needs a key here: an unknown kind silently falls back to "system".
    "ok": ("✓", _GREEN),
}

_SPINNER = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
_METER_BLOCKS = " ▁▂▃▄▅▆▇█"
_METER_CELLS = 14

_FPS = 15.0
_EASE = 0.18  # per-frame lerp toward the target colour: ~300ms to settle
_TOP_ROWS = 1
_BOTTOM_ROWS = 3


def _fg(rgb):
    return f"\x1b[38;2;{rgb[0]};{rgb[1]};{rgb[2]}m"


def _bg(rgb):
    return f"\x1b[48;2;{rgb[0]};{rgb[1]};{rgb[2]}m"


_RESET = "\x1b[0m"


class _Hud:
    def __init__(self):
        self.lock = threading.RLock()
        self.enabled = False
        self.debug = False
        self.state = DORMANT
        self._colour = list(_STATES[DORMANT][0])
        self._target = list(_STATES[DORMANT][0])
        self._level = 0.0        # eased mic level, 0..1
        self._raw_level = 0.0    # written by the audio callbacks, read here
        self._started = time.time()
        self._counters = {}
        # Steady state is owned by the listener loop; flashes (gold/red/amber) overlay it and expire
        # to whatever it has become. Never snapshot-and-restore: that clobbered mid-flash changes.
        self._flash = None  # (state, expiry_or_None) -- None expiry means "until cleared"
        self._pending = None     # (text, spinner_started_at) for the line being rewritten in place
        self._thread = None
        self._stop = threading.Event()
        self._size = (80, 24)
        # Bound once in init(), after stdout is known to be a real terminal; never re-resolved.
        self._stream = None
        # Last render failure, surfaced by `jarvis status` (the loop swallows exceptions).
        self.last_render_error = None
        # Persistent "not being heard" reason shown in the status strip; None = listening normally.
        self._input_blocked_reason = None
        # Persistent "time remaining" text; None = no timer running.
        self._timer_countdown = None

    def _out(self):
        return self._stream if self._stream is not None else sys.stdout

    # --- lifecycle --------------------------------------------------

    def init(self):
        """Safe to call when stdout is a file or missing -- just stays disabled."""
        stream = sys.stdout
        if stream is None or not hasattr(stream, "isatty"):
            return

        # Force UTF-8 before anything is written: a cp1252 console can't encode the HUD glyphs and
        # a UnicodeEncodeError killed boot. Runs before the isatty check (the plain path needs it too).
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

        try:
            if not stream.isatty():
                return
        except Exception:
            return
        if os.environ.get("JARVIS_PLAIN"):
            return
        if not _enable_vt():
            return
        self._stream = stream
        self.enabled = True
        self._size = shutil.get_terminal_size((80, 24))
        self._apply_scroll_region()
        self._thread = threading.Thread(target=self._render_loop, daemon=True)
        self._thread.start()

    def shutdown(self):
        if not self.enabled:
            return
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=0.5)
        with self.lock:
            self._finalize_pending()
            # Drop the scroll region, or the shell inherits a terminal that only scrolls its middle rows.
            out = self._out()
            out.write("\x1b[r\x1b[?25h")
            rows = self._size[1]
            out.write(f"\x1b[{rows};1H\n")
            out.flush()
        self.enabled = False

    # --- inputs from the rest of the app ----------------------------

    def feed_level(self, rms):
        """Called from the audio callbacks: one float store, no lock/allocation/I/O (blocking drops frames)."""
        if rms > self._raw_level:
            self._raw_level = rms
        else:
            self._raw_level = self._raw_level * 0.7 + rms * 0.3

    def set_state(self, state):
        """Set the steady state. Never disturbs an in-flight flash."""
        with self.lock:
            if state in _STATES:
                self.state = state

    def flash(self, state, seconds=0.45):
        """Transient colour that expires back to the steady state."""
        with self.lock:
            if state in _STATES:
                self._flash = (state, time.time() + seconds)

    def begin_flash(self, state):
        """Open-ended flash -- held until end_flash(). Used for 'thinking'."""
        with self.lock:
            if state in _STATES:
                self._flash = (state, None)

    def end_flash(self):
        with self.lock:
            if self._flash is not None and self._flash[1] is None:
                self._flash = None

    def _effective_state(self):
        flash = self._flash
        if flash is not None:
            if flash[1] is None or time.time() < flash[1]:
                return flash[0]
            self._flash = None
        return self.state

    def set_counters(self, **values):
        with self.lock:
            self._counters.update(values)

    def set_input_blocked(self, reason):
        """reason: None (listening normally) or a short string, shown in the status strip while set.

        One flat mechanism for routine and hard-fault reasons alike; callers signal severity by the
        reason text and by also calling begin_flash(ERROR). The mic meter goes flat while blocked.
        """
        with self.lock:
            self._input_blocked_reason = reason

    def set_timer_countdown(self, text):
        """text: None (no timer running) or a short "time remaining" string, pushed by timers.py.

        Pushed, not pulled, so hud.py stays a leaf module with no knowledge of timers.py.
        """
        with self.lock:
            self._timer_countdown = text

    # --- scrolling content ------------------------------------------

    def line(self, text, kind="system"):
        """One finished line of transcript, with its glyph and left gutter."""
        glyph, colour = _GLYPH.get(kind, _GLYPH["system"])
        with self.lock:
            self._finalize_pending()
            if not self.enabled:
                self._out().write(f"{text}\n")
                self._out().flush()
                return
            self._raw(f"{self._gutter()}{_fg(colour)}{glyph}{_RESET} {_fg(_WHITE)}{text}{_RESET}\n")

    def utterance(self, text):
        """What was heard, printed as soon as transcription finishes (before resolving, which can take
        seconds). pending()/resolve() then rewrite one status line under it in place.
        """
        glyph, colour = _GLYPH["user"]
        stamp = time.strftime("%H:%M:%S")
        with self.lock:
            self._finalize_pending()
            if not self.enabled:
                self._out().write(f'Heard: "{text}"\n')
                self._out().flush()
                return
            self._raw(
                f"\n{self._gutter()}{_fg(_DIM)}{stamp}{_RESET}  "
                f"{_fg(colour)}{glyph}{_RESET} {_fg(_WHITE)}{text}{_RESET}\n"
            )

    def pending(self, text, spinner=False):
        """Open (or replace) the in-place status line under the current utterance."""
        with self.lock:
            if not self.enabled:
                if self.debug:
                    self._out().write(f"[{text}]\n")
                    self._out().flush()
                return
            self._finalize_pending(newline=False)
            self._pending = (text, time.time() if spinner else None)
            self._paint_pending()

    def resolve(self, text, kind="intent"):
        """Rewrite the open status line one last time and close it off."""
        glyph, colour = _GLYPH.get(kind, _GLYPH["intent"])
        with self.lock:
            if not self.enabled:
                self._out().write(f"{text}\n")
                self._out().flush()
                return
            self._pending = None
            self._raw(f"\r\x1b[2K{self._gutter()}{'':10}{_fg(colour)}{glyph}{_RESET} {_fg(colour)}{text}{_RESET}\n")

    def reply(self, text, ok=True):
        kind = "reply" if ok else "warn"
        glyph, colour = _GLYPH[kind]
        with self.lock:
            self._finalize_pending()
            if not self.enabled:
                self._out().write(f"{text}\n")
                self._out().flush()
                return
            self._raw(f"{self._gutter()}{'':10}{_fg(colour)}{glyph}{_RESET} {_fg(colour)}{text}{_RESET}\n")
        self.flash(ACTING if ok else ERROR)

    def note(self, text):
        """Dim aside -- only shown when debug output is on."""
        if not self.debug:
            return
        with self.lock:
            self._finalize_pending()
            if not self.enabled:
                self._out().write(f"[{text}]\n")
                self._out().flush()
                return
            self._raw(f"{self._gutter()}{'':10}{_fg(_DIM)}· {text}{_RESET}\n")

    # --- rendering internals ----------------------------------------

    def _gutter(self):
        """Two columns of state colour on every content line (left light zone, and a history track)."""
        return f"{_bg(tuple(int(c) for c in self._colour))}  {_RESET} "

    def _raw(self, text):
        try:
            out = self._out()
            out.write(text)
            out.flush()
        except Exception:
            # Must never raise: callers include main's on_press on `keyboard`'s shared hook thread,
            # and an escaping OSError (WinError 1) killed it, leaving push-to-talk dead.
            self.last_render_error = traceback.format_exc()

    def _finalize_pending(self, newline=True):
        if self._pending is not None:
            self._pending = None
            if newline and self.enabled:
                self._raw("\n")

    def _paint_pending(self):
        """Rewrites the current line without scrolling (CR, erase-line, redraw), so the spinner ticks."""
        if self._pending is None:
            return
        text, spin_since = self._pending
        if spin_since is not None:
            frame = _SPINNER[int((time.time() - spin_since) * 12) % len(_SPINNER)]
            elapsed = time.time() - spin_since
            suffix = f"  {elapsed:4.1f}s"
        else:
            frame = "◍"
            suffix = ""
        # Truncate to one row: a wrapped line would leave stranded rows when erased in place.
        room = max(8, self._size[0] - 16 - len(suffix))
        text = text if len(text) <= room else text[: room - 1] + "…"
        self._raw(
            f"\r\x1b[2K{self._gutter()}{'':10}{_fg(_AMBER)}{frame}{_RESET} "
            f"{_fg(_AMBER)}{text}{_fg(_DIM)}{suffix}{_RESET}"
        )

    def _apply_scroll_region(self):
        cols, rows = self._size
        top = _TOP_ROWS + 1
        bottom = max(top, rows - _BOTTOM_ROWS)
        # Clear, set the region, park the cursor at its bottom.
        self._raw(f"\x1b[2J\x1b[{top};{bottom}r\x1b[{bottom};1H")

    def _render_loop(self):
        ticks = 0
        while not self._stop.is_set():
            try:
                ticks += 1
                # Terminal size is a syscall: poll once a second.
                if ticks % int(_FPS) == 0:
                    size = shutil.get_terminal_size((80, 24))
                    if tuple(size) != tuple(self._size):
                        with self.lock:
                            self._size = size
                            self._apply_scroll_region()
                self._tick_colour()
                with self.lock:
                    self._draw_bands()
                    if self._pending is not None and self._pending[1] is not None:
                        self._paint_pending()
            except Exception:
                # A render failure must never stop the listener; worst case the HUD goes static.
                self.last_render_error = traceback.format_exc()
            self._stop.wait(1.0 / _FPS)

    def _tick_colour(self):
        self._target = list(_STATES[self._effective_state()][0])
        for i in range(3):
            self._colour[i] += (self._target[i] - self._colour[i]) * _EASE
        self._level += (min(1.0, self._raw_level * 9.0) - self._level) * 0.35
        self._raw_level *= 0.82

    def _band_colour(self):
        """While recording, band brightness tracks live mic level; other states are steady."""
        base = [int(c) for c in self._colour]
        if self._effective_state() == RECORDING:
            scale = 0.45 + 0.55 * self._level
            return tuple(min(255, int(c * scale)) for c in base)
        return tuple(base)

    def _meter(self):
        if self._input_blocked_reason is not None:
            # No live level while input is ignored (it would read as "still listening"); flat
            # mid-dots differ from both a live meter and an empty one.
            return "·" * _METER_CELLS
        filled = self._level * _METER_CELLS
        out = []
        for i in range(_METER_CELLS):
            frac = max(0.0, min(1.0, filled - i))
            out.append(_METER_BLOCKS[int(frac * (len(_METER_BLOCKS) - 1))])
        return "".join(out)

    def _status_text(self, cols):
        label = _STATES[self._effective_state()][1]
        up = int(time.time() - self._started)
        uptime = f"{up // 3600:d}:{(up // 60) % 60:02d}:{up % 60:02d}"
        counts = "  ".join(f"·{v} {k}" for k, v in self._counters.items() if v)
        blocked = f"  {self._input_blocked_reason}" if self._input_blocked_reason else ""
        left = f" ◉ {label:<13} {self._meter()}{blocked} "
        timer = f"  ⏱ {self._timer_countdown}" if self._timer_countdown else ""
        right = f" up {uptime}{timer}   {counts} "
        pad = max(1, cols - len(left) - len(right))
        return f"{left}{' ' * pad}{right}"[:cols]

    def _draw_bands(self):
        cols, rows = self._size
        colour = self._band_colour()
        # Ink must stay readable on both the near-black standby band and the bright cyan.
        luma = 0.299 * colour[0] + 0.587 * colour[1] + 0.114 * colour[2]
        ink = (10, 4, 3) if luma > 140 else _GOLD
        band = f"{_bg(colour)}{' ' * cols}{_RESET}"
        status = f"{_bg(colour)}{_fg(ink)}{self._status_text(cols)}{_RESET}"
        # Autowrap (DECAWM) is off for this paint: the last band fills the bottom-right cell and
        # would scroll the display, desyncing DECSC/DECRC. DECSC/DECRC wrap the paint so the
        # cursor returns exactly where the content stream left it.
        self._raw(
            f"\x1b7\x1b[?25l\x1b[?7l"
            f"\x1b[1;1H{band}"
            f"\x1b[{rows - 2};1H{band}"
            f"\x1b[{rows - 1};1H{status}"
            f"\x1b[{rows};1H{band}"
            f"\x1b[?7h\x1b8\x1b[?25h"
        )

    # --- boot sequence ----------------------------------------------

    def banner(self):
        if not self.enabled:
            self._out().write("Booting up the ears, sir. One moment...\n")
            self._out().flush()
            return
        gold, cyan, dim = _fg(_GOLD), _fg(_CYAN), _fg(_DIM)
        with self.lock:
            self._raw(
                f"\n{self._gutter()}{gold}   ╭{'─' * 58}╮{_RESET}\n"
                f"{self._gutter()}{gold}   │   {cyan}J · A · R · V · I · S{gold}"
                f"        {dim}mark iii · local · offline{gold}   │{_RESET}\n"
                f"{self._gutter()}{gold}   ╰{'─' * 58}╯{_RESET}\n\n"
            )

    def boot_step(self, label, detail=""):
        """Context manager around a startup stage: prints the label, then a bar and the real elapsed time."""
        return _BootStep(self, label, detail)


class _BootStep:
    def __init__(self, hud, label, detail):
        self.hud = hud
        self.label = label
        self.detail = detail
        self.t0 = 0.0

    def __enter__(self):
        self.t0 = time.time()
        if self.hud.enabled:
            with self.hud.lock:
                self.hud._raw(
                    f"{self.hud._gutter()}{_fg(_DIM)}◇ {self.label:<22}"
                    f"{_fg(_DIM)}{'▱' * 10}  working{_RESET}"
                )
        return self

    def __exit__(self, exc_type, exc, tb):
        elapsed = time.time() - self.t0
        ok = exc_type is None
        if not self.hud.enabled:
            self.hud._out().write(f"  {self.label}: {'ok' if ok else 'FAILED'} ({elapsed:.1f}s) {self.detail}\n")
            self.hud._out().flush()
            return False
        colour = _GOLD if ok else _RED
        word = "online" if ok else "failed"
        with self.hud.lock:
            self.hud._raw(
                f"\r\x1b[2K{self.hud._gutter()}{_fg(_DIM)}◇ {_fg(_WHITE)}{self.label:<22}"
                f"{_fg(colour)}{'▰' * 10}  {word:<8}{_RESET}"
                f"{_fg(_DIM)}{elapsed:5.1f}s  {self.detail}{_RESET}\n"
            )
        return False


def _enable_vt():
    """Turns on VT processing (a plain conhost may lack it); False makes the HUD fall back to plain text."""
    if os.name != "nt":
        return True
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32
        handle = kernel32.GetStdHandle(-11)  # STD_OUTPUT_HANDLE
        mode = ctypes.c_uint32()
        if not kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            return False
        # ENABLE_VIRTUAL_TERMINAL_PROCESSING
        return bool(kernel32.SetConsoleMode(handle, mode.value | 0x0004))
    except Exception:
        return False


_hud = _Hud()

init = _hud.init
shutdown = _hud.shutdown
feed_level = _hud.feed_level
set_state = _hud.set_state
flash = _hud.flash
begin_flash = _hud.begin_flash
end_flash = _hud.end_flash
set_counters = _hud.set_counters
set_input_blocked = _hud.set_input_blocked
set_timer_countdown = _hud.set_timer_countdown
line = _hud.line
utterance = _hud.utterance
pending = _hud.pending
resolve = _hud.resolve
reply = _hud.reply
note = _hud.note
banner = _hud.banner
boot_step = _hud.boot_step


def last_render_error():
    return _hud.last_render_error


def set_debug(on):
    _hud.debug = bool(on)


def is_debug():
    return _hud.debug


def confidence_bar(score, cells=10):
    """A glanceable bar for a 0-1 score: gold >= 0.85, amber >= 0.60, red below."""
    filled = int(round(max(0.0, min(1.0, score)) * cells))
    bar = "▰" * filled + "▱" * (cells - filled)
    # Plain when the HUD is disabled: callers embed this string, so escapes would leak into logs.
    if not _hud.enabled:
        return bar
    colour = _GOLD if score >= 0.85 else (_AMBER if score >= 0.60 else _RED)
    return f"{_fg(colour)}{'▰' * filled}{_fg(_DIM)}{'▱' * (cells - filled)}{_RESET}"


if __name__ == "__main__":
    # Live preview without booting the stack: .venv\Scripts\python.exe hud.py
    import math
    import random

    init()
    banner()
    for stage, detail in (
        ("acoustic frontend", "silero vad · 16000Hz"),
        ("transcription core", "whisper small.en · int8"),
        ("intent lattice", ""),
        ("wake sentinel", '"hey jarvis" ≥ 0.50'),
    ):
        with boot_step(stage, detail):
            time.sleep(0.4)
    line("preview · ctrl-c to stop", "dim")

    demo = [
        (ARMED, "open chrome for me", "focus_or_launch_app", 0.95, "Already up on this desktop, sir."),
        (SESSION, "move to the previous window", "switch_desktop", 0.87, "Moving previous."),
        (SESSION, "run the ls command", None, 0.0, "I'm afraid I can't run commands, sir."),
        (SESSION, "okay close this terminal", "minimize_app", 0.62, "Out of your way, sir."),
    ]
    try:
        start = time.time()
        while True:
            for state, said, intent, score, answer in demo:
                set_state(state)
                for _ in range(14):
                    feed_level(0.02)
                    time.sleep(0.05)
                set_state(RECORDING)
                utterance(said)
                for i in range(26):
                    feed_level(abs(math.sin(i / 3.0)) * random.uniform(0.06, 0.16))
                    time.sleep(0.05)
                set_state(SESSION)
                if intent is None:
                    begin_flash(THINKING)
                    pending("consulting local model", spinner=True)
                    time.sleep(2.2)
                    end_flash()
                    resolve("none   local llm  2.2s")
                    reply(answer, ok=False)
                else:
                    resolve(f"{intent}   {score:.2f} {confidence_bar(score)}")
                    reply(answer)
                set_counters(cmds=int(time.time() - start) // 3, llm=1)
                time.sleep(0.8)
    except KeyboardInterrupt:
        shutdown()
