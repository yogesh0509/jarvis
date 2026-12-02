---
name: diagnose
description: Diagnose Jarvis runtime misbehaviour (wake word not firing, wrong action, slow replies, no mic signal, false triggers) from logs/session.jsonl and jarvis status. Use when the user reports something that happened while running Jarvis.
---

# Diagnosing Jarvis from its logs

The user does not read logs; you do. `logs/session.jsonl` is the source of truth (one JSON object per line: `ts` epoch seconds from `time.time()`, `kind`, fields). Rotated at 10MB into `session.jsonl.1`.

1. If Jarvis is running: `jarvis status` and `jarvis stats` (control socket 127.0.0.1:47123).
2. Compact view of a time window with `tools/logq.py` (reads the live log and the `.1` backup, local times, says how many lines it dropped). Start with `--counts` to see what happened, then narrow:
```
.venv/Scripts/python.exe tools/logq.py --since 2h --counts
.venv/Scripts/python.exe tools/logq.py --since 09:15 --until 09:30 --kind transcript,resolved,outcome
.venv/Scripts/python.exe tools/logq.py --since 1d --grep chrome --exclude aec_stats,aec_coverage
```
`--since`/`--until`: `90s`, `30m`, `2h`, `1d`, `HH:MM` or `all`. `--last N` (default 200, 0 = all), `--width N` (default 80, 0 = never truncate).
3. Event kinds (multi-line calls included): `.venv/Scripts/python.exe -c "import re,glob;print(sorted({m for f in glob.glob('*.py') for m in re.findall(r'_log_event\(\s*\"([a-z_]+)\"',open(f,encoding='utf-8').read())}))"`. It misses `transcript_would_reject` and `transcript_rejected` (one conditional at the gate; rejected = enforced, which happens while system output plays). Summary of a longer stretch: `.venv/Scripts/python.exe tools/_report.py`.
4. `logs/llm_usage_log.jsonl` holds only LLM-resolved phrases that are seed-promotion candidates, not every LLM call; use `resolved`/`outcome` events for the rest.

| Symptom | Look at | Decision file |
|---|---|---|
| "hey jarvis" does nothing | `wake_near_miss`, `output_playing_started/stopped`, `output_gate_check_failed`, `listener_gate_stuck`, `input_silent` | listening-sessions, system-output-aec, audio-reliability |
| Music/video triggers commands | `aec_coverage`, `echo_onset_rejected`, `wake_triggered` | system-output-aec |
| NO MIC SIGNAL / deaf after resume | `input_silent`, `input_signal_returned`, `stream_recovery_failed`; restarting Jarvis does NOT clear it, follow the recovery steps in audio-reliability.md | audio-reliability |
| Wrong action / phantom command | `transcript` (confidence fields), `transcript_would_reject`, `resolved`, `outcome` | intent-resolution, transcription |
| Misheard while music plays | `transcript` with `output_playing_started` before it, `transcript_rejected`, `aec_stats.raw_dbfs` (music bleed into the mic) | transcription, system-output-aec |
| Slow replies | `resolved.llm_cold` / `llm_seconds`, `outcome.timings`, `jarvis status` LLM state, whether `SYSTEM_PROMPT_TEMPLATE` changed since `logs/llm_kv_cache.pkl` was written, Whisper decode time | llm-latency, transcription |
| Push-to-talk ignored | a hold under the threshold logs nothing; otherwise `hotkey_no_speech` (reason, peak, frames) | push-to-talk |
| Window/monitor action misses | the spoken reply text plus `outcome` | screens-windows, window-context |
| Not starting after sleep/logon | `single_instance_*`, `shutdown*`, Task Scheduler history | control-lifecycle |

Fix the cause, add a test, and update the relevant decision file in place if the reason changed.
