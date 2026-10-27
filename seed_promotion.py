"""
Promotes frequently seen LLM-fallback utterances into the fast embedding path. Manual only
(`python seed_promotion.py`): a bigger seed list adds startup embedding time, so nothing calls it
automatically. Only bounded-enum actions are logged (compound labels are a small fixed seed bucket);
free-text actions like focus_vscode_repo never are. A (text, label) pair needs PROMOTION_THRESHOLD
sightings, and load_learned_seeds drops any label compound_label() could not produce.

Decisions: docs/decisions/intent-resolution.md
"""

import json
import time
from collections import Counter
from pathlib import Path

from apps_registry import APPS

USAGE_LOG_PATH = Path(__file__).parent / "logs" / "llm_usage_log.jsonl"
LEARNED_SEEDS_PATH = Path(__file__).parent / "logs" / "learned_seeds.json"
PROMOTION_STATE_PATH = Path(__file__).parent / "logs" / "seed_promotion_state.json"

PROMOTION_INTERVAL_SECONDS = 24 * 60 * 60
PROMOTION_THRESHOLD = 3

# Exactly the labels compound_label() can produce; anything else in learned_seeds.json (a hand edit
# or bad promotion) is dropped, or the matcher would confidently resolve an undispatchable intent.
_VALID_LABELS = (
    {f"focus_or_launch_app:{app}" for app in APPS}
    | {f"minimize_app:{app}" for app in APPS}
    | {f"maximize_app:{app}" for app in APPS}
    | {"switch_desktop:next", "switch_desktop:previous"}
    | {"snap_window:left", "snap_window:right"}
)


def compound_label(action: str, app: str, direction: str) -> str | None:
    if action in ("focus_or_launch_app", "minimize_app", "maximize_app"):
        return f"{action}:{app}"
    if action in ("switch_desktop", "snap_window"):
        return f"{action}:{direction}"
    return None


def log_llm_resolution(text: str, parsed: dict) -> None:
    label = compound_label(parsed.get("action", ""), parsed.get("app", "none"), parsed.get("direction", "none"))
    if label is None:
        return
    entry = {"text": text.strip().lower(), "label": label, "ts": time.time()}
    USAGE_LOG_PATH.parent.mkdir(exist_ok=True)
    with open(USAGE_LOG_PATH, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry) + "\n")


def load_learned_seeds() -> dict[str, list[str]]:
    if not LEARNED_SEEDS_PATH.exists():
        return {}
    try:
        raw = json.loads(LEARNED_SEEDS_PATH.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}
    if not isinstance(raw, dict):
        return {}
    return {
        label: [s for s in seeds if isinstance(s, str)]
        for label, seeds in raw.items()
        if label in _VALID_LABELS and isinstance(seeds, list)
    }


def _load_state() -> dict:
    if not PROMOTION_STATE_PATH.exists():
        return {"last_run": 0}
    try:
        return json.loads(PROMOTION_STATE_PATH.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {"last_run": 0}


def _save_state(state: dict) -> None:
    PROMOTION_STATE_PATH.parent.mkdir(exist_ok=True)
    PROMOTION_STATE_PATH.write_text(json.dumps(state), encoding="utf-8")


def maybe_run_promotion(existing_seeds: dict[str, list[str]], force: bool = False) -> list[str]:
    """
    Run a promotion pass if 24h+ passed since the last one, or always with force=True (the only
    caller, `python seed_promotion.py`, passes it, so the gate is inert in practice).
    existing_seeds (static INTENTS) stops known phrases being promoted again. Returns descriptions
    of what got promoted.
    """
    state = _load_state()
    if not force and time.time() - state.get("last_run", 0) < PROMOTION_INTERVAL_SECONDS:
        return []

    if not USAGE_LOG_PATH.exists():
        _save_state({"last_run": time.time()})
        return []

    counts: Counter = Counter()
    with open(USAGE_LOG_PATH, "r", encoding="utf-8") as f:
        for line in f:
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            counts[(entry["text"], entry["label"])] += 1

    learned = load_learned_seeds()
    promoted = []
    for (text, label), count in counts.items():
        if count < PROMOTION_THRESHOLD:
            continue
        already_known = text in existing_seeds.get(label, []) or text in learned.get(label, [])
        if already_known:
            continue
        learned.setdefault(label, []).append(text)
        promoted.append(f'"{text}" -> {label} (seen {count} times)')

    if promoted:
        LEARNED_SEEDS_PATH.parent.mkdir(exist_ok=True)
        LEARNED_SEEDS_PATH.write_text(json.dumps(learned, indent=2), encoding="utf-8")

    _save_state({"last_run": time.time()})
    return promoted


if __name__ == "__main__":
    from intent_matcher import INTENTS

    print("Checking the LLM usage log for phrases to promote...")
    promoted = maybe_run_promotion(INTENTS, force=True)
    if promoted:
        print(f"Promoted {len(promoted)} phrase(s) into the fast path:")
        for line in promoted:
            print(f"  {line}")
        print("Restart Jarvis for these to take effect.")
    else:
        print("Nothing new to promote yet.")
