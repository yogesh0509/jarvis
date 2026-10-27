"""
Timers and reminders: set/cancel/list, with one polling thread driving a live HUD countdown.
Firing goes through tts.speak()/earcons.play(), which mic-mute themselves so the alarm isn't
transcribed as a command. Timers persist via memory.py; restore() re-arms them at boot (they must
survive the quit-on-sleep cycle) and fires an overdue one immediately. Leaf module: imports neither
main nor actions.

Decisions: docs/decisions/system-actions.md
"""

import threading
import time
import uuid

import earcons
import hud
import memory
import phrases
import slots
import tts

POLL_SECONDS = 1.0

_lock = threading.Lock()
_active: "list[dict]" = []  # in-memory mirror of memory.get("timers"), kept sorted by fires_at
_thread: "threading.Thread | None" = None
_stop = threading.Event()


def _sorted_by_fire_time(records: "list[dict]") -> "list[dict]":
    return sorted(records, key=lambda t: t["fires_at"])


def _persist_locked() -> None:
    """Caller must hold _lock. Writes the current _active list through to memory.json."""
    memory.update("timers", lambda _current: list(_active))


def set_timer(seconds: int, label: str = "") -> dict:
    """
    Schedule a timer `seconds` from now; returns {id, label, set_at, fires_at, duration_seconds}.
    label is "" for a plain timer or free text for a reminder ("... to stretch" -> "stretch").
    """
    now = time.time()
    record = {
        "id": uuid.uuid4().hex[:8],
        "label": label,
        "set_at": now,
        "fires_at": now + seconds,
        "duration_seconds": seconds,
    }
    with _lock:
        _active.append(record)
        _active[:] = _sorted_by_fire_time(_active)
        _persist_locked()
    _ensure_running()
    _push_countdown()
    return dict(record)


def cancel_most_recent(label: str = "") -> "dict | None":
    """
    Cancel a timer and return its record, or None if there was none. With a label: the most recently
    set timer whose label contains it (substring), else the most recent overall. A bare cancel takes
    the most recent one -- a sensible choice beats a clarifying question.
    """
    with _lock:
        if not _active:
            return None
        if label:
            matches = [t for t in _active if label.lower() in t["label"].lower()]
            candidates = matches or _active
        else:
            candidates = _active
        target = max(candidates, key=lambda t: t["set_at"])
        _active.remove(target)
        _persist_locked()
    _push_countdown()
    return dict(target)


def list_active() -> "list[dict]":
    """All currently active timers, soonest-to-fire first."""
    with _lock:
        return [dict(t) for t in _active]


def _fire_due_locked(now: float) -> "list[dict]":
    """Caller must hold _lock. Removes and returns every timer whose fires_at has passed."""
    due = [t for t in _active if t["fires_at"] <= now]
    for t in due:
        _active.remove(t)
    if due:
        _persist_locked()
    return due


def _speak_firing(record: dict, overdue: bool) -> None:
    label = record.get("label") or ""
    if label:
        text = phrases.pick("timer_done_labeled", label=label)
    else:
        text = phrases.pick("timer_done_unlabeled")
    if overdue:
        # Restored after its fire time passed: say so, so a late notification doesn't read as on-time.
        text = phrases.pick("timer_overdue_prefix") + " " + text
    earcons.play("timer_done")
    tts.speak(text)


def _push_countdown() -> None:
    """Push the countdown to the HUD every tick whether or not it changed (see hud.set_timer_countdown)."""
    with _lock:
        soonest = _active[0] if _active else None
        count = len(_active)
    if soonest is None:
        hud.set_timer_countdown(None)
        return
    remaining = max(0, round(soonest["fires_at"] - time.time()))
    text = slots.format_duration(remaining)
    if count > 1:
        text += f" (+{count - 1})"
    hud.set_timer_countdown(text)


def _poll_loop() -> None:
    while not _stop.is_set():
        now = time.time()
        with _lock:
            due = _fire_due_locked(now)
        for record in due:
            try:
                _speak_firing(record, overdue=False)
            except Exception:
                pass  # a firing must never take this thread down -- the next tick still has to run
        _push_countdown()
        _stop.wait(POLL_SECONDS)


def _ensure_running() -> None:
    global _thread
    if _thread is not None and _thread.is_alive():
        return
    _stop.clear()
    _thread = threading.Thread(target=_poll_loop, name="timers", daemon=True)
    _thread.start()


def restore() -> None:
    """
    Called once at boot: re-arm every timer memory.json still holds, so a quit-on-sleep/restart-on-wake
    cycle (scheduler/README.md) doesn't drop one. A timer already due fires immediately, marked overdue.
    """
    with _lock:
        _active[:] = _sorted_by_fire_time(memory.get("timers", []))
        due = _fire_due_locked(time.time())
    for record in due:
        try:
            _speak_firing(record, overdue=True)
        except Exception:
            pass
    if _active:
        _ensure_running()
    _push_countdown()


def stop() -> None:
    """For tests and a clean shutdown -- idempotent, safe to call even if never started."""
    _stop.set()
    if _thread is not None:
        _thread.join(timeout=2.0)
