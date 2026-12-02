---
name: add-voice-action
description: Checklist for adding or changing a voice action (a new key in actions.ACTIONS) so every list that must agree is updated. Use when the user asks Jarvis to learn a new command, or when renaming/removing an action.
---

# Adding a voice action

`tests/test_registry_sync.py` fails when the lists below disagree. Read `docs/decisions/intent-resolution.md`, `feedback-outcome.md` and `system-actions.md` first.

0. **Stop and ask the owner** if the action deletes, sends, closes without saving, disables hardware/network/audio devices, or needs the network. There is no confirmation step yet and the runtime is offline by design.
1. **`actions.py`**: write the function returning `Outcome(phrase, "ok"|"no_effect"|"failed")`; verify a postcondition before claiming success. Register it in `ACTIONS`.
2. **Calling convention (`actions.py`)**: add the key to `_NO_PARAM_ACTIONS` if it has no schema parameter. If it needs the raw utterance (`hint_text`), also add it to the text-hint tuple inside `dispatch_llm_action`; no test verifies that tuple, so add a `tests/test_actions.py` case asserting the utterance reaches the function. Parameterized actions get their own branch there and in `parse_fast_path_intent`.
3. **`llm_intent.py`**: add the key to `_ACTION_NAMES` (and `_NO_PARAM_ACTION_NAMES` if no parameter). Every name grows the rendered prompt (budget asserted in `tests/test_llm_intent.py`) and changes the KV-cache fingerprint, so the first command after the next restart is slow until prewarm rewrites `logs/llm_kv_cache.pkl`. Add a prompt rule only if the model confuses it with another action (see `docs/decisions/llm-latency.md`). An action that must stay hidden from the LLM skips this step and is listed in `FAST_PATH_ONLY` in `tests/test_registry_sync.py` (see `docs/decisions/places.md`).
4. **`intent_matcher.py`**: add `INTENTS[<key>]` seeds. Check collisions with the real embedder: near-miss phrasings that must NOT trigger it must score under `MATCH_THRESHOLD` (0.80): `IntentMatcher().match("phrase")` returns `.intent` and `.score`. Gate on a spoken keyword inside the action if near-misses are plausible (see `restart_explorer`).
5. **Question-shaped (read-only answer) actions**: if users will phrase it as a question ("what's my ..."), add the key to `transcript_gates._QUERY_SHAPED_ACTIONS` or it is declined as "sounded like a question"; add a case in `tests/test_main.py`. This set is not registry-synced.
6. **`phrases.py`**: add reply pools via `phrases.pick("key")` with literal keys; `tests/test_phrases.py` requires every pool to be used.
7. **`tools/_bench_llm.py`**: add 1-2 `(utterance, action)` cases; run it by hand if you touched the prompt.
8. **Tests**: hermetic cases in `tests/test_actions.py` (mock win32/psutil; no real windows) and a seed case in `tests/test_intent_matcher.py`.
9. **Docs**: add the phrase to `USER_GUIDE.md` "What you can say"; add or edit the relevant section of `docs/decisions/<area>.md` only for a non-obvious why. Don't hard-code action counts in prose.
10. Run `.venv/Scripts/python.exe -m pytest` and `.venv/Scripts/python.exe tools/hygiene.py`.
