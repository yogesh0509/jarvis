"""A locked, persisted key-value store (logs/memory.json) for state that must survive a restart.

Timers fire from their own thread while a voice command mutates another key, so one in-memory copy
sits behind one lock and writes through on every mutation (read-modify-write by two callers would
lose a write). A missing or corrupt file means an empty memory, never a crash.
Decisions: docs/decisions/control-lifecycle.md
"""

import copy
import json
import threading
from pathlib import Path
from typing import Any, Callable

MEMORY_PATH = Path(__file__).parent / "logs" / "memory.json"

# Every key in use, so memory.get("timers") always returns a real (empty) value. Add new keys here.
_DEFAULTS = {
    "timers": [],
    "notes": [],
    "preferences": {},
    "last_layout": None,
}

_lock = threading.Lock()
_cache: "dict | None" = None  # loaded lazily; None means "not read from disk yet this process"


def _load_from_disk() -> dict:
    try:
        with open(MEMORY_PATH, encoding="utf-8") as fh:
            data = json.load(fh)
        if not isinstance(data, dict):
            return dict(_DEFAULTS)
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return dict(_DEFAULTS)
    # Merge over the defaults so a key added later is present in an older file.
    merged = dict(_DEFAULTS)
    merged.update(data)
    return merged


def _save_to_disk(data: dict) -> None:
    MEMORY_PATH.parent.mkdir(exist_ok=True)
    tmp_path = MEMORY_PATH.with_suffix(".json.tmp")
    with open(tmp_path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2, default=str)
    # Atomic replace: a crash mid-write leaves the old file, never a half-written one.
    tmp_path.replace(MEMORY_PATH)


def _ensure_loaded() -> None:
    global _cache
    if _cache is None:
        _cache = _load_from_disk()


def get(key: str, default: Any = None) -> Any:
    """A deep copy of the value for `key`; mutating it never reaches the cache (use update())."""
    with _lock:
        _ensure_loaded()
        value = _cache.get(key, default)
        return copy.deepcopy(value)


def update(key: str, mutator: Callable[[Any], Any]) -> Any:
    """Atomically applies `mutator(current)` to `key`, persists, and returns the new value.

    Use e.g. `memory.update("timers", lambda cur: cur + [t])`, never a get()-then-update() pair,
    which reopens the lost-write race.
    """
    with _lock:
        _ensure_loaded()
        current = _cache.get(key, _DEFAULTS.get(key))
        new_value = mutator(current)
        _cache[key] = new_value
        _save_to_disk(_cache)
        return copy.deepcopy(new_value)
