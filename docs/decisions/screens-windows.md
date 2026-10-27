# Screens, monitors and window placement
Code: monitors.list_monitors, monitors._classify, monitors._query_output_technologies, window_context.foreground_monitor_key, virtual_desktop.invalidate, actions.focus_vscode_repo, monitors.resolve_monitor_mention, monitors.plan_move_rect, actions.move_window_to_monitor, actions._poll_until, actions._force_foreground, actions.describe_screen, actions.count_app_windows, app_titles.describe_title, virtual_desktop.is_window_on_current_desktop, virtual_desktop
Tests: tests/test_monitors.py::test_classify_identifies_internal_panel_even_when_it_is_not_primary, tests/test_monitors.py::test_classify_falls_back_to_neutral_names_when_technology_query_failed, tests/test_monitors.py::test_resolve_monitor_mention_numbered_screen_declined, tests/test_monitors.py::test_plan_move_rect_preserves_relative_offset, tests/test_app_titles.py::test_no_parser_raises_on_garbage, tests/test_virtual_desktop.py::test_manager_is_thread_local_not_shared

## Virtual-desktop awareness
**Decision:** `focus_or_launch_app` counts a window as "already up" only if it is on the current virtual desktop (`is_window_on_current_desktop`). `count_app_windows` deliberately counts across all desktops. Uses the documented `IVirtualDesktopManager` COM interface, thread-local, `CLSCTX_INPROC_SERVER`.
**Why:**
- `SetForegroundWindow` on a window living on another desktop makes Windows switch the user's active desktop to follow it; "open X" must never do that.
- "How many chrome windows" is a system-wide question, so it is unscoped.
- The membership check fails CLOSED (unconfirmed = not on this desktop): worst case is a redundant extra window, versus silently hijacking the user's desktop.
- `virtual_desktop._get_manager` is thread-local: a manager created on one thread and reused on another silently returned False for a window that WAS on the current desktop, indistinguishable from the fail-closed case. It is also generation-stamped: `virtual_desktop.invalidate()` (called by `actions.restart_explorer` once the new shell is up, not when it fails to return) makes every thread rebuild its manager, since one built against a dead shell answers wrongly the same way. Any code that restarts or replaces the shell must call it.
- Exception by design: `focus_vscode_repo` ("go to <repo>") prefers a match on the current desktop but otherwise focuses one on another desktop, accepting the switch because the user asked to navigate. Don't "fix" it for consistency.
**Rejected — don't retry:**
- `CLSCTX_LOCAL_SERVER` — "Class not registered"; it is an in-process server.
- Fail-open exception handler — masked that total failure as "yes, on this desktop" for every window.
- `IVirtualDesktopManagerInternal` (undocumented, used by third-party tools) — same "no reverse-engineered interfaces" stance applies to detection and to moving windows.

## Monitor identification and naming
**Decision:** `monitors.py` names screens by physical type: `QueryDisplayConfig`'s `outputTechnology` via raw `ctypes`, no new dependency. Only `outputTechnology == INTERNAL` (0x80000000) counts as the laptop; every other value is an external, keyed `monitor`, `monitor_2`, ... If the query fails or returns data for only some of the enumerated displays (VM, RDP, odd driver, partial result), the fallback is all-or-nothing: every monitor gets a neutral `screen_1`/`screen_2` key and none is treated as internal (`monitors._classify`). `resolve_monitor_mention` maps "my laptop screen" / "the other screen" to a key and declines numbered screens ("screen 2").
**Why:**
- `EnumDisplayMonitors`' primary flag is not "the laptop": on the reference two-screen machine the EXTERNAL monitor is Windows' primary.
- Enumeration order has no user-facing meaning (it disagrees even with the primary flag, never mind left-to-right), so "screen 2" cannot be honoured.
- A wrong guess is the worst failure: "move this to my monitor" landing on the laptop reads as doing the opposite of the request.
- `resolve_monitor_mention` checks "other" BEFORE the laptop/external words: "my other monitor" said while already on the monitor means the laptop. Checking laptop/external first made it a no-op (real ordering bug found in testing). "Other" is resolved relative to `window_context.foreground_monitor_key()` (the monitor holding the focused window's centre point) and only with exactly two monitors; one monitor is "single", three or more "ambiguous".
- "Numbered" is detected lexically and broadly: any word in `monitors._NUMBER_WORDS` (one..five, 1..5, first..fifth) anywhere in the utterance makes it return `(None, "numbered")`, even when incidental ("move this one to my laptop"). `second` is also in `_OTHER_WORDS`, but that entry is unreachable because the number check runs first. Narrow the check only together with a decision on "the second monitor".
- The monitor list is cached with a 10s TTL (`_CACHE_TTL_SECONDS`), not frozen at import like `apps_registry.APPS`: displays are hot-plugged. No display-change event (needs a message pump); a short TTL is the simpler trade-off for a call made once per candidate window during ranking.
**Rejected — don't retry:** primary-monitor flag as laptop heuristic; guessing laptop vs external when the query fails; interpreting "screen N" by enumeration order.

## Moving the foreground window to a monitor
**Decision:** The ACTIONS/LLM/seed key is `move_to_monitor` (function `actions.move_window_to_monitor`; "move this to my laptop screen"). It reads `monitors.list_monitors(force_refresh=True)`, so a move always sees the live layout; `describe_screen` and `screenshot_full` use the 10s cache. It acts on the foreground window (no app parameter, like `snap_window`). It `SetWindowPos`es into the target's `work_rect` via `monitors.plan_move_rect` (pure, proportional remap preserving relative position/size). A maximized window is restored, moved, then re-maximized. The success phrase is chosen only after re-reading the window's landed monitor and matching the target; any exception restores the original placement and replies failed. A minimized foreground window is declined.
**Why:**
- No key chord means "the laptop" regardless of layout. The reference machine's screens are stacked VERTICALLY and overlap horizontally, so `Win+Shift+Left/Right` is ambiguous and Windows has no Up/Down monitor-move shortcut. This is a deliberate deviation from the simulate-the-OS-shortcut precedent of `switch_desktop`/`snap_window`.
- `SetWindowPos` on a maximized window snaps it back to its original monitor (known multi-monitor trap), hence restore-move-maximize.
- Real race hit in testing: `ShowWindow`/`SetWindowPos` only POST to the target's queue. Maximizing before the reposition landed let Windows pick the monitor from where the window still was, so the sequence reported success while the window stayed put. Fix: `_poll_until` (0.5s budget, 20ms interval) after each step before trusting it.
- `plan_move_rect` is not DPI compensation: the process is DPI-unaware by design, so window, monitor and work rects share one virtualized space. Never call `SetProcessDpiAwareness` process-wide (it would shift every rect `monitors` and `window_context` produce); physical pixels are entered only inside `monitors.physical_pixels()` for screen grabs (see system-actions.md).
- Minimized windows are near-unreachable anyway: minimizing takes OS foreground away, and the iconic sentinel rect maps to no monitor.
**Rejected — don't retry:**
- Synthetic `Win+Shift+Arrow` — geometrically ambiguous here.
- Moving a window to another virtual DESKTOP — spiked (script since removed): `IVirtualDesktopManager::MoveWindowToDesktop` returns `E_ACCESSDENIED` even unelevated, against a window the process doesn't own (Windows Terminal owns console windows here). No keyboard shortcut moves a window between desktops (only Task View drag). `MoveWindowToDesktop`/`GetWindowDesktopId` are declared in `virtual_desktop.py` but never called. The false-positive guard for "move … to next desktop" is in window-context.md.

## Foreground forcing
**Decision:** `_force_foreground` restores a minimized window, then does `AttachThreadInput` (to the foreground window's thread and to the target's) -> `SetForegroundWindow` -> detach (in a `finally`). If any step raises it falls back to a plain `SetForegroundWindow`, and if that also raises, to `BringWindowToTop` as the last resort. It never raises.
**Why:**
- `SetForegroundWindow` refuses to steal focus from an unrelated foreground process (foreground lock) unless the caller recently handled real input; the listener has (it just handled the voice/hotkey trigger), and `AttachThreadInput` is the standard technique.
- `AttachThreadInput` legitimately fails with `(5, 'AttachThreadInput', 'Access is denied.')` against a differently-privileged foreground window (elevated process, secure desktop). That once crashed the whole command; now it degrades to plain `SetForegroundWindow`, then `BringWindowToTop` (worst case: visible, not focused).
**Rejected — don't retry:** a synthetic Alt tap as extra insurance — it fires on whatever window has real focus, and in VS Code and others a lone Alt toggles menu-bar focus, leaving Chrome focused-but-behind VS Code.

## describe_screen speaks a description, not raw data
**Decision:** `describe_screen` speaks cleaned titles from `app_titles.py` (pure per-app parsers: VS Code `[WSL: ...]`/`(Working Tree)` noise, Chrome suffix/unread-count/PWA-without-suffix, Spotify idle-vs-playing, Discord). With no screen named: focused window plus a one-line summary of the other screen. With a screen named: contents grouped by app ("Chrome, two VS Code, and Discord"). The screen is a lexical hint from the raw utterance, not an LLM schema field.
**Why:**
- The first version spoke raw titles/registry keys ("local_disk_d", "main.py (Working Tree) (main.py) - jarvis - Visual Studio Code") and ignored a named screen.
- Parsers are validated against titles captured live and never raise; a parser bug degrades to the raw trimmed title.
- Same precedent as `count_app_windows` (speaks a count, not a registry key): never speak a raw identifier.
- Lexical hint = zero prompt-token cost and identical on fast and LLM paths.
- Screen summaries exclude `Progman`/`WorkerW` (the desktop shell windows): `window_context`'s cloak filter catches most background shell noise but Program Manager is neither cloaked nor a registered app.

## Open gaps
- No UI Automation / Accessibility API: window knowledge comes only from title strings (`app_titles.py`), so Chrome's URL or document text is unreachable. UIA is reachable via `comtypes` loading `UIAutomationCore.dll`, but `IUIAutomationElement` has ~80 methods vs `IVirtualDesktopManager`'s 3, and a wrong hand-written vtable does not raise a catchable error: it calls whatever pointer sits at that offset, a hard crash of the process that must not lose its listener. Revisit only for a concrete need title-based context cannot meet, and only through the `uiautomation` PyPI package (maintained vtable binding), never hand-declared `COMMETHOD`s.
- Numbered screens ("screen 2") are declined, not resolved; three-plus monitors make "the other screen" ambiguous (declined).
- `move_window_to_monitor` and `describe_screen` have no direct unit tests (the race/verify steps were only checked live); covered only indirectly: the `monitors` and `app_titles` pieces, the app-count helpers (`_count_by_app`/`_phrase_app_counts`, via layout-snapshot and briefing tests) and the `move_monitor_*` phrase pools.
