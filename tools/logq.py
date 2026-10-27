"""
Compact, filtered view of logs/session.jsonl (plus the rotated .1 backup) for diagnosing.

  logq.py                          last 30 minutes, all kinds
  logq.py --since 2h --kind transcript,resolved,outcome
  logq.py --since 09:15 --until 09:30 --grep chrome
  logq.py --since 1d --counts      events per kind instead of lines

--since/--until take 90s, 30m, 2h, 1d, HH:MM (local, most recent past occurrence) or "all".
Output keeps the last --last matches (default 200) and says how many it dropped.

Decisions: docs/decisions/observability.md
"""

import argparse
import json
import re
import sys
import time
from collections import Counter
from pathlib import Path

LOG_PATH = Path(__file__).resolve().parent.parent / "logs" / "session.jsonl"
BACKUP_PATH = LOG_PATH.parent / (LOG_PATH.name + ".1")

_UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400}


def parse_time(spec: str, now: float) -> "float | None":
    """Epoch seconds for a --since/--until spec; None means unbounded."""
    spec = spec.strip().lower()
    if spec == "all":
        return None
    m = re.fullmatch(r"(\d+(?:\.\d+)?)([smhd])", spec)
    if m:
        return now - float(m.group(1)) * _UNITS[m.group(2)]
    m = re.fullmatch(r"([01]?\d|2[0-3]):([0-5]\d)", spec)
    if m:
        lt = time.localtime(now)
        t = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, int(m.group(1)), int(m.group(2)), 0, 0, 0, -1))
        return t - 86400 if t > now else t
    raise ValueError(f"bad time spec {spec!r}: use 90s, 30m, 2h, 1d, HH:MM or all")


def load_events(paths: "list[Path]") -> "list[dict]":
    """Parsed events from each existing path in order; torn or blank lines are skipped."""
    events = []
    for path in paths:
        try:
            with open(path, encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    try:
                        event = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(event, dict) and isinstance(event.get("ts"), (int, float)):
                        events.append(event)
        except FileNotFoundError:
            continue
    return events


def select(events, since=None, until=None, kinds=(), exclude=(), grep=""):
    needle = grep.lower()
    out = []
    for e in events:
        if since is not None and e["ts"] < since:
            continue
        if until is not None and e["ts"] > until:
            continue
        kind = e.get("kind", "")
        if (kinds and kind not in kinds) or kind in exclude:
            continue
        if needle and needle not in json.dumps(e, ensure_ascii=False).lower():
            continue
        out.append(e)
    return out


def _round(value):
    if isinstance(value, float):
        return float(f"{value:.4g}")
    if isinstance(value, dict):
        return {k: _round(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_round(v) for v in value]
    return value


def format_event(e: dict, width: int) -> str:
    stamp = time.strftime("%H:%M:%S", time.localtime(e["ts"])) + f".{int(e['ts'] % 1 * 1000):03d}"
    parts = []
    for key, value in e.items():
        if key in ("ts", "kind"):
            continue
        text = value if isinstance(value, str) else json.dumps(_round(value), ensure_ascii=False)
        if width and len(text) > width:
            text = text[: width - 1] + "…"
        parts.append(f"{key}={text}")
    return f"{stamp} {e.get('kind', '?')} " + " ".join(parts)


def render(events, width=80, last=200, counts=False) -> "list[str]":
    if counts:
        tally = Counter(e.get("kind", "?") for e in events)
        return [f"{n:6d}  {kind}" for kind, n in tally.most_common()] + [f"{len(events):6d}  total"]
    lines = []
    if last and len(events) > last:
        lines.append(f"... {len(events) - last} earlier matches omitted (--last 0 for all)")
        events = events[-last:]
    day = None
    for e in events:
        this_day = time.strftime("%Y-%m-%d", time.localtime(e["ts"]))
        if this_day != day:
            lines.append(f"== {this_day} ==")
            day = this_day
        lines.append(format_event(e, width))
    if not events:
        lines.append("(no matching events)")
    return lines


def _csv(value: str) -> "set[str]":
    return {v.strip() for v in value.split(",") if v.strip()}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Filtered view of logs/session.jsonl")
    ap.add_argument("--since", default="30m")
    ap.add_argument("--until", default="all")
    ap.add_argument("--kind", default="", help="comma-separated kinds to keep")
    ap.add_argument("--exclude", default="", help="comma-separated kinds to drop")
    ap.add_argument("--grep", default="", help="case-insensitive substring of the event")
    ap.add_argument("--last", type=int, default=200, help="keep the last N matches; 0 = all")
    ap.add_argument("--width", type=int, default=80, help="truncate field values; 0 = never")
    ap.add_argument("--counts", action="store_true", help="events per kind instead of lines")
    ap.add_argument("--file", type=Path, help="read this file instead of the live log + backup")
    args = ap.parse_args(argv)

    now = time.time()
    try:
        since, until = parse_time(args.since, now), parse_time(args.until, now)
    except ValueError as exc:
        ap.error(str(exc))
    paths = [args.file] if args.file else [BACKUP_PATH, LOG_PATH]
    events = select(load_events(paths), since, until, _csv(args.kind), _csv(args.exclude), args.grep)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    print("\n".join(render(events, args.width, args.last, args.counts)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
