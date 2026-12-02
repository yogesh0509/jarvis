# Listening: wake-word sessions and the listener state machine
Code: main.listener_loop, main._set_enabled, main._drain_audio_queue, main._handle_transcript, main._acquire_single_instance_lock, main.SPEECH_ONSET_FRAMES, main.PRE_BUFFER_FRAMES, main.SESSION_IDLE_TIMEOUT_FRAMES, main.WAKE_NEAR_MISS_FLOOR, main.LISTENER_GATE_STUCK_SECONDS, main.VAD_SPEECH_THRESHOLD, main.TRANSCRIBE_HOTWORDS, transcript_gates.TRANSCRIPT_GATE_ENFORCED, transcript_gates._should_reject_transcript, vad.SileroVAD, vad.speech_prob, earcons.play, jarvisctl
Tests: tests/test_state_machine.py::test_int16_conversion_saturates_instead_of_wrapping, tests/test_state_machine.py::test_near_miss_band_sits_below_the_wake_threshold, tests/test_state_machine.py::test_gate_stuck_threshold_outlasts_an_ordinary_spoken_reply, tests/test_state_machine.py::test_paused_implies_wake_mode_however_it_was_entered, tests/test_state_machine.py::test_wake_mode_implies_dictation_is_off, tests/test_state_machine.py::test_resume_comes_back_wake_armed_not_mid_conversation, tests/test_state_machine.py::test_pause_shuts_the_mic_even_while_the_processing_lock_is_held, tests/test_state_machine.py::test_drain_empties_the_queue_and_reports_how_much_it_dropped, tests/test_state_machine.py::test_pause_and_resume_both_drop_whatever_was_captured_meanwhile, tests/test_state_machine.py::test_hotwords_no_longer_carries_repo_name_hallucination_bait, tests/test_vad.py::test_white_noise_false_positive_rate_stays_low, tests/test_jarvisctl.py::test_quit_succeeds_when_the_server_closes_before_announcing, tests/test_main.py::test_should_reject_transcript_wake_word_echo

## Wake-word session model
**Decision:** Say "hey jarvis" once to open a session; each following command is VAD-segmented until a stop phrase closes it or `SESSION_IDLE_TIMEOUT_FRAMES` (4 min of silence) auto-closes it. Idle close is spoken (`session_timeout` phrase) and logged as `session_idle_closed`. The runtime is `main.listener_loop`, modes `wake` / `session_listening` / `session_recording`; push-to-talk is independent (see push-to-talk.md). Wake word is openWakeWord `hey_jarvis` (`WAKE_THRESHOLD` 0.5); end-of-utterance is Silero VAD (`vad.py`).
**Why:**
- Pure push-to-talk was tried first: a physical hold per command got old fast. Pure always-on risks any room speech being *executed*, not just transcribed. A session is the middle ground.
- openWakeWord's score crosses threshold a beat after "hey jarvis" ends, so speech right on its heels was clipped ("open chrome for me" -> "or been grown for me"). A short spoken cue (`session_open` phrase) plays the instant the session opens; the listener drops frames while Jarvis speaks (`is_speaking()`), so anything said during the cue is discarded, not deferred; the cue's value is an unambiguous "now" to start speaking after.
**Rejected — don't retry:**
- Pure always-on listening -- false-trigger/execute risk.
- A *blocking* wake earcon: it needs `tts._playback_lock`, shared with every speak()/earcon; the boot announcement held it, and the listener (the only thread that consumes `audio_q` in normal operation and runs the wake/session mode machine) froze with the HUD stuck on ARMED. Current code (main.py wake branch) sets the HUD to SESSION first, then calls `earcons.play("wake")` fire-and-forget (`state["mode"]` flips a few lines later, after `_ensure_heavy_models_loaded()`); ordering before "Yes, sir?" is no longer guaranteed but holds in practice (a canned ~115ms clip races a phrase that must first be synthesized).

## Speech onset, pre-buffer and VAD threshold
**Decision:** Session speech onset needs `SPEECH_ONSET_FRAMES` = 3 consecutive VAD-positive frames (0.24s); a rolling `PRE_BUFFER_FRAMES` (0.3s) pre-buffer supplies the utterance head. `VAD_SPEECH_THRESHOLD` = 0.15. `vad.SileroVAD.speech_prob` rebuffers any chunk size into Silero's native 512-sample windows and returns the mean over completed windows.
**Why:**
- One frame over threshold is weak evidence; the pre-buffer means the debounce costs no real audio, it only drops onsets that don't sustain. That holds only while `PRE_BUFFER_FRAMES` (4 frames) >= `SPEECH_ONSET_FRAMES` (3): the pre-buffer already contains the onset frames, so raising the onset count past it clips every utterance head (real lead-in is 1 frame).
- Onset and end-of-utterance go through `_is_session_speech`, not a bare `prob >= VAD_SPEECH_THRESHOLD`: a frame at or below `INPUT_SILENCE_FLOOR` is never speech, and while output plays it must also clear the AEC echo floor (fails closed). Don't replace it with a raw compare (see system-output-aec.md).
- Threshold history 0.5 -> 0.35 -> 0.2 -> 0.1 -> 0.15: 0.1 caught normal speech but over-triggered on room noise/chatter, so it was nudged back up.
- Likely root cause of that whole history: main fed Silero 1280-sample chunks (openWakeWord's size) vs its trained 512 window. Measured: fixed-amplitude white noise flagged in ~8% of 1280-sample calls at 0.15 vs ~2% at 512 or 1536 (not monotonic in size, 1280 just lands badly). The rebuffer fixed it (`test_white_noise_false_positive_rate_stays_low` uses a 5% ceiling).
- UNCONFIRMED: the original trigger, an isolated "bdk"/"boom" transcribed from a quiet room, was *assumed* to be fan noise but never confirmed.
**Rejected — don't retry:**
- Feeding VAD native 1280 chunks -- skews its probabilities (above).
- Re-lowering the threshold to compensate for bad VAD input -- that is what produced the history.

## Wake near-miss and stuck-gate diagnostics
**Decision:** The wake branch logs `wake_near_miss` as a high-water score per `WAKE_NEAR_MISS_WINDOW_SECONDS` (10s), only if the window's best score is in [`WAKE_NEAR_MISS_FLOOR` (0.2), `WAKE_THRESHOLD`]. `listener_gate_stuck` is logged once per continuous stretch when any of the four skip gates (push-to-talk held, paused, speaking, system output gated, i.e. output playing and echo cancellation not covering; the HUD labels it "system audio playing") stays up past `LISTENER_GATE_STUCK_SECONDS` (30s). `jarvis status` also reports `speaking`.
**Why:**
- Before this only scores *above* threshold were recorded, so "it heard me and scored 0.45" and "it heard nothing" were indistinguishable. That made a dead-window bug undiagnosable.
- Windowed high-water, not per frame: at 12.5 frames/s a line per frame is ~45k near-all-zero lines/hour. A silent room stays silent; a run of 0.3-0.49 windows = marginal trigger, not a deaf one. 0.2 floor = "loud enough to be a real attempt".
- 30s: Jarvis's longest reply is a few seconds; only a long music playlist with AEC not covering legitimately exceeds it, and that is itself a valid answer to "why didn't it hear me". Logged as a structured event plus a dim `hud.note` shown only when debug output is on (no normal HUD warning).
- `tts._speak_now`'s `_get_voice()` was moved inside the try/finally that owns `_end_speaking()`: a first-use throw there leaked the speaking count and latched a gate forever.

## Wake path int16 wraparound (the real dead-window cause)
**Decision:** The wake branch converts audio with `(np.clip(chunk, -1, 1) * 32767).astype(np.int16)`; the AEC3 feed uses the equivalent `echo_canceller._to_int16`. These are the two runtime int16 conversions; both must keep the `np.clip`, and any new float-to-int16 conversion must clip too.
**Why:**
- `astype(int16)` wraps, not saturates: `[1.0, 1.05, 1.2, -1.3]*32767 -> [32767, -31131, -26216, 22939]` -- over-full-scale samples flip sign in the loudest part of "hey jarvis". The mic (Intel SST, APO gain) sits at raw peak 1.00.
- Matches the symptom: intermittent, worse when louder, self-recovering, and push-to-talk (float straight to Whisper) worked throughout.
- State-based explanations were ruled out from the log: no `wake_triggered` (no session open), gate transitions logged during the window (thread alive), no `input_silent`; red `ARMED` is just its defined colour.

## Wake word said mid-session
**Decision:** While a session is open the wake model is never consulted, so a bare "hey jarvis"/"jarvis" (`_WAKE_ECHO_PHRASES`) arriving via a session is intercepted in `_handle_transcript` before matcher/LLM: instant `already_listening` reply, refreshes `last_activity`, logs `wake_echo_in_session`.
**Why:** Without this it fell to the fast path (no seed matches), then a multi-second LLM call, then a generic "Hello, sir" -- reading as "wake word didn't work". Dozens of "hey jobters/jobbers" near-misses appeared as ordinary `transcript` events.

## Pause, resume and shutdown state-machine invariants
**Decision:** Invariants: `not enabled` implies mode `wake`; mode `wake` implies dictation off. `_set_enabled` writes `enabled` before `mode`, lock-free; the listener's end-of-utterance mode write is inside `_processing_lock` and conditional on `state["enabled"]`. `_drain_audio_queue()` runs after a session command's transcribe/dispatch block, on pause, on resume, after a stream reopen, and when the system-output gate drops. Resume returns to *awake* WakeArmed via a background reload and resets the acoustic models (flagged for the listener thread, not done from the control thread). Pause's model unload runs on a background thread (`_start_pause_unload`); the mic close stays synchronous.
**Why:**
- Pause is the privacy control: the mic must shut when asked, not after an in-flight LLM call (up to 30s) releases `_processing_lock`. So `_processing_lock` is not taken across `_set_enabled`.
- Mid-transcription pause used to be overwritten back to `session_listening`, so the next resume reopened a conversation nobody opened and acted on ambient speech.
- `audio_q` is unbounded and the `is_speaking()` mute is checked at *dequeue* time: a 3-30s LLM call banked its own "One moment, sir", which on non-speaking paths (abstain, empty transcript, dictation) VAD then heard and looped on. Same class as the original desktop-switch runaway.
- Pause unloaded Whisper/matcher and nothing reloaded them, so every resume reported deep sleep and paid "Back at full power, sir".
- `jarvis quit` printed "Can't reach jarvis" on success: the goodbye ran inside the connection, `jarvisctl` has a 3s timeout on every `recv()`, so the announcement now happens after the connection closes.
- Sleep/wake could leave nothing running: the outgoing process was still alive when the incoming one hit the single-instance mutex and exited 0 (a silent "success"). `_acquire_single_instance_lock` now waits `SINGLE_INSTANCE_WAIT_SECONDS` (20s) and logs a stand-down; the restart-on-wake task has a 15s `<Delay>` (`scheduler/`).
- Also fixed in the audit: dictation is a named state (status/HUD); `enable_listening` while already enabled ("wake up" mid-conversation) is a no-op acknowledgement (`already_listening`, stat `resume_noop`) instead of a full resume (only `disable_listening` branches on `via_session`); partly-failed model load no longer wedges (retry check); `_reopen_input_stream` no longer returns a live stream after a mid-reopen pause; `tts.interrupt()` banks the interrupted count in `_pending_stale_ends`, so the interrupted workers' late `_end_speaking()` calls no longer decrement a newer utterance's count.
**Rejected — don't retry:**
- Holding `_processing_lock` across all of `_set_enabled` -- delays the privacy control.
- Sleeping/blocking on speech inside the control connection -- timeouts misreport quit.

## Pre-LLM garbage and hotword bias ("bdk wallet" dispatches)
**Decision:** `TRANSCRIBE_HOTWORDS` carries only app names, desktop/window vocabulary and query phrasing -- no user repo/project names. `llm_intent.py`'s few-shot uses the fictional `payments_api` for `focus_vscode_repo`. `TRANSCRIPT_GATE_ENFORCED = False`: the whole pre-LLM transcript gate (avg_logprob is one of its checks) stays shadow-only (logs `transcript_would_reject`) except while system output plays (transcription.md).
**Why:**
- The old hotword tail ("bdk wallet bdk cli Hashstack djed shu programming bitcoin bitshala") came back as literal transcript text from near-silent audio; rare tokens act as hallucination magnets.
- The single `bdk_wallet` few-shot example became an attractor: bare "bdk" and "for what" both resolved to `focus_vscode_repo`/`bdk_wallet`.
- Shadow data: real repeated commands ("how many files") score avg_logprob as low as -2.11, inside the noise range ("bdk" -1.83/-2.58, "for what" -2.58). One global threshold can't separate them yet.
**Rejected — don't retry:**
- Enforcing the avg_logprob gate now -- rejects a frequent real command; wait for enough shadow data to place a threshold below the real-command floor.
- Real project names in hotwords or the only few-shot example.

## Open gaps
- The listener still processes one command synchronously (transcribe + dispatch up to ~5s for a cold app launch, a few seconds for a warm LLM fallback; cold LLM only once per install or after `SYSTEM_PROMPT_TEMPLATE` changes, thanks to the persisted KV cache). Audio captured during that window is not processed afterwards: `_drain_audio_queue()` (right after the `_processing_lock` block) discards it, so anything said while a command is transcribed or dispatched is simply not heard (`audio_q` is unbounded, so it only grows while the listener is blocked). Real fix = state machine tracking an in-flight command while still listening; deferred as a restructuring.
- `VAD_SPEECH_THRESHOLD` (0.15) and the 3-frame onset are provisional. 0.15 may now be over-conservative since the rebuffer fix; re-tune after live use (toward 0.1 if quiet speech is missed, toward 0.2 if noise still triggers).
- The fan-noise cause of the "bdk"/"boom" onset false positive was never confirmed.
- Possible wake-word false trigger on loud Spotify playback (burst of dispatches ~10s after a session close, peak 1.0) was suspected but unconfirmable then; `wake_triggered` now logs score/`output_playing`/`aec` to settle it.
- `WAKE_THRESHOLD` 0.5 was tuned without any record of real trigger scores; revisit from `wake_near_miss`/`wake_triggered` data.
