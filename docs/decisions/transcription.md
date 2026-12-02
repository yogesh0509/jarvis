# Transcription accuracy
Code: main.main, main.VAD_SPEECH_THRESHOLD, main.SPEECH_ONSET_FRAMES, main.SILENCE_HANG_FRAMES, main._HIGH_INPUT_LEVEL_WARNING, main._CLIPPING_PEAK, transcript_gates._CLIP_SAMPLE_FLOOR, transcript_gates._REJECT_CLIP_FRACTION, transcript_gates._REJECT_AVG_LOGPROB, transcript_gates._should_reject_transcript, transcript_gates._acoustic_reject_reason, transcript_gates.TRANSCRIPT_GATE_ENFORCED, transcript_gates.gate_enforced, transcript_gates._HALLUCINATION_DENYLIST, audio_endpoint.get_input_volume, fuzzy_match.ngrams, actions._REPO_FUZZY_CUTOFF, actions._best_fuzzy_repo_match
Tests: tests/test_state_machine.py::test_hotwords_no_longer_carries_repo_name_hallucination_bait, tests/test_main.py::test_gate_is_disabled_by_default, tests/test_main.py::test_gate_is_enforced_only_while_system_output_plays, tests/test_state_machine.py::test_a_low_confidence_llm_bound_transcript_is_rejected_while_music_plays, tests/test_state_machine.py::test_the_same_transcript_still_reaches_the_llm_when_nothing_plays, tests/test_main.py::test_should_reject_transcript_denylist_is_exact_match_not_substring, tests/test_main.py::test_should_reject_transcript_never_rejects_legitimate_short_commands, tests/test_main.py::test_should_reject_transcript_rejects_clipped_audio, tests/test_actions.py::test_fuzzy_repo_match_finds_a_misheard_repo_name, tests/test_fuzzy_match.py::test_ngrams_extracts_relevant_substring_from_a_longer_title, tests/test_main.py::test_should_reject_transcript_missing_clipped_fraction_defaults_clean

## Whisper decode settings
**Decision:** `_transcribe` runs faster-whisper `small.en` with `beam_size=5`, `temperature=0.0` (a single beam-search pass, no temperature-fallback ladder), `without_timestamps=True`, `condition_on_previous_text=False`, `vad_filter=False`. Audio is peak-normalized with gain capped at 8x (`_MAX_NORMALIZE_GAIN`).
**Why:**
- The default temperature ladder (0.0..1.0) re-runs the whole beam search at every step when compression/logprob/no-speech thresholds trip: 3s of white noise took 42+s, vs ~2.2s for clean speech and ~2.5s with the single pass. This was a second, independent source of ">30s" latency.
- Uncapped `audio/peak` amplifies room noise (peak ~0.01, ~100x) to full scale and is what fed Whisper the input that tripped the ladder. Real speech rarely needs more than 3-4x.
- Nothing reads segment timestamps, so timestamp tokens were pure decode cost.
- `peak` and `clipped_fraction` are measured on the raw audio before the gain is applied; measuring after would make the 8x boost of quiet audio read as clipping and corrupt the "clipped" gate reason and `input_clipped` event.
- Transcription is the per-command latency floor: `outcome.timings.transcribe` p50 2.7s / p90 4.7s over 193 commands (2026-09-30..11-27), vs match ~0.13s and action ~0.06s. ~80% of it is the encoder, which faster-whisper always runs on a 30s padded window (`pad_or_trim` to 3000 frames) however short the command; decoding a 2s command is ~0.5-0.7s. Bench 2026-11-27 (Piper-synthesized commands, this machine under load): encode alone 3.0s of 3.75s.
**Rejected — don't retry:**
- `beam_size` 1 or 2 — no measurable speedup (the encoder dominates) and no accuracy gain.
- `cpu_threads=8` (hyperthreads) — same latency as 4.
- faster-whisper `chunk_length` — still padded to 30s, no speedup.
- A shorter encoder window via `model.generate` on 1000/600 frames (CTranslate2 accepts it): 10s window ~3.5x faster but "open chrome" -> "open crow"; 6s window loops ("volume up volume up") on 6/8. Whisper is trained only on 30s windows.

## Hotwords: common command vocabulary only
**Decision:** `TRANSCRIBE_HOTWORDS` holds app names, desktop-navigation words, window-action verbs and "how many windows". Never repo/project names. Push-to-talk audio is dropped before transcription unless some frame reaches `VAD_SPEECH_THRESHOLD`.
**Why:**
- "chrome" repeatedly decoded as "room"/"groom"/"comb" while the rest of the sentence was clean: a language-model prior against a domain word. `hotwords` counters it by putting the terms into the decoder prompt (faster-whisper appends the hotword tokens when no prefix is set), which is also why obscure hotwords come back from near-silence.
- Hotwords bias toward the words regardless of audio, so on near-silence Whisper emits fragments of them. Incident: a repo-name tail ("bdk wallet ... shu programming bitcoin bitshala") came back as literal transcripts from ambient audio, each burning an LLM call, and bare "bdk" dispatched three times `focus_vscode_repo` (repo `bdk_wallet`). Real repo names transcribe fine unprimed.
- The phrasing for the removed "how many files" action was also removed for the same reason.
**Rejected — don't retry:**
- Priming repo/project names via `hotwords` or `initial_prompt` — becomes a hallucination magnet on quiet audio.

## VAD and end-of-utterance timing
**Decision:** `VAD_SPEECH_THRESHOLD = 0.15`, with a 3-frame (0.24s) onset debounce (`SPEECH_ONSET_FRAMES`) doing most of the noise rejection; `SILENCE_HANG_FRAMES` = 0.4s.
**Why:**
- "Have to speak louder than normal" needed 0.5 -> 0.35 -> 0.2 -> 0.1; 0.1 worked for normal volume but triggered on background noise, so 0.15 as a middle ground.
- Hang started at 0.8s and felt laggy for one-sentence commands.
- Both are provisional. vad.py rebuffers to Silero's native 512-sample window now, which may have been the real cause of the noise false-positives; 0.15 may be more conservative than needed.

## Mic clipping: detect and warn, never auto-fix
**Decision:** At boot `main` reads the capture endpoint level read-only (`audio_endpoint.get_input_volume`) and warns if >= `_HIGH_INPUT_LEVEL_WARNING` (0.85). Each utterance logs `clipped_fraction` (fraction of samples >= `_CLIP_SAMPLE_FLOOR` 0.995, measured before normalization). Peak >= `_CLIPPING_PEAK` (0.99) only emits an informational `input_clipped` event. `clipped_fraction >= _REJECT_CLIP_FRACTION` (0.10) is a "clipped" reason in the shadow-only transcript gate.
**Why:**
- Diagnosed from real sessions: this machine's capture endpoint read 1.0 and a distinct class of mishearings ("hey jobis"/"jobbers"/"jawless", "post 45") had peak pinned at 1.0 with Whisper confident (avg_logprob -0.55 to -1.2) and still wrong. This is a different class from near-silence hallucination (peak <0.15).
- 0.85 is a provisional bar: a sanely configured mic never reads this high. 0.10 is a reasoned guess with no saved raw audio to validate against.
- The module never writes the mic level: it may be tuned for a call or recording this process knows nothing about, and silently changing a system setting is what `actions.ACTIONS` exists to prevent. Software cannot fix clipping after the fact; only the physical level can.

## Pre-LLM transcript gate (enforced only while system output plays)
**Decision:** `_should_reject_transcript(text, quality)` returns a reason (empty, no_speech_prob, avg_logprob, compression_ratio, clipped, denylist, wake_echo) or None. It gates only the LLM-bound branch, never the fast path (a >=0.80 embedding match is its own evidence). `gate_enforced(output_playing)`: while `state["output_was_playing"]` a rejection is acted on (`transcript_rejected` with `output_playing`; push-to-talk hears the decline earcon, a session nothing); otherwise `TRANSCRIPT_GATE_ENFORCED = False` keeps it shadow-only (`transcript_would_reject`).
**Why:**
- At the time every logged LLM-fallback resolution was a hallucinated transcript that still burned a full LLM call and dispatched ("or been grown for me" -> minimize chrome, "hey job is" -> open chrome); nine consecutive such entries, and two near-duplicates were one sighting from being promoted into a permanent fast-path seed. Text heuristics catch few; the acoustic signal (per-segment worst-case `no_speech_prob`, `avg_logprob`, `compression_ratio`) catches most.
- Reported: "when a song is playing Jarvis isn't good at understanding me". Log 2026-09-23..11-27: 107 transcripts made while output played, 90 of them push-to-talk (raw mic, no AEC); 61 of those 90 fail the acoustic checks vs 15 of 74 push-to-talk transcripts with nothing playing. Quality tracked music bleed into the mic (`aec_stats` raw ~-45..-60 dBFS around the bad ones, ~-96 with headphones or quiet playback, where "open terminal"/"stop music" came out clean). Of ~55 LLM-bound would-rejects during playback, ~50 were lyrics or mangled commands answered with nonsense ("people are happy to your whole squad" -> "I don't have a squad, sir") or dispatched (`snap_window` x3, `focus_or_launch_app` x2, `count_app_windows` x2); ~3 resolved plausibly ("what is there on my machine", -1.09 -> describe_screen). Each also held the listener for an LLM call plus a reply, so the user's next words were drained unheard.
- Outside playback the overlap remains ("how many windows do you have?" -1.43 is a real query), so the global switch stays off.
- True values: `_REJECT_NO_SPEECH_PROB` 0.6, `_REJECT_AVG_LOGPROB` -1.0, `_REJECT_COMPRESSION_RATIO` 2.4 (faster-whisper's own failure thresholds). `LOW_CONFIDENCE_*` (seed-promotion's `confident` flag in `_transcribe`) are currently the SAME values, 0.6 / -1.0. The gate differs from `confident` only by also checking compression ratio, clipping, empty, denylist and wake echo, and its boundaries are inclusive (`>=` / `<=`) where `confident` uses strict `<` / `>`. They are separate constants so they can diverge.
- Quality-dict defaults are load-bearing: `_transcribe` defaults to no_speech_prob=1.0 / avg_logprob=-999 for zero segments (so they reject); the gate's `.get` defaults treat missing keys as clean (pinned by `test_should_reject_transcript_missing_clipped_fraction_defaults_clean`).
- Left OFF deliberately: a legitimately dispatched command ("how many files") scored avg_logprob as low as -2.11, inside the noise range ("bdk" -1.83/-2.58). No single global threshold separated them at that sample size.
- No minimum-word-count rule: "mute", "play", "lock" are legitimate one-word commands. Denylist match is exact on the whole normalized transcript, never substring ("thank you, now open chrome" must pass).
- `_acoustic_reject_reason` is the acoustic-only subset, split out for the social-intent gate (see intent-resolution.md). That subset IS enforced, independent of `TRANSCRIPT_GATE_ENFORCED`, and does touch the fast path: a match on one of the six `_ACOUSTICALLY_GATED_SEEDS` (thank you/thanks/okay/ok/bye/goodbye) is rejected as `social_intent_rejected`. Editing `_REJECT_*` or the clip check changes live behavior for those, not just logging.
**Rejected — don't retry:**
- Enforcing a single global avg_logprob threshold on current data — overlaps real commands.
- Word-count floors or substring denylists — make short commands deaf / eat compound commands.

## Repairing mishearings after the fact
**Decision:** No whole-transcript word repair. Only `actions.focus_vscode_repo` fuzzy-matches (`actions._best_fuzzy_repo_match`: `fuzzy_match.ngrams` of each open window title, each scored inline with `difflib.SequenceMatcher` ratio; `fuzzy_match.best_match` is not on this path), after the exact substring check fails and only against titles of VS Code windows actually open, at `_REPO_FUZZY_CUTOFF = 0.72` (looser than `best_match`'s 0.80 default).
**Why:**
- The candidate set is a handful of real windows; worst case is focusing another real open repo. Verified on live windows: a simulated "big wallet" resolved to "bdk wallet"; three unrelated phrases ("thank you very much" etc.) matched nothing.
**Rejected — don't retry:**
- Whole-transcript fuzzy correction against a command vocabulary (e.g. "bng up chrome" -> "bring up"). Vocabulary was derived from real `INTENTS` seed words. Tested on real English: at the cutoff catching bng/bring (0.75), ordinary words score higher against unrelated vocabulary: love/move 0.75, star/start 0.89, sleepy/sleep 0.91, man/many 0.86. No threshold separates them; per-word edit distance lacks context.

## Open gaps
- Global `TRANSCRIPT_GATE_ENFORCED`: re-collected after "how many files" went; quiet-room would-rejects are still mostly noise but include real queries (above). Decide from `tools/_report.py` section 2.
- Over music the fast path is still ungated: low-confidence matches dispatch ("digital desktop" -2.24 -> switch_desktop, "open open" -2.42). And the gate only stops wrong answers; it makes no real command easier to hear (see system-output-aec.md open gaps: ducking).
- VAD threshold, 0.85 level warning and 0.10 clip fraction are unvalidated first guesses.
- The boot level check reads only the software slider, not a driver's separate hardware "Boost"; `audio_endpoint.get_input_volume` is COM-bound with no automated test (read-only by construction).
