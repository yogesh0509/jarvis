# Feedback integrity: Outcome, HUD band and cues
Code: actions.Outcome, actions.dispatch_llm_action, actions.move_window_to_monitor, actions._poll_until, actions.restart_explorer, main.main._record_stat, hud.set_input_blocked, hud.reply, hud.ASLEEP, hud._GLYPH, hud.last_render_error, earcons, phrases.pick
Tests: tests/test_actions.py::test_dispatch_llm_action_unknown_action_declines_gracefully, tests/test_actions.py::test_dispatch_llm_action_normalizes_a_bare_outcome_return_unchanged, tests/test_actions.py::test_restart_explorer_reports_honestly_when_it_never_comes_back, tests/test_actions.py::test_restart_explorer_that_cannot_be_stopped_changes_nothing, tests/test_actions.py::test_screenshot_full_reports_failure_honestly, tests/test_earcons.py::test_no_effect_is_acoustically_distinct_from_decline_and_error, tests/test_hud.py::test_reply_with_ok_false_flashes_error_state, tests/test_hud.py::test_meter_goes_flat_when_input_is_blocked, tests/test_hud.py::test_asleep_and_armed_are_different_hues_not_just_brightness, tests/test_hud.py::test_main_only_references_glyph_kinds_that_exist, tests/test_phrases.py::test_every_phrase_pool_is_referenced_by_some_call_site, tests/test_phrases.py::test_unknown_key_is_noted_not_just_silently_swallowed

## Outcome carries the real result
**Decision:** Every action in `actions.ACTIONS` (all 25) returns `Outcome(text, status)`, a `NamedTuple` so it still destructures like the old bare string. Status is `ok` (worked), `no_effect` (understood; nothing to do, e.g. already focused or a single-screen machine) or `failed` (attempted and didn't, or couldn't be serviced). `dispatch_llm_action` passes an `Outcome` through and wraps a bare `str` as `Outcome(text, "ok")`; an unrouted action name is `failed`. `main.py` feeds the status to `hud.reply(ok=status != "failed")`, the earcons and `_record_stat`.
**Why:**
- Before this, actions returned a bare string, so "Minimised, sir." and "That didn't take, sir" were indistinguishable downstream. `hud.ERROR` ("PROBLEM", the band that drives the room's monitor-sync lights) had never fired, and `jarvis stats` counted every dispatch as success.
- Three statuses, not two, because the phrase pools already drew that distinction. Classification was by each return site's actual wording, not its key name: `now_playing_unknown` is `ok` (an honest "can't tell"); the single-screen case is `ok` for the `describe_screen` query (`screen_single`) but `no_effect` for the `move_to_monitor` command (`move_monitor_single`).
- `_record_stat` files a failed dispatch under `<category>_failed`; `no_effect` stays in the plain category, because the resolution path worked. The HUD cmds/llm counters still include the `*_failed` buckets, since those were real dispatches.
- `restart_explorer` without an Explorer/taskbar/shell/"start menu" mention is `no_effect`, not `failed`; the guard lives in the action, so it covers the fast and LLM paths alike.
**Rejected — don't retry:**
- Boolean or dict results — a `NamedTuple` needs no caller or test changes.
- Moving the `understood` chirp to after dispatch — a cold app launch takes up to ~5s, and delaying the one immediate "heard you" cue defeats its purpose.

## Postcondition rule
**Decision:** Never claim success without observing the postcondition; fail closed. `move_window_to_monitor` polls (`_poll_until`) after each step (restore, `SetWindowPos`, re-maximize) and answers `ok` only when `GetWindowRect` lands on the target monitor. `restart_explorer` answers `ok` only once the taskbar window exists again. Synthetic-key actions can't observe an effect and are always `ok`. Failures of attempted actions are `failed`.
**Why:**
- `ShowWindow`/`SetWindowPos` only post to the target's queue. Re-maximizing before the move landed made Windows pick the old monitor, so the sequence "succeeded" while the window never moved.
- A tests lesson that is still a rule: `tests/test_actions.py` mocks `ACTIONS` entries with plain lambdas returning `str`; `dispatch_llm_action`'s normalization must keep accepting that.

## Cues and band states
**Decision:** After dispatch, `no_effect` plays a short `no_effect` earcon (one flat 0.09s E5 tone; E5 is used by no other cue; every cue is normalised to the same peak level) and `failed` plays `error`; success stays silent because the spoken reply carries it. `understood` plays before dispatch. `hud.begin_flash(ACTING)` runs for the whole dispatch and is closed by `hud.reply()`'s own flash (gold on success, red on failure), so no `end_flash()` is needed. `begin_flash(THINKING)` precedes both `_transcribe()` call sites and is closed by `_handle_transcript`'s `finally`.
**Don't move the exception backstop:** that `finally`'s `end_flash()` clears only open-ended flashes and deliberately leaves `reply()`'s timed flash alone (`test_end_flash_leaves_a_timed_flash_alone`), so don't "fix" it by calling it before `hud.reply()`. It also covers only the handler, not `_transcribe()`: both `begin_flash(THINKING)` sites sit before it, and the hotkey `except`/listener containment paths only reset the steady state, so a `_transcribe()` exception leaves THINKING held until a later `hud.reply()`/`flash()` replaces it. Any change there should end the flash in those paths too.
**Why:**
- ACTING had been a 0.45s flash after the fact; a cold launch showed nothing for up to ~5s (polling every 0.25s). Fast-path matches, the majority, used to transcribe in silence band-wise.
- `failed` reuses `error` rather than growing the palette; the room lights treat both as "something is wrong".

## Input-blocked indicator
**Decision:** `hud.set_input_blocked(reason | None)` shows a persistent status-strip reason and flattens the mic meter. Priority is the wedged-capture latch ("NO MIC SIGNAL", also `begin_flash(hud.ERROR)`), then paused, push-to-talk held, speaking, system audio playing. A resume right after a mid-wedge pause must clear both the flash and the indicator explicitly, because `_check_input_signal`'s recovery path never runs for that transition.
**Why:**
- Five conditions gate the listener and only one printed anything, which scrolled away. `NO MIC SIGNAL` once reached `jarvis status` only, for 50 minutes, while the band kept showing ordinary ARMED red.
- Push-to-talk was tried *during* the real wedge incident. If a routine "held" reason could overwrite the wedge, it would hide the fault and then clear it on key release without the wedge resolving.
- `ASLEEP` is a dim blue-violet because it was once a darker shade of ARMED's red-orange, indistinguishable on the room lights. A different hue family can't collapse into "dim red".

## Smaller integrity guards
**Decision:** `hud._GLYPH` has an `ok` key (green); a test scans every `hud.line(..., "kind")` call in `main.py` against `_GLYPH`'s keys. `hud.last_render_error()` is surfaced in `jarvis status` (last traceback line only). A test fails if any `phrases.PHRASES` pool is never picked from `actions.py`/`main.py`/`timers.py`/`tts.py`. Both source-scanning guards match only literal arguments (`hud.line(text, "ok")`, `phrases.pick("key")`): a variable kind or key bypasses the unknown-kind check (an unknown kind silently renders dim `system`) and makes its pool look unreferenced. `phrases.pick()` on an unknown key returns `""` (a missing phrase must degrade to silence, not break an action that succeeded) but also calls `hud.note()` so the silence is traceable.
**Why:**
- "Mic signal is back" used `kind="ok"` with no `_GLYPH` entry and silently rendered as dim grey. The `audio_trouble` pool was defined but never picked, and its call site hardcoded near-duplicate wording.

## Open gaps
- Synthetic-key actions (media, snap, desktop switch, snipping tool) cannot verify effect, so they always report `ok`.
