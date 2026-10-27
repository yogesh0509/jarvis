# System actions and the allowlist security boundary
Code: actions.ACTIONS, actions.dispatch_llm_action, actions.volume_up, actions._apply_volume_amount, actions.restart_explorer, actions.screenshot_full, actions._screenshot_target, actions.screenshot_window, actions._screenshots_dir, actions.lock_workstation, actions.set_timer, actions.system_status, actions.open_snipping_tool, audio_endpoint, slots.parse_amount, timers, monitors.physical_pixels, monitors.physical_rect, virtual_desktop.invalidate, llm_intent.validate_parsed, transcript_gates._is_dangerous_interrogative_match
Tests: tests/test_actions.py::test_restart_explorer_declines_when_the_shell_is_not_named, tests/test_actions.py::test_restart_explorer_clean_exit_then_relaunches_it_itself, tests/test_actions.py::test_restart_explorer_kills_an_ignored_exit_and_leaves_the_relaunch_to_winlogon, tests/test_actions.py::test_restart_explorer_reports_honestly_when_it_never_comes_back, tests/test_actions.py::test_screenshot_full_captures_only_the_focused_screen, tests/test_actions.py::test_screenshot_full_captures_every_screen_only_when_asked, tests/test_actions.py::test_screenshot_window_grabs_exactly_the_window_s_own_rect, tests/test_actions.py::test_screenshots_dir_follows_a_redirected_pictures_folder, tests/test_actions.py::test_system_status_falls_back_honestly_with_no_battery_and_only_battery_asked, tests/test_slots.py::test_absolute_amount_with_to, tests/test_slots.py::test_relative_amount_with_digit, tests/test_audio_endpoint.py::test_above_range_clamps_to_one, tests/test_timers.py::test_restore_fires_an_overdue_timer_immediately, tests/test_llm_intent.py::test_rejects_unknown_action, tests/test_registry_sync.py::test_llm_action_names_match_actions, tests/test_registry_sync.py::test_every_action_reaches_a_dispatch_branch

## Allowlist is the security boundary
**Decision:** The embedding matcher and the LLM only select a key in `actions.ACTIONS` (25 plain Python functions); they never produce code or shell. `llm_intent.validate_parsed` re-checks every LLM field against real enums even though the GBNF grammar already constrains it. `dispatch_llm_action` is the single place that knows each action's calling convention; an unrouted name returns `Outcome(..., "failed")`. `test_registry_sync.py` keeps ACTIONS, llm_intent's two name lists, the seeds and the dispatch branches in agreement.
**Why:**
- Read-only queries are vetted, parameterized action templates. An LLM-generated shell command plus an "is this read-only" check is a strictly weaker boundary (redirects, pipes and aliases disguise writes as reads).
- Parameters (volume amount, timer duration, screen name, the "explorer" word) are lexical hints parsed from the raw utterance, not schema fields. That costs zero prompt tokens and behaves identically on the fast path and the LLM path.
- `transcript_gates._is_dangerous_interrogative_match` refuses a question-shaped utterance ("is my computer locked") for any action not in `_QUERY_SHAPED_ACTIONS`, so a side-effecting action can't fire off a question.
**Rejected — don't retry:**
- Letting the LLM generate and run shell — weaker boundary, see above.
- A confirmation step — still absent. It is required before adding any action with real side effects (delete, send, close-without-save). Do not add such an action without it. Jarvis runs unelevated; a command that disables hardware, network or audio devices also counts as a real side effect needing that step (audio-path changes can additionally break capture, loopback and AEC).

## "Close" means minimize
**Decision:** `minimize_app` uses `SW_MINIMIZE` only; no action quits or closes an app (explicit user instruction). The one exception is `restart_explorer` (below), which takes open Explorer folder windows down with the shell.

## Exact volume
**Decision:** `slots.parse_amount` reads a relative ("by 10") or absolute ("to 30", bare "volume 30") amount from the utterance. `_apply_volume_amount` applies it through `audio_endpoint` (`IAudioEndpointVolume`, speaker endpoint read/write). With no amount, `volume_up`/`volume_down` fall back to a single `VK_VOLUME_*` key tap (~2%), unchanged. The reply speaks the resulting percent; an endpoint failure is `failed`.
**Why:**
- The log showed repeated "reduce the volume by 5/10" requests that one key tap could not honour.
- "Set the volume to 30" fast-path matches `volume_up`'s seeds at 0.83-0.85 (above the 0.80 threshold) purely by surface resemblance. An absolute amount is applied exactly whichever of up/down matched; only a relative amount needs the direction, and the seeds resolved it correctly in every case tested.
- `audio_endpoint` declares 7 vtable slots but calls only 2 (`Set/GetMasterVolumeLevelScalar`); the other 5 keep offsets right. Its device-enumerator COM pointer is thread-local (the `virtual_desktop._get_manager` pattern; the endpoint interface is re-activated per call) because volume actions run on the listener thread or a push-to-talk worker.
- Verified live: down 5 then up 5 round-tripped 80% -> 75% -> 80%; setting the current value was a no-op.
- Vague amounts map to fixed steps in `slots.parse_amount` ("a bit" 5, "a fair bit" 15, "a lot" 20) because real utterances ("reduce it quite a lot", "turn it down a bit") otherwise force a clarifying "by how much?"; Whisper's "fourty" spelling is accepted.
- `parse_amount` returns None when the number is followed by a time unit ("timer for ten minutes" is a duration, owned by `parse_duration`), treats a bare number as absolute (why "volume 30" works), and falls back to vague phrases (substring, longest first) only when no number is present. Keep that exclusion when touching either parser.
**Rejected — don't retry:**
- A dedicated `set_volume` action — unnecessary once the absolute-amount behaviour above was confirmed.
- Writing the microphone capture level — `audio_endpoint` reads the capture endpoint only. That slider may be tuned for a call or recording this process doesn't know about, and silently changing system audio settings is what the allowlist exists to prevent. Clipping detection is main.py's job, computed from captured samples.

## Restarting Windows Explorer
**Decision:** `restart_explorer` acts only if the utterance contains explorer, taskbar, shell or "start menu"; otherwise `no_effect` (replying with a `restart_explorer_unclear` phrase, e.g. "I can restart Explorer, sir, but not the machine itself."). It posts `WM_USER+436` to `Shell_TrayWnd` (the taskbar's own "Exit Explorer", which saves tray state) and kills the process only if it ignores that for 5s. It waits up to 2s for a new taskbar, else launches `explorer.exe` itself with a fresh `CreateEnvironmentBlock` environment. It reports success only once `Shell_TrayWnd` exists again (15s budget), then calls `virtual_desktop.invalidate()`.
**Why:**
- "restart my computer" (0.84), "restart the computer" (0.86) and "restart windows" (0.91) all clear the 0.80 fast-path threshold against this action's seeds. Rewording seeds can't separate them ("restart windows" sits beside "restart windows explorer"). The guard lives in `actions.py` so it covers both the fast path and the LLM path.
- Winlogon's `AutoRestartShell` respawns only a *killed* shell, not a cleanly exited one. A second `explorer.exe` launched while a shell exists just opens a stray folder window, hence the wait before launching.
- A fresh environment stops every taskbar-launched app inheriting Jarvis's own environment for the rest of the logon.
- The thread-local `IVirtualDesktopManager`s were created against the old shell; a wrong answer from one is indistinguishable from the fail-closed `False`.
- It was added without a confirmation step; this is the only action that closes anything (open File Explorer windows go down unless "launch folder windows in a separate process" is on).

## Screenshots
**Decision:** `screenshot_full` captures one screen: a named screen, else the focused window's monitor, else the one under the mouse. It takes every screen only for "both"/"all"/"every", with a single monitor, or when nothing can place one; a numbered or unknown screen is declined (`no_effect`, `screen_unnamed`), and so is an ambiguous "other screen" (3+ monitors, or 2 when the current monitor can't be determined; `no_effect`, `screen_ambiguous`). `screenshot_window` crops the focused window's rect. Both read rects inside `monitors.physical_pixels()` (a temporary, per-thread DPI-awareness switch) and grab with `all_screens=True`. Files go to the Screenshots known folder from `actions._screenshots_dir` (`SHGetKnownFolderPath`), falling back to Pictures\Screenshots, then `~\Pictures\Screenshots`.
File names differ per action: `screenshot_full` writes `screenshot_<monitor key>_<timestamp>.png` (`screenshot_<timestamp>.png` for every screen); `screenshot_window` writes `<app_titles.describe_title descriptor, else window title>_<timestamp>.png`, so searching `screenshot*` misses window grabs.
**Why:**
- OneDrive Known Folder Move relocates Pictures, so a hardcoded `Path.home()/Pictures/Screenshots` silently saved into a stale folder nobody looked in ("Saved, sir." with no file where Windows puts the rest).
- The process is DPI-unaware on purpose, so every rect it reads is virtualized (the 125% laptop panel reports 1536x864) while `ImageGrab` works in physical pixels. A virtualized rect plus a primary-only grab saved a solid-black image for any window on the laptop (confirmed live).
- The old whole-virtual-desktop grab was not what "take a screenshot" meant.
- `actions.SCREENSHOTS_DIR` is resolved once at import, so a Known Folder change mid-session needs a restart. Tests patch that constant and test `_screenshots_dir()` separately; resolving per save would bypass the patch.
- Never fix grab geometry with a process-wide `SetProcessDpiAwareness`: every rect in `monitors.py` and `window_context.py` is calibrated to the virtualized space (`monitors.py` says so). Only wrap the grab's own rect reads in `physical_pixels()`.
**Rejected — don't retry:**
- Hardcoded `Path.home()` screenshot path — wrong under OneDrive folder backup.
- DPI-virtualized rects with `ImageGrab` — crops the wrong area.

## Other system actions
**Decision:**
- `lock_workstation` calls `user32!LockWorkStation` directly rather than simulating Win+L. Media keys (`media_*`, `toggle_mute`) are synthetic `keybd_event` taps; there is no OS feedback to verify, so they are always `ok`.
- `open_snipping_tool` sends Win+Shift+S (the region-select overlay, not the app window); it is always `ok` for the same reason. `screenshot_full`/`screenshot_window` are the silent, no-UI variants.
- `set_timer`/`cancel_timer`/`list_timers` are thin wrappers over `timers.py`, a leaf module (no import of main/actions). Duration and label come from `slots.parse_duration`/`extract_reminder_label`. One polling thread ticks the HUD countdown; timers persist via `memory.py`, are re-armed on boot, and one due while the process was down fires immediately, flagged overdue. A bare cancel removes the most recently set timer; with a label it removes the most recently set timer whose label contains it (case-insensitive substring), and if none matches it deliberately falls back to the most recent timer overall rather than asking (`timers.cancel_most_recent`).
- `system_status` answers battery/memory/disk (psutil) from topic words in the utterance; no topic word reports all three. It is always `ok`: a true answer is a successful query even if the number is bad. A missing battery still reports the other topics.
**Why:**
- One polling thread gives a live per-second countdown for any number of timers; per-timer `threading.Timer`s don't.
- Timers must survive the quit-on-sleep cycle, hence persistence.

## Open gaps
- No confirmation step exists for any action; add one before any destructive action.
- Synthetic-key actions (media, snipping tool, snap, desktop switch) cannot verify their effect and always report `ok`.
- The saved screenshot path and save errors are not logged, so the cause of a "screenshot failed" reply is invisible: `actions._save_screenshot` swallows every exception and returns None. Log the path on success and the exception on failure there.
- `audio_endpoint` hand-declares COM vtables; keep offsets accurate when touching them.
