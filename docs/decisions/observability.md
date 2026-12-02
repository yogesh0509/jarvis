# Observability: logs, timings, report tool
Code: main._log_event, main._rotate_session_log_if_needed, main._LOG_ROTATE_MAX_BYTES, main._LOG_ROTATE_CHECK_EVERY, main.SESSION_LOG_PATH, tools/logq.py, status_format._TIMED_STAGES, main.main._record_stat, main.main._record_timing, status_format._format_stats, tools/_report.py, seed_promotion.log_llm_resolution, llm_intent.KV_CACHE_PATH, memory.MEMORY_PATH
Tests: tests/test_main.py::test_rotate_backs_up_an_oversized_file_and_clears_the_original, tests/test_main.py::test_rotate_overwrites_a_previous_backup_generation, tests/test_main.py::test_log_event_rotates_automatically_once_the_size_threshold_is_crossed, tests/test_main.py::test_log_event_never_raises_even_if_rotation_itself_fails, tests/test_state_machine.py::test_record_stat_logs_the_current_utterance_timings, tests/test_state_machine.py::test_record_stat_logs_an_empty_timings_dict_when_nothing_was_timed, tests/test_report.py::test_flags_a_candidate_whose_text_repeatedly_resolved_to_the_same_action, tests/test_report.py::test_does_not_flag_a_one_off_resolution, tests/test_report.py::test_main_handles_an_empty_log_without_raising, tests/test_logq.py::test_log_paths_match_the_ones_main_writes

## Structured event log (logs/session.jsonl)
**Decision:** `_log_event(kind, **fields)` appends one JSON line per event, always, regardless of what the HUD or `jarvis debug` shows (the HUD is a view, the log is the source of truth). It is best-effort: any exception is swallowed so logging can never reach the listener thread. Rotation is single-generation and shares the write's try block, so a failed rename (Windows, another process holding the file open) also drops the triggering event and retries only on the next 50th call; the trail is not lossless: at >= 10MB (`_LOG_ROTATE_MAX_BYTES`) the file is renamed to `session.jsonl.1`, replacing any older backup; the size is stat'ed only every 50th call (`_LOG_ROTATE_CHECK_EVERY`).
**Why:**
- Measured real usage was about 160KB over 1370 events, so 10MB is generous headroom while still bounding a long-running install. (Live file ~1.7MB at last check, 10MB cap not close.)
- A stat() per line is wasted syscall overhead on a hot path (several lines per utterance; audio and control paths are latency-sensitive); every 50th call still catches growth promptly: a 10MB file is crossed only after thousands of events, so a 50-event lag is negligible.
- One backup, nothing older: it is a "what happened recently" trail, not an archive. `tools/_report.py` reads only the live file, so a rotation resets its sample.
**Rejected — don't retry:**
- Unbounded growth ("delete it whenever, nothing reads it back") — stopped being true once _report.py read it.
- Stat on every write — overhead for no benefit.

## Durable per-utterance timings
**Decision:** `state["current_timings"]` is reset once per utterance (right before `_transcribe`, where `begin_flash(THINKING)` lands), filled by `_record_timing(stage, seconds)` for the `_TIMED_STAGES` (transcribe, match, llm, action), and written by `_record_stat` into that utterance's `"outcome"` event as `timings`. The reset happens at each entry point (push-to-talk worker and session dispatch); a new path into `_handle_transcript` must reset it too or the previous utterance's timings leak into its `outcome`. The in-memory per-stage deque (maxlen 60) stays as the live view for `jarvis stats`.
**Why:**
- The deque dies at every restart; 40 `shutdown` records meant 40 discarded sessions of where-the-time-went data on a project that decides from logged data.
- Rolling window per stage, not a running mean: a mean hides the LLM fallback's worst case, which is an order of magnitude off its median.
**Rejected — don't retry:**
- Running mean for `jarvis stats` — hides the LLM tail.

## tools/_report.py
**Decision:** A hand-run reader over session.jsonl (same convention as `_bench_llm.py` and `seed_promotion.py`), not wired into jarvisctl. Sections: clipping vs confidence, transcript-gate would-reject vs real dispatch (what `TRANSCRIPT_GATE_ENFORCED`, currently False, waits on), `wake_triggered` scores vs `WAKE_THRESHOLD` (0.5, tuned without ever having a record of real trigger scores), `llm_seconds` split by `llm_cold`, time spent deaf to system output, and dispatch outcomes with timings. Every section degrades gracefully on fields missing from older log lines, which also means the log schema is a contract: it reads transcript(peak, avg_logprob, clipped_fraction), transcript_would_reject/transcript_rejected(reason, avg_logprob, text), resolved(text, parsed, via_llm, llm_seconds, llm_cold), wake_triggered(score, output_playing), output_playing_stopped(seconds, gated_seconds), aec_coverage(covering, reason), echo_onset_rejected(frames), outcome(status, timings). Renaming one in main.py silently empties a section, so edit `_report.py` and test_report.py with it.
**Why:**
- Not on the control socket because the client read timeout is 3s and this reads the whole log.
- The would-reject check counts a candidate as counter-evidence only if the same text resolved to the same action MORE THAN ONCE. A single `resolved` event only means "the LLM produced something": "oh" and "mobile key" each resolved once, which was the LLM hallucinating an action from noise, the exact failure the gate targets.
- Even repeat-resolution is not proof of intent: "bdk" repeated 3x to `focus_vscode_repo` was a historical false dispatch caused by a hotwords bias since removed. The tool says this rather than overclaiming; the final judgment is left to the reader.
**Rejected — don't retry:**
- "Text ever appeared in a successful resolved event" as counter-evidence — false positives on hallucinated one-offs.

## tools/logq.py
**Decision:** A fixed CLI for reading raw events (time window, kind, exclude, grep, `--counts`), used by the diagnose skill instead of ad-hoc `python -c` snippets. Reads `session.jsonl.1` then `session.jsonl`; caps output at the last 200 matches and prints how many it dropped.
**Why:**
- A multi-line inline script cannot be allowlisted, so every log look-up needed a permission prompt; a fixed tool path can be.
- The inline snippet ignored the rotated backup and truncated silently.
- It does not import `main` (fast start); `test_log_paths_match_the_ones_main_writes` keeps its paths in sync.

## Runtime files under logs/
**Decision:** logs/ is gitignored, per-machine, locally regenerable; deleting any of it only resets that feature's history.
**Why:** What each file is for (grep-verified):
- `session.jsonl` (+ `.1`): the event trail above (main.py).
- `llm_usage_log.jsonl`: seed-promotion candidates only (`seed_promotion.log_llm_resolution`, called under `if via_llm: if confident:`): a confident transcript whose action is focus_or_launch_app, minimize_app, maximize_app, switch_desktop or snap_window. Chat replies, no-match, other actions and low-confidence transcripts are never written. Not a complete LLM audit trail; for hallucinations or repeated bad dispatches use `resolved` events (`via_llm`) in session.jsonl.
- `learned_seeds.json`: phrases promoted to the fast path by `seed_promotion.py`, loaded by intent_matcher; absent until a promotion runs. Restart jarvis after promoting.
- `seed_promotion_state.json`: promotion bookkeeping.
- `llm_kv_cache.pkl` (~31MB): saved prefill KV state; loading it on a fresh process turned a 20.03s cold LLM call into 2.5-2.8s (llm_intent, invalidated when the prompt template changes).
- `memory.json`: shared locked key-value store (memory.py, atomic tmp+replace writes); keys timers, notes, preferences, last_layout. A missing or corrupt file means empty memory, never a crash.
- `aec_spike.jsonl`: appended by `tools/_spike_aec.py` runs, so results from different output devices can be compared.
- `jarvis.log`: only if stdout is None (a pythonw launch); not produced by the current wt.exe autostart.

## Open gaps
- `session.jsonl.1` is never read by the report; long histories need a manual merge.
- The deaf-time, wake-score and gate analyses are only as good as the log accumulated since each field was added.
