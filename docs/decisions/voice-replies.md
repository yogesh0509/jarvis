# Spoken replies, earcons, barge-in, reply phrasing
Code: tts.speak, tts._speak_now, tts._begin_speaking, tts._end_speaking, tts.interrupt, tts._pending_stale_ends, tts._write_audio_interruptible, tts._write_audio, tts._get_output_stream, tts.close_output, tts.play_samples, tts._SYN_CONFIG, tts.VOICE, earcons.play, earcons._LIBRARY, earcons._tone, phrases.pick, phrases.PHRASES, main._confirm_hotkey_hold
Tests: tests/test_tts.py::test_interrupt_raises_the_threshold_to_the_latest_issued_id, tests/test_tts.py::test_a_backlog_of_already_queued_ids_all_count_as_interrupted, tests/test_tts.py::test_interrupt_never_touches_the_output_stream_itself, tests/test_tts.py::test_stale_end_accounting_nets_out_whatever_order_the_finallys_run_in, tests/test_tts.py::test_a_reply_issued_after_an_interrupt_keeps_its_own_speaking_count, tests/test_earcons.py::test_play_mutes_the_listener_for_the_duration, tests/test_earcons.py::test_cue_matches_the_voice_sample_rate, tests/test_earcons.py::test_no_effect_is_acoustically_distinct_from_decline_and_error, tests/test_phrases.py::test_pick_never_repeats_itself_back_to_back, tests/test_state_machine.py::test_a_confirmed_hold_barges_in_on_a_reply, tests/test_state_machine.py::test_a_tap_does_not_barge_in_on_a_reply, tests/test_phrases.py::test_every_phrase_pool_is_referenced_by_some_call_site, tests/test_phrases.py::test_sir_is_not_on_every_single_line

## Voice and speed
**Decision:** local Piper TTS, voice `en_GB-northern_english_male-medium` (`tts.VOICE`; the `alan` model stays on disk), `SynthesisConfig(length_scale=1.0)` (natural pace). Every conversational reply is spoken, not only state transitions (startup/pause/resume/sleep/quit).
**Why:**
- Cloud TTS (ElevenLabs, Azure) would sound more cinematic but reintroduces the network dependency this project fought off, for something used constantly.
- Not imitating or cloning any real actor's voice: an ethical/legal line regardless of feasibility; a stock British-male voice is the intended "Jarvis" feel. Switched from `alan` for a friendlier, less formal tone.
- Speed went 1.5x -> 1.25x -> 1.1x -> back to 1.0 (2026-09-28): each faster rate felt rushed once all replies were spoken; 1.1x still did day to day.
**Rejected — don't retry:** a global speed-up. If speed is revisited make it per-category (errors/declines slower than one-word confirmations); `_SYN_CONFIG` has no such distinction today.

## Tone: warmer by default, one exception
**Decision:** wording stays plain (no jokes, no commentary on what is being done), except the boot-time briefing, which opens with a time-of-day greeting (`briefing_greeting_morning/afternoon/evening/night`, once per boot).
**Why:** reverses the original "no time-of-day asides" rule on direct request (2026-09-30). That rule was a reaction to *generated*-sounding 100%-"sir" templates, and still holds everywhere else; the single greeting satisfies "warmer" without reopening that problem.

## Reply phrasing (phrases.py)
**Decision:** replies are pools of variants in `phrases.PHRASES`; `phrases.pick(key, **fmt)` never returns the same variant twice in a row for a key. `phrases.py` is the one file to change for wording/tone (a wit dial would live there too). `tests/test_phrases.py` enforces: every pool is referenced by some call site (actions, main, timers, tts), call sites in actions/main/tts only use existing keys (timers.py is not covered), every variant formats with its own placeholders, pools are consistent and duplicate-free. "sir" is on about 70% of variants, bounded to 30-75% corpus-wide by `test_sir_is_not_on_every_single_line`; `test_frequent_action_confirmations_are_not_all_sir` also requires the high-frequency confirmation pools to keep a sir-free variant; it is not always trailing. `pick()` returns "" (silent reply) for an unknown key by design so a failed action never fails on wording; the cost is a typo'd key is silent, so any new module calling `pick()` needs its own key-exists test.
**Why:**
- One `"Done, sir."` served minimize, maximize, play/pause and mute; four identical syllables for unrelated actions was more robotic than anything about the voice, and 100% "sir" density reads as a template, not a butler.
- Back-to-back repeats are what users notice, so no-repeat matters more than pool size.
- Test-found defects: a variant leading with a lowercase placeholder rendered as a fragment ("next desktop, sir."); a pool whose variants disagreed on placeholders raised `KeyError` only on the unlucky pick.
- A hardcoded near-duplicate of the `audio_trouble` wording once drifted from its (unused) pool; always go through the pool.
- Prefer two short sentences to one long one: Piper chunks per sentence, so a short first sentence gets audio out sooner at any speed.

## Mic mute while speaking
**Decision:** `tts._begin_speaking` increments an in-flight COUNT (not a bool) synchronously inside `speak()`/`play_samples()`, before any thread starts; `_end_speaking` decrements in a `finally`. `is_speaking()` is true while count > 0. A 0.3s tail (`_ECHO_TAIL_SECONDS`, 0.08s for earcons) follows playback. `interrupt()` zeroes the count and banks the owed decrements in `_pending_stale_ends`; later `_end_speaking` calls swallow exactly that many.
**Why:**
- The always-on session listener heard its own replies as speech. Confirmed: "Switching to the next desktop, sir" re-triggered itself into runaway desktop switches; other replies came back as bogus commands.
- A boolean flag lets the first of two close replies clear it while the second is still queued on `_playback_lock`.
- Incrementing in the background thread would leave a window for the listener to slip through.
- Zeroing the count in `interrupt()` outright (the old behaviour) left in-flight `finally`s decrementing a count that now belonged to a NEWER utterance, so `is_speaking()` read False mid-playback.
- Nothing between `_begin_speaking()` and the `finally` may sit outside the `try`: `_get_voice()` (heavy first-use load) once sat above it; a throw leaked the count, `is_speaking()` stuck True, and the listener skipped wake-word detection for the process's life while the HUD still said ARMED.
**Rejected — don't retry:** boolean speaking flag; resetting the count to 0 in `interrupt()`.

## Persistent output stream
**Decision:** one `sd.OutputStream` is opened lazily (`_get_output_stream`) and kept open for the process's life (re-created only if the sample rate changes). Each spoken reply is preceded by an 80ms near-silent priming write (earcons are written directly, unprimed). A failed `_write_audio` discards the stale stream, opens a fresh one and retries once before logging. `close_output()` releases it deliberately at shutdown, so the sleep-triggered quit hands the device back before Windows suspends audio.
**Why:**
- `sd.play()` opened a fresh device per call; Windows clips/glitches the first few dozen ms of a freshly opened output, which is why only the first word of a reply was unclear.
- A long-lived stream can be invalidated by Windows (seen: `PortAudioError: no driver installed` after a device/driver change); before recovery every later write failed identically forever.
**Rejected — don't retry:** `sd.play()` per reply.

## Barge-in (push-to-talk cuts off the reply)
**Decision:** `main._confirm_hotkey_hold` (the `threading.Timer` callback `main.on_press` arms) calls `tts.interrupt()` only once push-to-talk has been held `HOTKEY_HOLD_THRESHOLD_SECONDS` (1.0s) and `is_speaking()` is true; a tap never barges in (see push-to-talk.md), so total stop delay is ~1.0s + up to ~0.15s slice and barge-in must not move to key-down (a stray Right Ctrl tap would cut off replies). A held key is unambiguously the user; voice cannot do this safely because the listener is muted while speaking. Barge-in cuts off speech only: earcons are one unsliced write, skipped only if interrupted before they start, and the echo tail is skipped after an interrupt because `abort()` discards buffered audio. Each `speak()` gets a monotonic id from `_begin_speaking`; `interrupt()` sets `_interrupted_up_to_id` to the latest issued id, and ANY id at or below it counts as interrupted (playing, loading the voice, or still queued on the lock). `interrupt()` only does bookkeeping (no stream calls). `_speak_now` itself does `abort()` then `start()` on the output stream from its own worker thread. Writes go through `_write_audio_interruptible`, in `_INTERRUPT_CHECK_SECONDS` = 0.15s slices, checking the threshold between slices.
**Why:**
- Piper returns a whole sentence as ONE chunk (a 20-word sentence came back as a single ~5s chunk), so checking only between synthesis chunks meant an interrupt never landed in practice. Slicing bounds the stop delay to ~0.15s regardless of Piper's chunking.
**Rejected — don't retry:**
- A shared bool flag — `_speak_now` cleared it at the start of synthesis, which could fire AFTER a real `interrupt()` aimed at an utterance still loading the voice; the interrupt was erased and the reply played out.
- An exact-match single id — each `interrupt()` recorded only the latest id, so an older still-queued call saw a later id overwrite its own, never noticed, and played in full; a burst of interrupts left a backlog taking many seconds to unwind.
- `stream.abort()`/`start()` from `interrupt()`'s caller thread (originally the key-press handler; now the hold-confirm Timer thread) — it raced the worker thread mid-`write()` and left the PortAudio stream permanently wedged, hanging every later write. Streams are not safe to abort from a thread other than the one driving them.

## Earcons
**Decision:** `earcons._LIBRARY` holds 13 numpy-synthesized cues (wake, understood, error, decline, no_effect, session_close, sleep, wake_up, boot, power_down, dictation_on, dictation_off, timer_done), ~240KB as float32 arrays (~2.7s of audio), built at import, 22050Hz to match Piper medium, each with raised-cosine edges, peak 0.16. They play through `tts.play_samples` and so go through `_begin_speaking`/`_end_speaking` (mic-muted like speech). The wake cue is `_tone` 45ms + 70ms = ~115ms. `play()` is fire-and-forget; `blocking=True` is used only for the `power_down` cue and spoken goodbye at shutdown (the process exits right after).
**Why:**
- They exist for latency: the wake word was previously signalled only by a printed line and ~1s of spoken "Yes, sir?"; an instant blip makes the system feel instant. Cues also mark understood/decline/error/close/sleep/wake/boot/shutdown.
- 22050Hz means the shared output stream is never torn down between a cue and a reply (cold-open glitch).
- A bare sine that starts/stops at a nonzero sample clicks; on a 60ms tone the click is most of what you hear.
- Untracked playback would be heard back through the always-on mic. Silero "probably" ignores pure tones, but that is not a thing to build on.
- `no_effect` is one flat pitch no other cue uses, so it cannot be mistaken for decline (double-tap) or error (falling second part).
- The wake cue must be fire-and-forget: a blocking call made the listener thread take `tts._playback_lock`, shared with every `speak()`/earcon. If the boot announcement still held it when "hey jarvis" landed, the whole listener froze (no state change, nothing pulled from `audio_q`); confirmed, display stuck on ARMED until the speech ended. `hud.set_state` now flips before the cue. The cost is that the blip is no longer guaranteed to precede "Yes, sir?"; in practice it does (a canned clip races a phrase that needs synthesis).
**Rejected — don't retry:** a blocking wake earcon; playing cues straight to the device.

## Open gaps
- Speed is one global constant; per-category pacing is untried.
