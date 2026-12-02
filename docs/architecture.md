# Architecture

Pipeline, security boundary, threads, and the complete module list. Why
anything is the way it is: `docs/decisions/<area>.md` (index in `CLAUDE.md`).

## Pipeline

```
mic --> echo_canceller.py (WebRTC AEC3, loopback.py reference; raw when silent)
      --> openWakeWord ("hey jarvis") --> Silero VAD (utterance segmentation)
      --> faster-whisper small.en (transcription)
      --> intent_matcher.py (fast embedding match)
            |-- confident match --> actions.py (dispatch)
            \-- no match --> llm_intent.py (local Qwen2.5, grammar-constrained)
                                --> actions.py (dispatch)
      --> tts.py (spoken reply)
```

Push-to-talk (Right Ctrl, held past `main.HOTKEY_HOLD_THRESHOLD_SECONDS`) is an independent entry into the same
matcher -> LLM -> actions -> tts path. It skips the wake-word/VAD session layer
and echo cancellation (raw mic): the override that works when everything else fails.

## Security boundary

`actions.ACTIONS` is a fixed dict of plain Python functions. The matcher and the
LLM only ever pick a *key*; nothing generates or runs code or shell commands.
Every LLM field is re-validated against real enums in `llm_intent.validate_parsed`
(the grammar is never the only layer). "Close" means minimize; `restart_explorer`
is the one action that closes windows. There is no confirmation step, so add one
before any action with real side effects (delete/send).
`apps_registry.py` (8 curated apps + Start Menu discovery + the folders in `places.py`) bounds app open/minimize.

## Threads and locks (main.py)

- Listener thread runs `listener_loop`; the main thread serves the control socket (127.0.0.1:47123).
- Two PortAudio callbacks (main stream, push-to-talk stream); callbacks never raise.
- `_stream_lock` guards the shared `stream` variable (listener watchdog vs control thread).
- `_processing_lock` (RLock) serializes model use (transcribe/LLM) against unload.
- Other threads: `llm-prewarm-*`, `pause-unload`, `resume-reload`, a `threading.Timer`
  per PTT press, a PTT worker per utterance, plus output_monitor, loopback, timers, hud, tts.
- `main()` is one large function of nested closures sharing one `state` dict. Tests reach
  them via the `live` fixture in `tests/test_state_machine.py`. Don't add closures to it.

## Modules

Root:
- `main.py` — orchestrator: audio streams, wake word, VAD, session state machine, control server, single-instance guard.
- `transcript_gates.py` — pure transcript checks: hallucination/low-confidence gate, interrogative/move/deictic guards, dictation stop phrases.
- `status_format.py` — pure formatting for `jarvis status` / `jarvis stats`.
- `actions.py` — every allowlisted action; the only dispatch target.
- `apps_registry.py` — curated apps table (chrome, discord, vscode, file_explorer, settings, local_disk_d, terminal, spotify).
- `app_discovery.py` — Start Menu scan that extends the registry; never overrides a curated entry.
- `places.py` — named VS Code repos and Explorer folders; exact name lookup that runs before the matcher.
- `intent_matcher.py` — fast path: bge-small embedding match, threshold 0.80.
- `local_embedder.py` — ONNX inference for bge-small-en-v1.5 from `models/`; no HF auto-download.
- `llm_intent.py` — fallback: Qwen2.5-1.5B via llama-cpp-python, grammar-constrained JSON; lazy load, prewarm, KV cache.
- `seed_promotion.py` — logs LLM-resolved phrases; promotes frequent ones into the fast path (manual run).
- `slots.py` — lexical slot parsing (amounts, durations, reminder labels) from the raw transcript.
- `timers.py` — timers/reminders: one polling thread, persisted via memory.py.
- `memory.py` — locked key-value store in `logs/memory.json` (timers, last layout, notes, preferences).
- `fuzzy_match.py` — difflib near-match scoring; used for window-title hint matching in actions.py (whole-transcript word repair was rejected).
- `monitors.py` — physical display identification (laptop vs external) and spoken-mention resolution.
- `window_context.py` — ranks same-app windows: title hint, monitor bias, recency, cycle-on-repeat.
- `app_titles.py` — per-app window-title cleanup for speech (pure string functions).
- `virtual_desktop.py` — IVirtualDesktopManager COM wrapper (thread-local; fail closed).
- `audio_endpoint.py` — IAudioEndpointVolume: exact speaker volume; read-only mic level.
- `vad.py` — Silero VAD wrapper (rebuffers to its native window; never share one instance across streams).
- `tts.py` — Piper TTS, mic-mute-while-speaking (counted), persistent output stream, barge-in.
- `earcons.py` — non-verbal cues synthesized at import; routed through tts mute accounting.
- `phrases.py` — all spoken/printed wording as variant pools; `pick()` never repeats back-to-back.
- `hud.py` — single locked terminal writer; pinned bands, live mic meter; `python hud.py` previews.
- `output_monitor.py` — is the default output playing anything (IAudioMeterInformation); feeds the output gate.
- `loopback.py` — WASAPI loopback capture of the default output; the AEC reference.
- `echo_canceller.py` — AEC3 in the capture callback; fail-closed `coverage()`; delay aligner; session echo floor.
- `jarvisctl.py` — control-socket client (status/stats/debug/aec/pause/resume/quit [silent]).
- `jarvis.cmd` — `jarvis <command>` wrapper; `start` launches `wt.exe -F -p Jarvis`.
- `launch.ps1` — runs `main.py`; after a sleep quit, waits and reruns it in the same window on wake.
- `conftest.py` — puts the project root on `sys.path` for tests.
- `scheduler/` — Task Scheduler XML + `register_tasks.ps1` + `restart_on_wake.ps1` (autostart, quit-on-sleep, restart-on-wake).

Hand-run tools (not imported by the live pipeline):
- `tools/_bench_llm.py` — LLM latency/accuracy benchmark; run after changing llm_intent's model/prompt/schema.
- `tools/_report.py` — reads `logs/session.jsonl`: transcript-gate data, wake scores, clipping.
- `tools/logq.py` — filtered, compact view of `logs/session.jsonl` (+ `.1`) by time window, kind and text; used by the diagnose skill.
- `tools/_spike_aec.py` — measures echo cancellation on the current output device.
- `tools/hygiene.py` — comment/docstring/doc budgets and cross-reference checks.
- `tools/hooks/post_edit.py` — Claude Code PostToolUse hook that runs hygiene on the edited file.

Other: `requirements.txt` (runtime pins), `requirements-dev.txt` (ruff on top of requirements.txt, which already pins pytest), `models/` (gitignored weights), `logs/` (gitignored runtime state; see `docs/decisions/observability.md`), `tests/` (hermetic: no audio device, window manager or COM; `test_intent_matcher` loads the real BGE model).
