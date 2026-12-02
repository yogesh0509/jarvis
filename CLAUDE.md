# CLAUDE.md

Fully local/offline Windows voice assistant: wake word ("hey jarvis") or push-to-talk (Right Ctrl) -> local transcription -> intent resolution against a fixed allowlist of actions -> execution -> spoken reply. No cloud dependency in the runtime. Claude Code makes every change here; the owner does not read code or logs.

## Environment

- Native Windows Python, not WSL2 (mic, hotkeys, window management, autostart don't exist there).
- Always run `.venv/Scripts/python.exe` (forward slashes work in Bash and PowerShell). Bare `python` is the Microsoft Store stub.
- The real app process is the *base* interpreter `Python312\python.exe` that the venv launcher spawns; it owns port 47123, the mic and the models. Inspect that one.
- Model weights are not in the repo (`models/`, gitignored; fetch table in `README.md`). A missing model is an environment problem, not a code bug.
- Python's HTTPS is TLS-reset on this machine (antivirus). Never add runtime downloads (`huggingface_hub`, `fastembed` auto-fetch); every loader reads `models/<name>/` only.
- Install: `.venv/Scripts/python.exe -m pip install -r requirements.txt --only-binary=llama_cpp_python --extra-index-url https://abetlen.github.io/llama-cpp-python/whl/cpu`, then `-r requirements-dev.txt`.

## Commands

```
jarvis start | status | stats | pause | resume | quit [silent]
jarvis debug [on|off]     # terminal verbosity; jarvis aec [on|off]  # echo cancellation
.venv/Scripts/python.exe -m pytest [tests/test_x.py::test_name]    # ~30s; no audio device or window manager needed
.venv/Scripts/python.exe tools/hygiene.py                          # comment/doc budgets and cross-references
.venv/Scripts/python.exe -m ruff check .                           # undefined names, unused imports
.venv/Scripts/python.exe tools/_bench_llm.py                       # by hand after changing llm_intent's model/prompt/schema
.venv/Scripts/python.exe tools/_report.py                          # summary of logs/session.jsonl
.venv/Scripts/python.exe tools/logq.py --since 2h --kind outcome    # filtered event lines (--counts, --grep, HH:MM)
.venv/Scripts/python.exe seed_promotion.py                         # promote frequent LLM phrases (manual; restart after)
.venv/Scripts/python.exe hud.py                                    # HUD preview, no mic or models
```

## Workflow

1. Find the area in the index below and read its `docs/decisions/` file first. Its "Rejected — don't retry" lists are things already tried and failed.
2. Make the change plus a hermetic test.
3. Run the full pytest and `tools/hygiene.py` before finishing. Tests that need no hardware must stay mockable; see `.claude/rules/tests.md`.
4. If the *reason* behind a design changed, rewrite that decision file's section in place. Never append "update", "round two" or "correction" sections; `tools/hygiene.py` rejects them.
5. New or changed voice action: use the `add-voice-action` skill. Runtime misbehaviour: use the `diagnose` skill.
6. Commit only when asked: one logical change per commit, message giving what, why and the decision file touched. Pre-cleanup narrative history: `git show e95b89f:DECISIONS.md` (old single-file log).

## Rules for comments and docs (these override "match surrounding comment density")

- A comment states a constraint or non-obvious why, in at most 2-3 lines, and sits next to the code it protects. Add a `docs/decisions/<area>.md` pointer if evidence exists.
- No incident stories, tuning history, measurements, "used to be", or cross-file narration in code. Evidence goes in the decision file, rewritten in place.
- Editing a comment: edit it. Never leave the old and add a new one beside it.
- Prefer a test over a comment for anything that can be asserted (see `tests/test_registry_sync.py`).
- Docstrings: one-line summary plus the non-obvious contract; module docstrings end with `Decisions: docs/decisions/<x>.md`.
- Budgets are enforced by `tools/hygiene.py` (the PostToolUse hook runs it on every edit). Don't loosen a budget to pass a change.
- `main()` in `main.py` is one huge function of closures. Do not add closures to it; put new logic in module-level functions or other modules.
- Doc placement: why/rejected/open gaps -> `docs/decisions/`; pipeline/modules/threads -> `docs/architecture.md`; user-facing usage -> `USER_GUIDE.md`; setup -> `README.md`.

## Architecture in brief

```
mic -> echo_canceller (AEC3 vs loopback) -> openWakeWord -> Silero VAD -> faster-whisper small.en
    -> intent_matcher (embedding, fast) --no match--> llm_intent (local Qwen2.5, grammar-constrained)
    -> actions.ACTIONS dispatch -> tts (Piper)
```

Push-to-talk is a second entry into the same matcher -> LLM -> actions -> tts path, bypassing the wake-word/VAD session layer and echo cancellation (it keeps its own VAD gate before Whisper). Full module list, threads and locks: `docs/architecture.md`.

**Security boundary: `actions.ACTIONS`.** The matcher and the LLM only select a key into a fixed dict of plain Python functions; nothing derived from the transcript or the LLM is ever executed. Actions run fixed Python plus the registry's fixed `launch_command` strings (`shell=True`, so keep spoken input out of them). Every LLM field is re-validated in `llm_intent.validate_parsed` (the grammar is never the only layer). "Close" always means minimize; `restart_explorer` is the one action that closes windows. There is no confirmation step: add one before any action with real side effects (delete, send, close-without-save, disabling hardware or network/audio devices).

## Invariants that apply everywhere

- Fail closed for anything correctness-adjacent (virtual-desktop checks, output gate, AEC coverage): a redundant extra window is a fine worst case; silently doing the wrong thing is not.
- The listener thread must never die; background threads log via `threading.excepthook`.
- `logs/session.jsonl` is the source of truth for what happened (the HUD is only a view). `logs/*` is gitignored runtime state; inventory in `docs/decisions/observability.md`.
- `phrases.pick()` never repeats a variant back-to-back; `phrases.py` is the one file for wording.
- Audio rules (callbacks, streams, locks, output gate): `.claude/rules/audio.md`, loaded when you touch those files.

## Area index (read the file before changing that area)

| File in `docs/decisions/` | Covers / symptoms |
|---|---|
| `listening-sessions.md` | wake word does nothing, session open/idle close, VAD thresholds, onset debounce, near-miss and stuck-gate logs, pause/resume (`_set_enabled`), int16 clipping, false dispatches. `listener_loop` (closures inside `main()`) |
| `push-to-talk.md` | Right Ctrl hold threshold, pre-buffer, PTT stream, barge-in trigger. `on_press`, `_confirm_hotkey_hold` (closures inside `main()`) |
| `audio-reliability.md` | callbacks never raise, listener containment, NO MIC SIGNAL / deaf mic, stream lock race, queue draining |
| `system-output-aec.md` | music/video triggering commands or blocking wake, AEC, loopback, output gate (first check: `jarvis status`, `jarvis aec`). `echo_canceller.py`, `loopback.py`, `output_monitor.py` |
| `transcription.md` | Whisper accuracy AND decode latency (temperature fallback; a second cause of >30s replies), hotwords, mic level/clipping, hallucinated transcripts, the shadow pre-LLM gate (`transcript_gates.py`), fuzzy repair. `transcript` events |
| `intent-resolution.md` | embedding fast path, LLM fallback, seeds/thresholds, social intents, seed promotion, apps registry/discovery, registries that must stay in sync, false-positive guards (numbered desktop, questions: `_QUERY_SHAPED_ACTIONS`) |
| `places.md` | "open <repo>" / "open downloads" by name, adding a repo or folder, "open terminal" (WSL, never the HUD window), "play some music". `places.py`, `actions.play_music` |
| `llm-latency.md` | slow replies (also see `transcription.md`), LLM prompt/schema char budget, prewarm, persisted KV cache, deep-sleep unload, process priority. `llm_intent.py` |
| `screens-windows.md` | virtual desktops, monitors, "move this to my laptop screen" (`move_to_monitor`), describe screen, focus stealing, DPI. `monitors.py`, `virtual_desktop.py` |
| `window-context.md` | which window when several are open, title hints, cycle-on-repeat; also the interrogative guard ("sounded like a question"), move-vs-switch_desktop guard, Spotify/now_playing, deictic screen context. `window_context.py`, `app_titles.py` |
| `voice-replies.md` | TTS, barge-in, earcons, phrases, mic mute while speaking. `tts.py`, `phrases.py`, `earcons.py` |
| `hud.md` | terminal display, bands, theming, Windows Terminal profile, DECSTBM. `hud.py` |
| `system-actions.md` | volume, media keys, lock, restart Explorer, screenshots, timers, system status, allowlist/security detail |
| `feedback-outcome.md` | `actions.Outcome`, fail-closed postconditions, HUD/earcon/room-light truthfulness |
| `control-lifecycle.md` | `jarvisctl`, autostart, sleep/wake tasks, single-instance guard, boot briefing, environment quirks |
| `observability.md` | `logs/` files, rotation, per-stage timings, `tools/_report.py` |
| `hygiene.md` | the comment/docstring/doc budgets and hooks themselves |
