# Intent resolution: fast path, LLM fallback, allowlist
Code: intent_matcher.IntentMatcher, intent_matcher.MATCH_THRESHOLD, intent_matcher.INTENTS, local_embedder, llm_intent.infer, llm_intent.validate_parsed, llm_intent.LLM_APP_KEYS, llm_intent._ACTION_NAMES, llm_intent._NO_PARAM_ACTION_NAMES, llm_intent.SCHEMA, seed_promotion.PROMOTION_THRESHOLD, seed_promotion._VALID_LABELS, seed_promotion.load_learned_seeds, apps_registry.CURATED_APP_KEYS, apps_registry._CURATED_APPS, actions.ACTIONS, actions._NO_PARAM_ACTIONS, actions.dispatch_llm_action, actions.parse_fast_path_intent, actions.set_timer, actions.system_status, actions.open_snipping_tool, slots.parse_duration, timers.restore, transcript_gates._ACOUSTICALLY_GATED_SEEDS, transcript_gates._acoustic_reject_reason, transcript_gates._is_dangerous_interrogative_match, transcript_gates._NUMBER_WORDS
Tests: tests/test_registry_sync.py::test_llm_action_names_match_actions, tests/test_registry_sync.py::test_no_param_lists_match, tests/test_registry_sync.py::test_every_action_has_seeds_except_the_allowlist, tests/test_registry_sync.py::test_every_action_reaches_a_dispatch_branch, tests/test_llm_intent.py::test_declines_app_action_with_app_none, tests/test_llm_intent.py::test_no_match_forces_reply_empty_even_if_model_wrote_one, tests/test_llm_intent.py::test_llm_app_keys_matches_the_schema_enum, tests/test_seed_promotion.py::test_promotion_requires_threshold_not_just_one_sighting, tests/test_seed_promotion.py::test_load_learned_seeds_drops_labels_outside_the_allowlist, tests/test_intent_matcher.py::test_desktop_number_phrase_still_false_positives_on_next_desktop, tests/test_main.py::test_is_dangerous_interrogative_match_flags_side_effecting_actions, tests/test_state_machine.py::test_a_confident_thank_you_gets_a_reply, tests/test_state_machine.py::test_a_low_confidence_thank_you_is_rejected_silently, tests/test_state_machine.py::test_a_low_confidence_bye_does_not_close_a_real_session, tests/test_state_machine.py::test_the_gate_does_not_touch_an_ungated_fast_path_intent, tests/test_timers.py::test_restore_fires_an_overdue_timer_immediately, tests/test_actions.py::test_detect_status_topics_no_recognized_word_reports_all_three

## Fast path: embedding match
**Decision:** `IntentMatcher` embeds the transcript (`local_embedder`, ONNX `bge-small-en-v1.5`, CLS-pooled, L2-normalized) and takes the best cosine against seed phrases; `MATCH_THRESHOLD = 0.80`. Labels are bare (`volume_up`) or compound (`focus_or_launch_app:chrome`, `switch_desktop:next`); `actions.parse_fast_path_intent` turns them into the same dict the LLM produces so both paths go through `dispatch_llm_action`. Learned seeds from `logs/learned_seeds.json` are merged in at startup.
**Why:**
- Seed lists stay short (2-5 per action intent; only the meta intents `disable_listening` (11) and `start_dictation` (8) run longer, since they must catch many phrasings): the embedder already treats "open"/"bring up"/"switch to" as near-synonyms, and every seed is embedding work at every startup.
- New seeds are validated against the real embedder first (e.g. timer/system_status paraphrases score 0.87-0.99 vs <0.70 for unrelated intents).
- `maximize_app`, `count_app_windows` and `focus_vscode_repo` deliberately have no bare seeds (LLM-only until proven common); `restart_explorer` seeds collide with "restart my computer" (0.84-0.91) but the action itself declines unless the shell is named.
**Rejected — don't retry:**
- 6-12 seeds per intent — startup cost for no accuracy gain.

## Fast-path false-positive guards (in main)
**Decision:** The matcher itself still false-positives; `main` guards specific classes: numbered desktops ("switch to desktop 2"/"two" match `switch_desktop:next` at 0.87+, so any digit or spelled number one through ten (`_NUMBER_WORDS`) declines with an honest "next/previous only", on the LLM path too); interrogatives (`_is_dangerous_interrogative_match`: a question opener such as is/what/how on a fast-path match for a side-effecting action is discarded so the LLM gets it, and an LLM result that is still side-effecting is declined aloud; query-shaped actions are exempt (see window-context.md); "can/could/would" are NOT openers because they are seeded polite commands); "move this to the next desktop" (0.94 to `switch_desktop:next`; no move-across-desktops action exists) is declined on either path.
**Why:**
- Real collisions: "is chrome open" -> focus chrome 0.931, "is my computer locked" -> lock_workstation 0.870, "how many chrome windows..." -> focus chrome 0.803.
- Maintenance: a new question-answering (read-only) action MUST be added to `transcript_gates._QUERY_SHAPED_ACTIONS`, which is not registry-synced; otherwise it is declined with "sounded like a question". Details in window-context.md.
- Order in `main._handle_transcript` is load-bearing: acoustic social gate, disable/enable_listening, social replies, off-duty check (so these still work while paused), fast-path interrogative override, LLM, `start_dictation`, numbered-desktop/move declines, final interrogative decline. Guards act on the resolved action, so they cover both paths.

## LLM fallback
**Decision:** Reached when no seed clears 0.80, or when a >=0.80 match for a side-effecting action is discarded by the interrogative guard. `llm_intent.infer`: Qwen2.5-1.5B-Instruct Q4_K_M via `llama-cpp-python`, JSON-schema GBNF grammar (`SCHEMA`: action, app, direction, repo, reply). Outcomes: a real action, `none` (small talk, `reply` spoken) or `no_match` (abstain; `validate_parsed` force-empties `reply` so an abstain never becomes speech). Every field is re-validated against the real enums, and an action whose required parameter is `none` is treated as "didn't understand". `llama_cpp` import and weights are both lazy (importing at startup added several seconds).
**Why:**
- The grammar is never the only layer; the LLM only ever picks a key into `actions.ACTIONS`.
- Standalone benchmark was 16/17 on a paraphrase set before wiring in.
- `no_match` exists because constrained decoding otherwise forces a real action or chat reply even for transcription noise.
- The LLM sees only `LLM_APP_KEYS` (the 8 curated apps), not discovered ones: a forced enum pick turned a garbled "maximize obvious code" into `idle_python_3_12_64_bit`, and the full list cost ~190 prompt tokens. Discovered apps exist in `APPS` (window ranking, screen descriptions, `actions` checks) but are NOT voice-targetable: no seeds exist for them and the LLM enum is curated-only.
**Rejected — don't retry:**
- Letting an LLM generate shell/code and checking it is "read-only" — redirects, pipes and aliases disguise writes; a fixed action table is a strictly stronger boundary.
- Exposing discovered apps in the LLM enum — junk forced picks plus prefill cost.

## Allowlist, registry and keeping lists in sync
**Decision:** The security boundary is `actions.ACTIONS` plus `apps_registry`: 8 curated apps (chrome, discord, vscode, file_explorer, settings, local_disk_d, terminal, spotify) plus Start Menu discoveries (curated wins on collision). No confirmation step exists; "close" means minimize; the action set is non-destructive by construction. Window matching always checks the owning exe via psutil, never window class alone (Electron/CEF apps share `Chrome_WidgetWin_1`). `focus_vscode_repo` is free-text substring over `Code.exe` titles (safe: worst case wrong window); `switch_desktop` is next/previous only via synthetic Ctrl+Win+arrows.
**Why:**
- terminal and spotify are MSIX/UWP, invisible to the `.lnk`-only discovery scan, so they are curated by hand (Spotify launches via `start spotify:`).
- Keep `actions.ACTIONS`, `llm_intent._ACTION_NAMES`/`_NO_PARAM_ACTION_NAMES`, `actions._NO_PARAM_ACTIONS`, `intent_matcher.INTENTS` and `dispatch_llm_action` branches in sync; `tests/test_registry_sync.py` enforces it (`start_dictation` is the one meta intent in `llm_intent._ACTION_NAMES` but not `actions.ACTIONS`; `main` handles it and it has fast-path seeds; bare-seedless allowlist: count_app_windows, focus_vscode_repo, maximize_app). `llm_intent` does not import `actions` on purpose.
- `app_discovery` skip rules (each from a real first-pass failure): names containing `x86` (legacy 32-bit duplicates, e.g. "Windows PowerShell (x86)"); Start Menu folders `administrative tools`, `accessibility`, `system tools`, `startup` (first pass registered dfrgui, regedit, msconfig, narrator, osk and a dozen more nobody opens by name); shortcut names over 60 chars (a 90-char audio-driver utility name).
- `start_dictation` is in `llm_intent._ACTION_NAMES` although it is a meta intent main handles: without it a dictation phrasing the fast path missed reached the LLM with no notion of dictation and resolved to something unrelated.

**Rejected — don't retry:**
- `count_files_in_folder` ("how many files in this folder", read the focused Explorer path via `Shell.Application` COM) was removed from ACTIONS, the LLM schema/prompt and hotwords; an LLM-emitted old name fails enum validation. Do not re-add without a reason.

## Seed promotion
**Decision:** `main` logs each confident LLM resolution of a bounded-enum action (`seed_promotion.log_llm_resolution`, only when `confident`); `seed_promotion.py` run by hand promotes a (text, label) pair seen `PROMOTION_THRESHOLD = 3` times into `logs/learned_seeds.json`; restart to take effect. Only compound-label actions (focus/minimize/maximize app, `switch_desktop`, `snap_window`) are logged; free-text and no-parameter actions (volume_up, system_status) are never logged, so new paraphrases for them are added to `intent_matcher.INTENTS` by hand. `load_learned_seeds` drops any label `compound_label()` could not produce.
**Why:**
- Not automatic: a bigger seed list is startup embedding time on every launch, so the old once-per-24h startup check was removed. `maybe_run_promotion` still has a 24h gate, but its only caller (`python seed_promotion.py`) passes `force=True`, so it is inert in practice.
- Threshold alone was not enough: two near-duplicate hotword hallucinations sat one sighting below promotion, hence the label allowlist (defense in depth against bad or hand-edited files).

## Social intents and the acoustic gate
**Decision:** "thank you"/"thanks" (`social_thanks`), "okay"/"ok" (`social_ack`) and "bye"/"goodbye" (`disable_listening`) are fast-path seeds, but `transcript_gates._ACOUSTICALLY_GATED_SEEDS` (six strings, `closest_seed` checked right after the match) must also pass `_acoustic_reject_reason(quality)` (no_speech_prob, avg_logprob, compression ratio, clipping). A rejection is silent: no cue, no spoken reply, no resolve/status line (the raw "heard" line still prints; logged as `social_intent_rejected`).
**Why:**
- Five of the six gated phrases (all but "goodbye") are also in `_HALLUCINATION_DENYLIST` (textbook near-silence hallucinations, plus "thanks for watching"/"subscribe"); "goodbye" is gated anyway because it closes a session like "bye". The fast path has no acoustic gate because a 0.80 match is evidence something was said, but a hallucinated "thank you" matches as well as a real one; otherwise silence would answer "You're welcome, sir." or a hallucinated "bye" would close a real session.
- Gate runs before `disable_listening` handling on any path.
**Rejected — don't retry:**
- Calling the full `_should_reject_transcript` for this gate — its denylist check rejects five of the six gated phrases regardless of audio quality, so almost no social reply got through; use the acoustic-only helper.
- Extending the acoustic gate to the whole fast path without logged data — risks rejecting quiet legitimate commands.

## Timers, system status, snipping tool
**Decision:** Parameters for these come from the raw utterance (`hint_text`), not LLM schema fields (zero prompt tokens, identical on fast and LLM paths): `slots.parse_duration`/`extract_reminder_label` for timers, topic words (battery/memory/disk) for `system_status`.
**Why:**
- `timers.py`: one 1s polling thread; timers persist to memory.json and `timers.restore()` re-arms at boot, firing overdue ones immediately with an overdue prefix (survives the quit-on-sleep cycle). Firing goes through tts/earcons so it is mic-muted. A bare cancel removes the most recently set timer; a label matches by substring, else falls back to most recent.
- `system_status`: psutil; no topic word reports all three; missing battery is omitted, not guessed; always `ok`.
- `open_snipping_tool`: synthetic Win+Shift+S (region-select overlay), always `ok`; plain "take a screenshot" routes to `screenshot_full` instead.

## Open gaps
- The only enforced acoustic gate is the six-seed social gate; ambient noise that cosine-matches an ordinary seed still dispatches. The broader `_should_reject_transcript` gate ships off (`TRANSCRIPT_GATE_ENFORCED = False`, logs `transcript_would_reject`) and covers only the LLM-bound branch. Extend only from logged data.
- Discovered-only apps cannot be opened by voice; to add one, curate it in `apps_registry._CURATED_APPS`. Curated entries can carry `window_class`/`title_contains` to tell apart windows of one exe (explorer.exe folder windows vs desktop/taskbar); discovered entries have `window_class` None and match on exe name alone, which keeps distinct Electron apps apart.
