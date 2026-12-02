"""Pure module-level helpers of main.py (the rest lives in main()'s closures)."""

from collections import deque

import main
import status_format
import transcript_gates


def test_recognizes_exact_stop_phrases():
    for phrase in ("stop dictation", "end dictation", "finish dictation", "done dictating", "stop dictating"):
        assert transcript_gates._is_dictation_stop_phrase(phrase) is True


def test_is_case_insensitive_and_tolerates_trailing_punctuation():
    assert transcript_gates._is_dictation_stop_phrase("Stop Dictation") is True
    assert transcript_gates._is_dictation_stop_phrase("stop dictation.") is True
    assert transcript_gates._is_dictation_stop_phrase("stop dictation!") is True
    assert transcript_gates._is_dictation_stop_phrase("  stop dictation  ") is True


def test_ordinary_dictated_prose_is_not_a_stop_phrase():
    # Fixed phrase set, not fuzzy matching: similar dictated text must not end dictation.
    assert transcript_gates._is_dictation_stop_phrase("please stop and think about dictation policy") is False
    assert transcript_gates._is_dictation_stop_phrase("the meeting notes are done") is False
    assert transcript_gates._is_dictation_stop_phrase("") is False


def test_format_stats_with_no_data_yet():
    assert status_format._format_stats({"total": 0, "recent": deque()}) == "No utterances processed yet, sir."


def test_format_stats_reports_total_and_only_nonzero_categories():
    stats = {"total": 3, "fast_path": 2, "no_match": 1, "recent": deque()}
    output = status_format._format_stats(stats)
    assert "3 utterance(s) processed" in output
    assert "fast-path matches: 2" in output
    assert "no match at all: 1" in output
    # Categories with no entries shouldn't clutter the output with zeros.
    assert "LLM chat replies" not in output
    assert "dictated" not in output


def test_format_stats_includes_recent_entries_with_timestamp_and_note():
    stats = {
        "total": 1,
        "fast_path": 1,
        "recent": deque([{"ts": 0, "text": "open chrome", "category": "fast_path", "note": "focus_or_launch_app:chrome"}]),
    }
    output = status_format._format_stats(stats)
    assert '"open chrome" -> fast_path' in output
    assert "focus_or_launch_app:chrome" in output


def test_format_stats_omits_empty_note_parens():
    stats = {"total": 1, "meta": 1, "recent": deque([{"ts": 0, "text": "power down", "category": "meta", "note": ""}])}
    output = status_format._format_stats(stats)
    assert '"power down" -> meta' in output
    assert "()" not in output


# --- pre-LLM transcript gate (_should_reject_transcript) ---------------

_CLEAN_QUALITY = {"no_speech_prob": 0.02, "avg_logprob": -0.30, "compression_ratio": 1.30}


def test_should_reject_transcript_accepts_clean_confident_speech():
    assert transcript_gates._should_reject_transcript("open chrome", _CLEAN_QUALITY) is None


def test_should_reject_transcript_rejects_empty():
    assert transcript_gates._should_reject_transcript("", _CLEAN_QUALITY) == "empty"
    assert transcript_gates._should_reject_transcript("   ", _CLEAN_QUALITY) == "empty"
    # Punctuation-only normalizes to empty too.
    assert transcript_gates._should_reject_transcript("...", _CLEAN_QUALITY) == "empty"


def test_should_reject_transcript_rejects_high_no_speech_prob():
    quality = {**_CLEAN_QUALITY, "no_speech_prob": 0.75}
    assert transcript_gates._should_reject_transcript("some words here", quality) == "no_speech_prob"


def test_should_reject_transcript_rejects_low_avg_logprob():
    quality = {**_CLEAN_QUALITY, "avg_logprob": -1.4}
    assert transcript_gates._should_reject_transcript("some words here", quality) == "avg_logprob"


def test_should_reject_transcript_rejects_high_compression_ratio():
    quality = {**_CLEAN_QUALITY, "compression_ratio": 3.1}
    assert transcript_gates._should_reject_transcript("some words here", quality) == "compression_ratio"


def test_should_reject_transcript_rejects_clipped_audio():
    quality = {**_CLEAN_QUALITY, "clipped_fraction": 0.35}
    assert transcript_gates._should_reject_transcript("some words here", quality) == "clipped"


def test_should_reject_transcript_tolerates_a_few_clipped_samples():
    # A handful of saturated samples is not the flat-topped signature of real clipping.
    quality = {**_CLEAN_QUALITY, "clipped_fraction": 0.01}
    assert transcript_gates._should_reject_transcript("some words here", quality) is None


def test_should_reject_transcript_missing_clipped_fraction_defaults_clean():
    # Older quality dicts lack clipped_fraction; must default to not clipped.
    assert "clipped_fraction" not in _CLEAN_QUALITY
    assert transcript_gates._should_reject_transcript("some words here", _CLEAN_QUALITY) is None


def test_should_reject_transcript_denylist_is_exact_match_not_substring():
    # Exact match: a substring check would eat commands that start with a filler phrase.
    assert transcript_gates._should_reject_transcript("thank you", _CLEAN_QUALITY) == "denylist"
    assert transcript_gates._should_reject_transcript("Thank you.", _CLEAN_QUALITY) == "denylist"
    assert transcript_gates._should_reject_transcript("thank you, now open chrome", _CLEAN_QUALITY) is None


def test_should_reject_transcript_wake_word_echo():
    assert transcript_gates._should_reject_transcript("hey jarvis", _CLEAN_QUALITY) == "wake_echo"
    assert transcript_gates._should_reject_transcript("jarvis", _CLEAN_QUALITY) == "wake_echo"


def test_should_reject_transcript_never_rejects_legitimate_short_commands():
    # Must never make Jarvis deaf to its shortest fast-path commands when transcription is clean.
    for phrase in ("mute", "louder", "play", "pause", "lock", "next", "back", "power down"):
        assert transcript_gates._should_reject_transcript(phrase, _CLEAN_QUALITY) is None


def test_should_reject_transcript_catches_real_logged_hallucinations_when_acoustically_bad():
    # Real hallucinations that were dispatched; the acoustic signal is what catches them.
    bad_quality = {"no_speech_prob": 0.7, "avg_logprob": -1.3, "compression_ratio": 1.2}
    for phrase in ("or been grown for me", "hey job is", "follow down", "shu programming bitcoin bitshaka"):
        assert transcript_gates._should_reject_transcript(phrase, bad_quality) is not None


def test_normalize_transcript_lowercases_strips_punctuation_and_collapses_whitespace():
    assert transcript_gates._normalize_transcript("  Thank You!  ") == "thank you"
    assert transcript_gates._normalize_transcript("Hey Jarvis.") == "hey jarvis"


def test_gate_is_disabled_by_default():
    # Ships observe-only; pin the default so changing it is deliberate.
    assert transcript_gates.TRANSCRIPT_GATE_ENFORCED is False


def test_gate_is_enforced_only_while_system_output_plays():
    assert transcript_gates.gate_enforced(output_playing=True) is True
    assert transcript_gates.gate_enforced(output_playing=False) is False


def test_format_stats_includes_rejected_label_only_when_nonzero():
    stats = {"total": 1, "rejected": 1, "recent": deque([{"ts": 0, "text": "hey job is", "category": "rejected", "note": "avg_logprob"}])}
    output = status_format._format_stats(stats)
    assert "rejected as noise/misheard: 1" in output

    stats_without = {"total": 1, "fast_path": 1, "recent": deque()}
    assert "rejected" not in status_format._format_stats(stats_without)


# --- interrogative-question guard ---------------------------------------


def test_looks_interrogative_true_for_question_openers():
    for phrase in (
        "is chrome open", "is my computer locked", "are you there",
        "what's on my screen", "which desktop is this", "who is this",
        "where is my file explorer", "why is discord minimized",
        "how many chrome windows are open", "does chrome have windows open",
    ):
        assert transcript_gates._looks_interrogative(phrase) is True, phrase


def test_looks_interrogative_false_for_commands_including_polite_ones():
    # "can/could/would" are the matcher's seeded polite-request phrasing and must still dispatch.
    for phrase in (
        "open chrome", "minimize discord", "lock my computer", "mute",
        "can you open chrome for me", "can you minimize discord for me",
        "could you mute that", "would you lock my computer",
        "take dictation", "snap this window to the left",
    ):
        assert transcript_gates._looks_interrogative(phrase) is False, phrase


def test_is_dangerous_interrogative_match_excludes_query_shaped_actions():
    # Query-shaped actions answer questions; never decline them for being phrased as one.
    for action in ("describe_screen", "count_app_windows", "none", "no_match", "start_dictation"):
        assert transcript_gates._is_dangerous_interrogative_match(action, "what's on my screen") is False


def test_is_dangerous_interrogative_match_flags_side_effecting_actions():
    for action in ("focus_or_launch_app", "minimize_app", "maximize_app", "lock_workstation", "toggle_mute", "switch_desktop"):
        assert transcript_gates._is_dangerous_interrogative_match(action, "is chrome open") is True


def test_is_dangerous_interrogative_match_false_for_non_interrogative_text():
    assert transcript_gates._is_dangerous_interrogative_match("lock_workstation", "lock my computer") is False


# --- "move" vs switch_desktop guard --------------------------------------


def test_looks_like_a_move_request():
    assert transcript_gates._looks_like_a_move_request("move this to the next desktop") is True
    assert transcript_gates._looks_like_a_move_request("move this window to my laptop") is True
    assert transcript_gates._looks_like_a_move_request("go to the next desktop") is False
    assert transcript_gates._looks_like_a_move_request("switch to the previous desktop") is False


# --- deictic gate for LLM screen context ---------------------------------


def test_looks_deictic_true_for_genuine_deictic_commands():
    for phrase in (
        "minimize this", "move that to the other screen",
        "what's this page about", "close the window I'm looking at",
        "what's on the current screen",
    ):
        assert transcript_gates._looks_deictic(phrase) is True, phrase


def test_looks_deictic_false_for_ordinary_commands_that_reach_the_llm():
    # These actually reach the LLM fallback; the gate must add no cost to them.
    for phrase in (
        "open chrome", "minimize discord", "go to the next desktop",
        "how many chrome windows are open", "mute", "lock my computer",
        "take dictation for me",
    ):
        assert transcript_gates._looks_deictic(phrase) is False, phrase


# --- session log rotation ------------------------------------------


def test_rotate_leaves_a_small_file_alone(tmp_path, monkeypatch):
    log = tmp_path / "session.jsonl"
    log.write_text("small\n", encoding="utf-8")
    monkeypatch.setattr(main, "SESSION_LOG_PATH", log)
    monkeypatch.setattr(main, "SESSION_LOG_BACKUP_PATH", tmp_path / "session.jsonl.1")

    main._rotate_session_log_if_needed()

    assert log.read_text(encoding="utf-8") == "small\n"
    assert not (tmp_path / "session.jsonl.1").exists()


def test_rotate_backs_up_an_oversized_file_and_clears_the_original(tmp_path, monkeypatch):
    log = tmp_path / "session.jsonl"
    backup = tmp_path / "session.jsonl.1"
    log.write_bytes(b"x" * (main._LOG_ROTATE_MAX_BYTES + 1))
    monkeypatch.setattr(main, "SESSION_LOG_PATH", log)
    monkeypatch.setattr(main, "SESSION_LOG_BACKUP_PATH", backup)

    main._rotate_session_log_if_needed()

    assert backup.stat().st_size == main._LOG_ROTATE_MAX_BYTES + 1
    assert not log.exists()  # replace() moved it, not copied


def test_rotate_overwrites_a_previous_backup_generation(tmp_path, monkeypatch):
    """Single-generation rotation, by design."""
    log = tmp_path / "session.jsonl"
    backup = tmp_path / "session.jsonl.1"
    backup.write_text("old backup\n", encoding="utf-8")
    log.write_bytes(b"y" * (main._LOG_ROTATE_MAX_BYTES + 1))
    monkeypatch.setattr(main, "SESSION_LOG_PATH", log)
    monkeypatch.setattr(main, "SESSION_LOG_BACKUP_PATH", backup)

    main._rotate_session_log_if_needed()

    assert backup.read_bytes() != b"old backup\n"
    assert backup.stat().st_size == main._LOG_ROTATE_MAX_BYTES + 1


def test_rotate_on_a_missing_file_does_not_raise(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "SESSION_LOG_PATH", tmp_path / "does_not_exist.jsonl")
    monkeypatch.setattr(main, "SESSION_LOG_BACKUP_PATH", tmp_path / "does_not_exist.jsonl.1")
    main._rotate_session_log_if_needed()  # must not raise


def test_log_event_rotates_automatically_once_the_size_threshold_is_crossed(tmp_path, monkeypatch):
    log = tmp_path / "session.jsonl"
    backup = tmp_path / "session.jsonl.1"
    log.write_bytes(b"x" * (main._LOG_ROTATE_MAX_BYTES + 1))
    monkeypatch.setattr(main, "SESSION_LOG_PATH", log)
    monkeypatch.setattr(main, "SESSION_LOG_BACKUP_PATH", backup)
    monkeypatch.setattr(main, "_log_event_call_count", 0)

    for _ in range(main._LOG_ROTATE_CHECK_EVERY):
        main._log_event("boot")

    assert backup.exists(), "rotation never triggered within one check interval"
    # The event that crossed the check boundary landed in the fresh file.
    assert '"kind": "boot"' in log.read_text(encoding="utf-8")


def test_log_event_never_raises_even_if_rotation_itself_fails(monkeypatch):
    monkeypatch.setattr(main, "_rotate_session_log_if_needed", lambda: (_ for _ in ()).throw(OSError("disk full")))
    monkeypatch.setattr(main, "_log_event_call_count", main._LOG_ROTATE_CHECK_EVERY - 1)
    main._log_event("boot")  # must not raise -- logging must never take the listener down


class _FakeProcess:
    def __init__(self, fail=False):
        self.fail = fail
        self.requested = []

    def nice(self, value):
        if self.fail:
            raise PermissionError("denied")
        self.requested.append(value)


def test_process_priority_is_raised_to_above_normal_and_no_higher(monkeypatch):
    # HIGH or REALTIME could starve the desktop; NORMAL loses the speedup under a busy desktop.
    proc = _FakeProcess()
    monkeypatch.setattr(main.psutil, "Process", lambda: proc)
    main._raise_process_priority()
    assert proc.requested == [main.psutil.ABOVE_NORMAL_PRIORITY_CLASS]


def test_a_refused_priority_change_is_logged_not_raised(monkeypatch):
    events = []
    monkeypatch.setattr(main.psutil, "Process", lambda: _FakeProcess(fail=True))
    monkeypatch.setattr(main, "_log_event", lambda kind, **kw: events.append(kind))
    main._raise_process_priority()  # must not raise: boot continues at normal priority
    assert events == ["priority_raise_failed"]
