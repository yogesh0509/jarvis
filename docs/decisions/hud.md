# HUD, terminal theming, launch, logging
Code: hud, hud._Hud, hud.confidence_bar, hud.begin_flash, hud.end_flash, hud.shutdown, hud.set_input_blocked, hud.set_timer_countdown, hud.last_render_error, hud._GLYPH, hud._FPS, hud._EASE, hud._enable_vt, main._restore_steady_state, main._unload_heavy_models, main._log_event, main.audio_callback, main.hotkey_callback, main._redirect_output_if_headless, jarvisctl
Tests: tests/test_hud.py::test_scroll_region_reserves_top_and_bottom, tests/test_hud.py::test_bands_disable_autowrap_while_painting, tests/test_hud.py::test_draw_bands_paints_reserved_rows_and_restores_the_cursor, tests/test_hud.py::test_flash_does_not_clobber_a_steady_state_set_while_it_is_up, tests/test_hud.py::test_init_declines_when_stdout_is_not_a_terminal, tests/test_hud.py::test_disabled_hud_emits_no_escape_sequences, tests/test_hud.py::test_confidence_bar_colour_tracks_the_score, tests/test_hud.py::test_recording_band_brightness_tracks_level, tests/test_hud.py::test_pending_is_rewritten_in_place_not_appended, tests/test_hud.py::test_raw_write_failure_is_swallowed_not_propagated, tests/test_hud.py::test_main_only_references_glyph_kinds_that_exist, tests/test_hud.py::test_pending_line_is_truncated_to_one_row, tests/test_hud.py::test_end_flash_leaves_a_timed_flash_alone, tests/test_hud.py::test_asleep_and_armed_are_different_hues_not_just_brightness, tests/test_hud.py::test_meter_goes_flat_when_input_is_blocked, tests/test_audio_callbacks.py::test_sounddevice_still_aborts_the_stream_on_a_callback_exception, tests/test_audio_callbacks.py::test_a_callback_that_blows_up_internally_does_not_raise

## One locked writer, DECSTBM layout
**Decision:** `hud.py` is the single writer for all user-facing output (~40 scattered `print()` calls were replaced), behind one lock. Layout is a DECSTBM scroll region (`ESC[{top};{bottom}r`) reserving row 1 and the last three rows (`_TOP_ROWS=1`, `_BOTTOM_ROWS=3`): a solid state-colour band on top; the scrolling transcript in the middle; at the bottom a band, a status line (state, mic meter, uptime, counters, plus a persistent input-blocked reason and the timer countdown) and a band. Both extras are pushed in via `set_input_blocked`/`set_timer_countdown` (the meter goes flat while blocked), so `hud.py` stays a leaf module that never imports timers or main. One render thread at `_FPS`=15, a few hundred bytes per frame; nothing in the recognition path.
**Why:**
- Several threads printing into one line interleave and nothing knew where the cursor was, which ruled out spinners, meters or pinned bands.
- No dependency, no TUI framework.
- A new `kind` passed to `hud.line`/`resolve` from `main.py` needs a key in `_GLYPH`, or it silently renders as "system" ("intent" for resolve); `test_main_only_references_glyph_kinds_that_exist` guards `hud.line` kinds only (it does not scan `hud.resolve`).
**Rejected — don't retry:** `rich` `Live` (10fps is measurable CPU next to Whisper); Textual (would restructure `main()` for no visual gain).

## Utterance block, confidence bar, meter, boot
**Decision:** each utterance is one block that evolves: the transcript echo opens a status line that is erased and redrawn in place (`\r` + `ESC[2K`) as the resolution lands; during the LLM fallback it is a spinner with a live elapsed count. Raw parse dicts and tracebacks show only when debug is on (`hud.note`). `confidence_bar`: gold at score >= 0.85, amber >= 0.60, red below. A live mic meter is fed one float per audio frame via `feed_level`. Boot is a staged self-test with real per-stage timings.
**Why:**
- Printing the transcript twice (echo plus again with the resolution) was the strongest "this is a log file" tell.
- `pending()` text is truncated to one terminal row: a wrapped line cannot be erased in place with `\r` + `ESC[2K`, so never add multi-line pending text.
- The spinner replaces a static "checking with the local model..." line and costs one line instead of two.
- A bar makes a suspect resolution visible without remembering what 0.62 means.
- The audio callbacks only hand over one float; blocking there drops frames and costs transcription accuracy, so all drawing is on the render thread.
- The old boot printed flat lines then stalled ~3s silently loading Whisper; timings fill latency that was being spent anyway.

## Steady state vs flash
**Decision:** the listener owns the steady state (standby/DORMANT during shutdown, armed, session, dictating, recording, off duty, asleep); success gold, error red and thinking amber are transient flashes layered on top (`flash`, open-ended `begin_flash`/`end_flash`). Every `begin_flash(THINKING)` needs an `end_flash` on all exit paths (use `finally`) or the HUD sticks on amber; `begin_flash(ACTING)` around a dispatch is the exception, replaced by `hud.reply()`'s timed flash; `end_flash` deliberately ignores timed flashes. Display state is owned by each caller, never by shared helpers: `main._unload_heavy_models` must not set it, and `_restore_steady_state` derives it.
**Why:**
- An earlier `flash()` snapshotted the current state and restored it on a timer, clobbering the steady state whenever the loop changed mode mid-flash (a reply landing just as a session closed silently reverted the close). Splitting the two fixed it.
- DICTATING has its own colour because "power down" does not close it. ASLEEP differs from ARMED in hue, not just brightness, so the sync lights can tell them apart.
- `_unload_heavy_models` is reached from both the 30-minute idle timeout and `jarvis pause`; setting display state inside it overwrote the OFF DUTY the pause caller had just set, so a pause showed as LOW POWER.
**Rejected — don't retry:** snapshot-and-restore flashes; setting display state inside shared helpers.

## Terminal output hazards
**Decision:** `hud.init()` first calls `stdout.reconfigure(encoding="utf-8", errors="replace")`, before the `isatty` check; then it stays plain (no escape codes, no render thread) if stdout is not a TTY, `JARVIS_PLAIN` is set, or `_enable_vt()` fails. `shutdown()` must reset the scroll region and re-show the cursor (`ESC[r`, `ESC[?25h`), or the shell inherits a terminal that scrolls only its middle rows. Terminal size is polled once a second (a syscall, not per frame) and a change re-applies the region with a full clear; the output stream is bound once in `init()` and never re-resolved. Each band paint turns autowrap (DECAWM, `ESC[?7l`) off inside the cursor save/restore, then back on (`?7h`).
**Why:**
- Python picks the console codepage on Windows (cp1252 when redirected), which cannot encode the box drawing, arrows or `≥` in boot detail lines: `UnicodeEncodeError` on the first boot step killed the process before the listener started. The plain fallback is just as exposed as the styled path.
- Bands are exactly `cols` wide, so the last one fills the bottom-right cell; with autowrap on, writing it scrolls the display one line. `DECSC` then `DECRC` restored to a row that had moved, the spinner redrew on the wrong line, and at 15fps the whole display walked down the screen leaving stale status bands in scrollback. It only showed while the spinner ran (every other write ends in a newline and self-corrects), so it looked like an LLM-fallback bug.
- `confidence_bar` returns an embedded string, so it must also return plain text when the HUD is disabled, or escape codes leak into logs.
- `main._redirect_output_if_headless` (stdout None under `pythonw.exe`) still exists, but autostart no longer uses pythonw (below).
- `hud.line()` must never raise on the styled path: a plain `out.write()` once raised `OSError [WinError 1]`, escaped `main.on_press` (a bare `hud.line()` with no try/except) into `keyboard`'s single shared hook thread and killed it, leaving push-to-talk dead for the life of the process. `_raw` is guarded; keep it that way (`tests/test_hud.py::test_raw_write_failure_is_swallowed_not_propagated`). The plain/disabled branches of `line()`, `utterance()`, `pending()`, `resolve()`, `reply()` and `note()` write unguarded, so callers on shared threads (hook callbacks, excepthooks) must still treat hud output as fallible; `main._log_dead_thread` wraps its `hud.line` for this reason.
- The render loop swallows exceptions into `hud.last_render_error`, which `jarvis status` reports (last traceback line); a broken format string freezes the HUD silently, so check status after touching render code.

## Room lights, theme and launch
**Decision:** a dedicated Windows Terminal profile "Jarvis" (own GUID, in the user's `settings.json`; not in the repo) with scheme "Jarvis HUD": Mark III red `#FF2A1F`, warm gold-white foreground `#FFD8A8`, near-black background `#0C0403`, ANSI cyan `#00D9FF` kept as the accent, font JetBrainsMono NFM (its Nerd Font glyphs are what the HUD symbols need). It launches fullscreen via `wt.exe -F -p Jarvis`; the profile `commandline` is `powershell.exe -NoExit -File D:\jarvis\launch.ps1`. State colour eases toward its target (`_EASE`=0.18/frame at 15fps: ~340ms time constant, about 1s to 95%) and, while recording, band brightness tracks live mic level. The red-to-cyan snap on wake word is the most visible moment.
**Why:**
- Monitor-sync lights mirror on-screen colour by sampling edge zones; a coloured glyph in a sea of near-black barely moves the room, so the HUD drives the edges with full-width top/bottom bands plus a two-column state-coloured left gutter on every content line.
- Stepped colour reads as a glitch; eased colour reads as designed.
- A dedicated profile leaves the user's other profiles untouched.
- Autostart is a Task Scheduler logon task that runs `wt.exe -F -p Jarvis` (`scheduler/jarvis-voice-control.xml`), so `launch.ps1` runs main.py inside a real terminal, not `pythonw.exe` with output in `jarvis.log`.
**Rejected — don't retry:**
- Embedding the real launch command inline as a nested-quoted string in the profile `commandline` — Windows Terminal silently fell back to a bare default shell (exit 0, no error). Point it at `launch.ps1`.
- `wt.exe -p Jarvis -F` — silently launches nothing; `-F` must come BEFORE `-p`.
- Acrylic/transparency — bleeds the desktop through and muddies what the sync lights see. (The live Jarvis profile still has `"opacity": 90, "useAcrylic": true`; set opacity 100 and useAcrylic false.)
- Diagnose these launcher failures by running the inner command directly, bypassing `wt.exe`.

## Audio callbacks must never raise
**Decision:** both sounddevice input callbacks (`audio_callback`, `hotkey_callback`) wrap their whole body in try/except that logs to `session.jsonl` and returns; `state` is defined before any stream opens.
**Why:**
- sounddevice registers callbacks with `error=_lib.paAbort`; an escaping exception makes PortAudio permanently stop the stream, which is the end of listening, not a dropped frame.
- Real incident: `state` was assigned after `stream = _create_stream()`, so the first callback could hit `NameError`. Timing-dependent, so some boots only. Symptom: "hey jarvis" dead with the display stuck on ARMED while push-to-talk still worked (its stream opens later, after `state` exists); the 5s input watchdog eventually reopened the main stream, so it looked intermittent.
- `test_sounddevice_still_aborts_the_stream_on_a_callback_exception` fails if upstream drops `paAbort`, which means the guards stop being load-bearing.

## Logging, debug toggle, clean exit
**Decision:** every event goes to `logs/session.jsonl` via `main._log_event` regardless of what the HUD draws; the HUD is a view. `jarvis debug [on|off]` toggles terminal verbosity (`hud.set_debug`) over the control socket without restart; `jarvis stats` reports p50/p95/worst per stage. `_shutdown()` calls `llm_intent.unload()` explicitly.
**Why:**
- Detail the HUD elides must never be lost; turning debug on live catches the NEXT occurrence instead of losing the state that produced the bug by restarting.
- `Llama.__del__` at interpreter shutdown ran after module globals were `None`, printing a `TypeError: 'NoneType' object is not callable` traceback after the goodbye (harmless but looks like a crash).

## Open gaps
- Pinned bands depend on the terminal honouring DECSTBM scroll regions. Windows Terminal does, and non-TTY stdout falls back to plain text, but a terminal that accepts VT sequences while ignoring `ESC[{top};{bottom}r` scrolls the reserved rows away instead of degrading. Check a terminal with `.venv\Scripts\python.exe hud.py` (standalone live preview of boot, states, spinner, meter; no mic or models).
- Unwired optional profile ideas: `experimental.retroTerminalEffect`, a faint arc-reactor `backgroundImage`. (`cursorShape` filledBox is already set in the Jarvis profile.)
- `jarvis status` was seen reporting "HUD render error: OSError: [WinError 1] Incorrect function" (2026-10-23); cause unknown. `last_render_error` is set by both the render loop and `_raw`'s swallowed write/flush failures and is never cleared, so one transient failure stays in status for the process's life. Candidates: an invalid console handle after restart-on-wake reruns `main.py` in the same window, or redirected stdout. Not checked: whether it correlates with garbled output.
