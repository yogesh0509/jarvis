# LLM latency, prompt size and the persisted KV cache
Code: llm_intent.prewarm, llm_intent._run_inference, llm_intent._build_messages, llm_intent.SYSTEM_PROMPT_TEMPLATE, llm_intent.LLM_APP_KEYS, llm_intent.KV_CACHE_PATH, llm_intent._slim_llama_state, llm_intent._prompt_template_fingerprint, llm_intent._load_kv_cache, llm_intent._save_kv_cache, llm_intent._lock, llm_intent.unload, llm_intent.validate_parsed, main._start_llm_prewarm, main.UNLOAD_LLM_ON_DEEP_SLEEP, main._unload_heavy_models, main.DEEP_SLEEP_IDLE_SECONDS, main._raise_process_priority, transcript_gates._looks_deictic, tools/_bench_llm.py
Tests: tests/test_main.py::test_process_priority_is_raised_to_above_normal_and_no_higher, tests/test_main.py::test_a_refused_priority_change_is_logged_not_raised, tests/test_llm_intent.py::test_system_prompt_template_stays_within_a_shrink_budget, tests/test_llm_intent.py::test_prompt_repo_example_is_not_a_real_user_repo_name_regression, tests/test_llm_intent.py::test_build_messages_merges_context_app_and_screen_context_into_one_message, tests/test_llm_intent.py::test_llm_app_keys_names_all_appear_in_the_prompt_text, tests/test_llm_prewarm.py::test_prewarm_loads_the_cache_instead_of_running_inference_when_one_exists, tests/test_llm_prewarm.py::test_load_kv_cache_rejects_a_stale_template_fingerprint, tests/test_llm_prewarm.py::test_prewarm_and_infer_are_mutually_exclusive, tests/test_llm_prewarm.py::test_unload_during_inflight_prewarm_does_not_crash, tests/test_llm_prewarm.py::test_prewarm_does_not_propagate_and_marks_failed

## What the ">30s" fallback actually was
**Decision:** Treat LLM latency as prompt prefill, not model loading. `Llama()` construction is ~1.5-1.8s; the first inference in a process pays prefill of the system prompt. `tools/_bench_llm.py` times the cold call separately from the warm average and reads token counts from the API `usage` field.
**Why:**
- Prefill measured ~48-55 tok/s (11th-gen 4c/8t laptop CPU, AVX2/FMA/F16C/OpenMP), i.e. ~20ms per prompt token. The original 1292-token prompt cost ~24-27s cold; warm calls reuse llama-cpp's KV-prefix cache and take ~4-5s.
- The old "~2.5-2.8s steady state" figure was wrong: the benchmark warmed up before timing, so it only ever measured warm-cache hits.
- Whisper decode latency (temperature-fallback loop) was a second, independent >30s source: see transcription.md.
**Rejected — don't retry:**
- Benchmarking with a warmup call before timing — hides the real cold cost.

## Keep the prompt small
**Decision:** `SYSTEM_PROMPT_TEMPLATE` is compact: only `LLM_APP_KEYS` (8 curated apps) in prose and grammar enum, one compact-JSON example per distinct behaviour (action, direction-only, free-text repo, "don't guess" decline, chat reply, Context pronoun, `no_match` abstain, plus one per newer action family), prose limited to what the grammar does not enforce. Test budget: `len(SYSTEM_PROMPT_TEMPLATE) < 4400` chars; currently ~4170.
**Why:**
- 1292 tokens (~4830 chars) -> ~750-800 tokens at the first shrink (~40% less; cold ~13-15s). Cuts were validated against `_bench_llm.py` with expected-action checks, which caught two first-draft regressions (missing `maximize_app` example; "not registered" decline needed tighter wording to emit `none`, not an app action with app `none`).
- Compact JSON (no spaces) shortened warm completions too: the model mirrors an example's formatting.
- Discovered apps in the enum cost ~190 tokens (~4s cold) and forced junk picks (see intent-resolution.md).
- Repo example is the fictional `payments_api`: when it was the user's real `bdk_wallet`, bare "bdk" or "for what" collapsed onto it and dispatched `focus_vscode_repo`. A test pins that "bdk" is absent.
- Budget history 3600 -> 4000 (cold cost is no longer paid per restart thanks to the KV cache) -> 4400 (timer/system_status/screenshot actions). "screenshot this window" with only a rule line made the model pick `snap_window`; one compact example fixed it, 6/6 on a held-out phrasing set. The model cannot use an option it was never shown.
- Chars are a proxy (~3.7 chars/token from the 4830-char/1292-token measurement), so the current prompt is plausibly ~1100 tokens (~22s cold without the cache; not re-measured).
- Latency is not the only ceiling: `Llama(n_ctx=2048)` in `_get_llm` must hold the system prompt, the Context message, user text and `max_tokens=220` of completion, so a budget far past ~2x the current size breaks inference outright.
- Adding a name to `_ACTION_NAMES` grows the prompt (~4166 of 4400 chars used) and changes the KV fingerprint, so the next boot pays a cold prefill (~20s) until prewarm rewrites `logs/llm_kv_cache.pkl`.
**Rejected — don't retry:**
- Raising the budget silently — decide it, and re-check warm decode cost, in the test comment.
- Putting real repo names or app names from this machine in examples — they become attractors.

## One call fills the reply; context is one optional message
**Decision:** The single grammar-constrained call also fills `reply` (spoken only, never dispatched; JSON string is free text under GBNF so this does not widen the allowlist). `_build_messages` is system prompt, then at most ONE optional second system message `Context: ...` (last app and/or focused-window description, always in that position), then the user text. Screen context is only included when `transcript_gates._looks_deictic` says the utterance needs it (~25 tokens, +0.51s median).
**Why:**
- A second LLM call for small talk would double latency on an already slow path.
- The KV prefix reused across calls is the first system message; a stable second-message position keeps prefix variety low, so prefixes stay warm. The date/time line is appended to the system prompt each call and a stale one is harmless.
- `_lock` serializes `infer()` and `prewarm()` and is deliberately not main's `_processing_lock`, which would stall push-to-talk transcription for the whole prewarm.

## Background prewarm and persisted KV cache
**Decision:** `llm_intent.prewarm()` runs on a daemon thread started by `main._start_llm_prewarm` ~2s after the listener starts (and again on wake and resume as a safety net). It first tries `_load_kv_cache` (`logs/llm_kv_cache.pkl`); on any failure (missing, corrupt, template fingerprint mismatch) it runs one real inference on "open chrome" and saves the state. A cache load sets `call_count` so `llm_cold` stays truthful. Saves write a temp file and replace it atomically; failures never raise.
**Why:**
- Measured on the real model in a fresh process: a 20.03s cold call became 2.46-2.83s (ordinary warm latency); the load itself is ~0.1-0.3s; correct both with the exact original date/time and one 47 minutes stale.
- Saved state is slimmed: `LlamaState.scores` (full-vocab logits, 151936 wide, one row per token) is zeroed; it alone was ~297MB vs ~25MB real KV payload (file ~25MB, not ~322MB), and `load_state()` and inference are unaffected.
- The template is hashed (not stored): a changed template is a bigger mismatch than a shifted date, and was not assumed safe. The fingerprint covers `SYSTEM_PROMPT_TEMPLATE` only: after changing the GGUF, `n_ctx`, llama-cpp-python, the grammar or how the first system message is composed, delete `logs/llm_kv_cache.pkl` by hand (or extend `_prompt_template_fingerprint`); a stale state from another model is not detected.
- `unload()` skips `_lock` on purpose: the deep-sleep path (`_unload_heavy_models`, only with `UNLOAD_LLM_ON_DEEP_SLEEP = True`) calls it under `_processing_lock`, and waiting out a prewarm there would stall it; the only live caller today, `_shutdown`, holds neither lock. An in-flight prewarm/infer finishes on its own Llama reference and can leave `_prewarm_state="warm"` / `_call_count>0` with no model loaded, so the next call reloads cold while `llm_cold` reads False. Harmless at shutdown; revisit before setting `UNLOAD_LLM_ON_DEEP_SLEEP = True`.
- Test/bench: `_start_llm_prewarm` has no off switch except `prewarm_state()` returning warming/warm, so any harness that runs `main()` must stub it (test_state_machine.py does) or it loads the real GGUF. `tools/_bench_llm.py` times only system prompt + user text: not `_build_messages`' Context layout, not the persisted cache.
- Import of `llama_cpp` stays lazy inside `_get_llm`, so boot time-to-armed is unaffected.
**Rejected — don't retry:**
- Persisting the raw `save_state()` pickle (~322MB per prewarm) — the scores array is dead weight.
- Less blocking instead of prewarming — shrinking the prompt reduces, but does not remove, the cold cost. (The spike script proving the cache has been removed; result recorded above.)

## Idle unload (deep sleep)
**Decision:** After `DEEP_SLEEP_IDLE_SECONDS` (30 min) with no wake word, session or push-to-talk, `_unload_heavy_models` drops Whisper (~500MB) and the matcher; wake word and mic keep running and "hey jarvis" or push-to-talk reloads them before transcribing. The LLM is kept loaded (`UNLOAD_LLM_ON_DEEP_SLEEP = False`) through deep sleep and pause/resume; shutdown always unloads it.
**Why:**
- It is a RAM optimization, not privacy. The owner accepts the reload on the first command after a break; the latency that matters is between commands while working.
- The reload is charged to the next command but missing from its `outcome.timings` (`_ensure_heavy_models_loaded` runs before the transcribe timer). 50 of 327 logged transcripts (2026-09-13..11-27) were the first after a reload; measured 2026-11-27 under memory pressure: Whisper load+warm 6-18s, matcher ~4.5s (with imports).
- `llama-cpp-python` mmaps the GGUF (`use_mmap=True`): weights are evictable file-backed pages, so residency is nearly free, while unloading forced the next command after every deep sleep or resume to pay the cold prefill (~13-27s) exactly when a real command was most likely.
**Rejected — don't retry:**
- Sweeping the LLM up with Whisper "for uniformity" — wrong trade as above (flip the flag only for a machine under real RAM pressure).
- Lengthening the idle timer (24 h, tried 2026-11-27) — the owner is fine with the first-command reload and wants in-session speed instead; idle gaps before reload-hit commands spread from 30 min to 24 h, so only a very long timer would help.
- Prompt-lookup speculative decoding (`LlamaPromptLookupDecoding`) for the JSON scaffolding: on llama-cpp-python 0.3.35 `eval` crashes broadcasting logits into the `scores` buffer unless `logits_all=True`, which allocates n_ctx x 151936 floats (~1.2GB) and computes full-vocab logits for every prefill token. Warm baseline on 2026-11-27: p50 3.9s, ~30 completion tokens, ~0.15s/token.

## Process priority under a busy desktop
**Decision:** `main._raise_process_priority` sets the whole Jarvis process to `ABOVE_NORMAL_PRIORITY_CLASS` right after the single-instance lock. A refusal logs `priority_raise_failed` and boot continues at normal priority.
**Why:**
- While the owner works the CPU sits near 100% (VS Code, Spotify, Edge WebView, explorer, Jarvis's own AEC during playback), and Whisper's and llama.cpp's 4 threads queue behind it. Measured 2026-12-01 under that real load, Whisper small.en on a 2s command, 12 alternating runs each: normal median 6.2s / p90 11.3s / max 12.9s; above-normal median 3.9s / p90 5.0s / max 5.1s. Same audio and model, so no accuracy change.
- Whole process, not a boost around each command: the listener (wake word, VAD end-of-speech, AEC) and Piper replies also lag under load, and the user is waiting on all of them.
- Not HIGH or REALTIME: those can starve input and system threads. Children don't inherit it (Windows passes only IDLE/BELOW_NORMAL to child processes), so apps Jarvis launches run at normal priority.
- Cost: a cold-cache LLM prefill or a deep-sleep reload also runs above normal, so the desktop can feel sluggish for those seconds.

## Open gaps
- Current cold prefill without a cache is an estimate (~22s); only the earlier 1292- and ~775-token figures were measured.
- Warm-call latency (~2.5-5s) grows with prompt length; revisit the 4400-char budget if warm calls feel slow.
