# Push-to-talk (Right Ctrl)
Code: main.HOTKEY_HOLD_THRESHOLD_SECONDS, main.HOTKEY_PRE_BUFFER_FRAMES, main._confirm_hotkey_hold, main.on_press, main.on_release, main.hotkey_callback, main.hotkey_stream, main.hotkey_vad, main._processing_lock
Tests: tests/test_state_machine.py::test_hotkey_pre_buffer_always_covers_the_full_hold_threshold, tests/test_state_machine.py::test_a_tap_never_arms_capture_or_logs_anything, tests/test_state_machine.py::test_a_tap_does_not_barge_in_on_a_reply, tests/test_state_machine.py::test_a_confirmed_hold_arms_capture_and_seeds_from_the_pre_buffer, tests/test_state_machine.py::test_a_confirmed_hold_barges_in_on_a_reply, tests/test_state_machine.py::test_os_auto_repeat_does_not_restart_the_hold_window, tests/test_state_machine.py::test_the_real_timer_confirms_a_hold_without_a_direct_call, tests/test_state_machine.py::test_output_gate_does_not_touch_hotkey_processing

## Persistent capture stream
**Decision:** `hotkey_stream` (its own `sd.InputStream`, `hotkey_callback`) is opened once at startup and kept for the process's life, including while paused. It is never opened or closed per press; the only reopen is the listener loop's stuck-stream watchdog (`_reopen_hotkey_stream`, after `INPUT_WATCHDOG_SECONDS` without a callback, never while a confirmed hold is capturing (`state["hotkey_active"]`)). `hotkey_callback` routes each frame into `hotkey_frames` when `state["hotkey_active"]` is set, otherwise into the rolling `hotkey_pre_buffer`; `_confirm_hotkey_hold` (timer thread) arms capture and `on_release` ends it. Push-to-talk stays on the raw mic: no echo cancellation, exempt from the output gate.
**Why:**
- Windows glitches/drops the first chunk(s) of a freshly opened audio device (confirmed on output, plausible on input); for a short press that chunk can be the entire utterance.
- Side effect: the Windows mic-in-use indicator stays lit while paused; that is this idle stream, not the wake path (which really is stopped).
- Exempt from pause, deep sleep and the output gate on purpose: it is the manual override that can resume a paused Jarvis. `on_release` never checks `state["enabled"]`; its worker calls `_ensure_heavy_models_loaded()` so a press after pause reloads the models (slow) instead of failing. Don't add enabled/output-gate checks to `on_press`/`_confirm_hotkey_hold`/`on_release`.
- The stream has only the callback-stopped watchdog; the silence latch (`INPUT_SILENCE_SECONDS`) judges the main stream only. A wedged driver on this side shows up as repeated `hotkey_no_speech` `vad_gate` events with peak ~0 -- that is why `peak` is logged; don't remove it.
- Raw is also the better input for Whisper over music: an offline double-talk sim transcribed AEC3's output worse than the raw mix (system-output-aec.md open gaps). Over loud music push-to-talk still mishears; the pre-LLM gate refuses those while output plays (transcription.md).
**Rejected — don't retry:**
- Opening an `InputStream` per press -- cold-open corruption.
- Feeding push-to-talk the echo-cancelled main stream while AEC covers -- AEC3's double-talk suppression damages the command more than the music bleed does (sim above).

## Hold threshold (current: 1.0s)
**Decision:** `HOTKEY_HOLD_THRESHOLD_SECONDS` = 1.0. `on_press` starts a `threading.Timer`; only if the key is still down when it fires does `_confirm_hotkey_hold` (a) barge in via `interrupt_speech()` if speaking and (b) arm capture, seeding `hotkey_frames` from the pre-buffer. A tap does nothing and leaves no trace (no log, no HUD). OS key auto-repeat is ignored.
**Why:**
- 215 of 216 logged presses had no speech. Right Ctrl is a modifier held constantly while typing, but swapping the key (Esc etc.) only moves the accidental-press problem; requiring intent (duration) fixes it. Both jobs (capture and barge-in) sit behind the same gate so a stray tap can't cut off a reply either.
- History: first 0.22s; raised to 1.0s on request (2026-10-08) after 813 confirmed-but-empty holds (`hotkey_no_speech`/`vad_gate`) accumulated, 97% under peak 0.01 (near silence, not quiet real attempts). Duration is reconstructed from the logged `frames` (`0.22 + max(0, frames-4)*0.08`s); median 0.54s. Share of those 813 a threshold would have absorbed: 0.6s 59.2%, 0.8s 78.2%, 1.0s 83.9% (figure from the pre-cleanup decision log; the underlying count was not recorded), 1.2s 89.4% (+5.5 points). Gain per extra 0.1-0.2s flattens at ~1.0s.
- The timer runs on its own `threading.Timer` thread, not in `on_press` (fires once at press start) and not in `hotkey_callback` (realtime audio thread: HUD writes/`interrupt_speech()` must never block it, same rule as for exceptions). A dedicated lock (`_hotkey_confirm_lock`) serializes confirm vs `on_release` (which runs on `keyboard`'s thread) so a release at the instant the timer fires gets one consistent answer. Not `_processing_lock`: an in-flight LLM call can hold it up to 30s.
- `state["last_activity"]` is stamped at confirm so the deep-sleep idle check cannot fire mid-hold.
- While `state["hotkey_active"]` is set, `listener_loop` skips wake/session frames (they must not also hear the utterance). After dispatch the worker sets `state["renew_session"] = True` in `finally` (errors renew too); `listener_loop` owns the idle counter and consumes the flag -- never reset it from the PTT thread.
- Changing `HOTKEY_HOLD_THRESHOLD_SECONDS` rederives `HOTKEY_PRE_BUFFER_FRAMES` (pinned by `test_hotkey_pre_buffer_always_covers_the_full_hold_threshold`); the hard-coded numbers in this doc must be edited too.
- A held key records without a cap (no `MAX_COMMAND_FRAMES` equivalent) and the whole recording goes to Whisper.
**Rejected — don't retry:**
- Swapping the hotkey to another bare key -- same accidental-press problem.
- Gating only capture, leaving barge-in instant -- a tap would cut off a reply.
- Confirming inside the audio callback or `on_press`.

## Pre-buffer sized to the hold threshold
**Decision:** `HOTKEY_PRE_BUFFER_FRAMES = _frames(HOTKEY_HOLD_THRESHOLD_SECONDS + FRAME_SECONDS)` (currently 14 frames via `round(13.5)`; `_frames()` rounds, so re-check the margin after retuning) -- a separate constant from the session path's `PRE_BUFFER_FRAMES` (0.3s). `test_hotkey_pre_buffer_always_covers_the_full_hold_threshold` pins it.
**Why:**
- The pre-buffer must hold the whole press-to-confirm window plus one 80ms frame of margin, otherwise the first words of a deliberate press age out of the deque unread (the exact clipping `PRE_BUFFER_FRAMES` exists to prevent, on this path).
- `PRE_BUFFER_FRAMES` is VAD-detection-lag sizing, a different problem that happened to share a value at 0.22s/0.3s; reusing it would either clip push-to-talk or silently retune the session path.
- Known, accepted: `state["hotkey_active"]` flips before the pre-buffer is copied/cleared, but the two steps are not jointly atomic, so one 80ms frame at that exact boundary can be lost. The realtime callback deliberately takes no lock (same trade-off as `hud.feed_level`).

## VAD gate and worker thread
**Decision:** After release, frames pass a VAD gate with a separate `hotkey_vad` (`SileroVAD`): if no frame reaches `VAD_SPEECH_THRESHOLD`, Whisper is never called and `hotkey_no_speech` is logged: `reason="no_frames"` with a fixed `peak=0.0` and no `frames` when nothing was captured, or `reason="vad_gate"` with the measured `peak` and `frames` when audio arrived but no frame reached the threshold, so a dead mic is distinguishable from silence. Otherwise transcription + dispatch run on a daemon worker thread, serialized with the session path by `_processing_lock`.
**Why:**
- Whisper's `hotwords` bias hallucinates that vocabulary from near-silent audio (a tap transcribed as "how many files folder windows bdk wallet bdk wallet ..."). Gate with the VAD the session path already trusts instead of asking Whisper to recognise its own silence.
- Silero carries recurrent state, so two independent streams must never share one instance.
- `keyboard` dispatches `on_press`/`on_release` from a single shared thread; inline several-second work in `on_release` queued the next `on_press` behind it and lost speech in the gap.
- `_processing_lock` is needed because both paths drive the same `whisper_model`/`matcher`/`llm_intent`, which are not thread-safe.

## Open gaps
- UNMEASURED trade-off: nothing in the log distinguishes a push-to-talk dispatch from a wake-session one, so there is no data on how often a genuine quick command (press, say "mute", release) finishes inside the 1.0s window and is silently dropped. Revisit if short deliberate presses start vanishing -- the same failure mode this mechanism exists to avoid, now on the far side of the threshold. Fix would need logging PTT origin on dispatches.
- The 1.0s choice rests on empty-hold data only (813 holds); 1.2s would absorb ~5.5 points more at higher risk to quick commands.
- Boundary frame loss at confirm (above) is accepted, not fixed.
