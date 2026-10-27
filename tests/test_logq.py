"""Tests for tools/logq.py, the filtered session-log viewer used by the diagnose skill."""

import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))

import logq
import main


def _write(path, lines):
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def test_log_paths_match_the_ones_main_writes():
    assert logq.LOG_PATH == main.SESSION_LOG_PATH.resolve()
    assert logq.BACKUP_PATH == main.SESSION_LOG_BACKUP_PATH.resolve()


def test_relative_specs_count_back_from_now():
    assert logq.parse_time("30m", 10_000.0) == 10_000.0 - 1800
    assert logq.parse_time("2h", 10_000.0) == 10_000.0 - 7200
    assert logq.parse_time("90s", 10_000.0) == 10_000.0 - 90
    assert logq.parse_time("all", 10_000.0) is None


def test_clock_spec_picks_the_most_recent_past_occurrence():
    now = time.mktime((2026, 10, 27, 9, 0, 0, 0, 0, -1))
    assert logq.parse_time("08:30", now) == now - 1800
    assert logq.parse_time("09:30", now) == now - 86400 + 1800


@pytest.mark.parametrize("spec", ["25:00", "12:75", "yesterday", "5x"])
def test_bad_specs_are_rejected(spec):
    with pytest.raises(ValueError):
        logq.parse_time(spec, 10_000.0)


def test_reads_backup_before_live_and_skips_torn_or_non_event_lines(tmp_path):
    backup = _write(tmp_path / "s.jsonl.1", ['{"ts": 1, "kind": "boot"}'])
    live = _write(tmp_path / "s.jsonl", ['{"ts": 2, "kind": "wake_triggered"}', "[1]", '{"no_ts": 1}', '{"ts": 3, "ki'])
    events = logq.load_events([backup, live, tmp_path / "missing.jsonl"])
    assert [e["kind"] for e in events] == ["boot", "wake_triggered"]


def test_select_filters_by_window_kind_exclude_and_grep():
    events = [
        {"ts": 1, "kind": "transcript", "text": "open Chrome"},
        {"ts": 2, "kind": "outcome", "text": "open chrome"},
        {"ts": 3, "kind": "aec_stats"},
        {"ts": 9, "kind": "transcript", "text": "volume up"},
    ]
    assert [e["ts"] for e in logq.select(events, since=2, until=8)] == [2, 3]
    assert [e["ts"] for e in logq.select(events, kinds={"transcript"})] == [1, 9]
    assert [e["ts"] for e in logq.select(events, exclude={"aec_stats"})] == [1, 2, 9]
    assert [e["ts"] for e in logq.select(events, grep="CHROME")] == [1, 2]


def test_render_reports_how_many_matches_the_cap_dropped():
    events = [{"ts": float(i), "kind": "k"} for i in range(5)]
    lines = logq.render(events, last=2)
    assert lines[0] == "... 3 earlier matches omitted (--last 0 for all)"
    assert sum(" k " in line or line.endswith(" k ") for line in lines) == 2


def test_render_truncates_long_values_and_rounds_floats():
    line = logq.format_event({"ts": 0.5, "kind": "t", "text": "x" * 50, "p": 0.123456789, "d": {"a": 1.23456}}, width=20)
    assert "text=" + "x" * 19 + "…" in line
    assert "p=0.1235" in line
    assert 'd={"a": 1.235}' in line


def test_counts_mode_tallies_kinds():
    events = [{"ts": 1, "kind": "a"}, {"ts": 2, "kind": "b"}, {"ts": 3, "kind": "a"}]
    assert logq.render(events, counts=True) == ["     2  a", "     1  b", "     3  total"]


def test_cli_on_an_empty_window_says_so(tmp_path, capsys):
    log = _write(tmp_path / "s.jsonl", ['{"ts": 1, "kind": "boot"}'])
    assert logq.main(["--file", str(log), "--since", "30m"]) == 0
    assert "(no matching events)" in capsys.readouterr().out
