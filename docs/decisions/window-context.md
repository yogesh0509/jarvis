# Window ranking and screen-context gating
Code: window_context.rank_windows, window_context.CycleTracker, window_context.extract_hints, actions.focus_or_launch_app, actions.llm_screen_context, actions.now_playing, transcript_gates._looks_interrogative, transcript_gates._is_dangerous_interrogative_match, transcript_gates._looks_like_a_move_request, transcript_gates._looks_deictic, apps_registry
Tests: tests/test_window_context.py::test_rank_windows_hint_match_dominates_everything_else, tests/test_window_context.py::test_cycle_tracker_does_not_reuse_a_stale_ranking_within_the_window, tests/test_window_context.py::test_cycle_tracker_expires_after_the_window_elapses, tests/test_main.py::test_looks_interrogative_false_for_commands_including_polite_ones, tests/test_main.py::test_is_dangerous_interrogative_match_excludes_query_shaped_actions, tests/test_main.py::test_looks_like_a_move_request, tests/test_main.py::test_looks_deictic_false_for_ordinary_commands_that_reach_the_llm

## Ranking candidate windows
**Decision:** when several windows of one app match, `window_context.rank_windows` sorts by a lexicographic tuple: (1) title-hint matches from the spoken words (`extract_hints`), (2) not minimized, (3) on the monitor currently in use, (4) Z-order as recency. Generic across every registered app. Repeating the same request within 12s (`CycleTracker.CYCLE_WINDOW_SECONDS`) cycles to the next-best candidate instead of asking a clarifying question aloud.
**Why:**
- `focus_or_launch_app` used to focus whatever `EnumWindows` listed first, with no notion of monitor, recency or spoken disambiguation.
- Z-order is maintained by activation, so topmost-match is a free MRU proxy with no message-pump or event-hook machinery.
- A tuple, not a weighted sum: a hint you spoke must always win, and there are no weights to mis-tune.
- The candidate list is FROZEN on the first request of a cycle and never re-ranked on a repeat. Focusing a window changes its Z-order, so re-ranking would put the just-focused window back on top and "the other one" would oscillate between the same two forever.
- DWM cloaking (`window_context._DWM_CLOAKED`) marks windows on other virtual desktops AND suspended/ghost UWP windows that are `IsWindowVisible` but show nothing (Settings/Input Experience host windows). `rank_windows` does NOT use it (it is not in the score tuple); it is a filter signal for `actions._describe_screen_entries` so describe_screen skips ghost windows. `virtual_desktop.is_window_on_current_desktop` stays the fail-closed authority for the cross-desktop question, and `actions._find_app_windows` (used by `focus_or_launch_app`) relies on that alone.
- `foreground_monitor_key` guards `GetForegroundWindow` returning 0 or a stale handle (win32gui throws on both; this crashed the listener thread once).
- Ranking and cycling run only when more than one window of the app is on the current desktop; a single window or a fresh launch uses `windows[0]`, and hints never decide launch vs focus. The app's own name/exe stem is stripped from hints, and a hint token present in every candidate title is dropped as non-discriminating. The cycle key is `(app_key, frozenset(hint_tokens))` on one module-level tracker shared by all apps, so a different hint or app starts a fresh cycle.
- `EnumWindows` order = Z-order (topmost/most recent first) is observed, undocumented behaviour; re-verify if ranking ever looks stale.
**Rejected — don't retry:** taking `windows[0]`; re-ranking on each repeat; asking a spoken clarifying question.

## Interrogative guard: a question is not its imperative twin
**Decision:** `transcript_gates._is_dangerous_interrogative_match` checks the RESOLVED action (so it covers the LLM path too) against first-word openers (`_INTERROGATIVE_OPENERS`: is/are/am/was/were/does/did/do/what/what's/whats/which/who/who's/whos/where/when/why/how). Actions in `_QUERY_SHAPED_ACTIONS` (describe_screen, now_playing, count_app_windows, list_timers, system_status, none, no_match, start_dictation) are exempt. Two stages: (1) a fast-path match that trips the guard is DISCARDED, so the utterance still gets the LLM fallback; (2) the final pre-dispatch check on the RESOLVED action (fast-path or LLM) DECLINES aloud (`declined_question`, stat "interrogative") if a non-query action still sits behind a question opener. The LLM rescue therefore only helps when it returns a query-shaped action, `none` or `no_match`.
**Why:**
- All side-effecting action seeds are imperatives (question-form seeds belong to the query-shaped actions the guard exempts), and the same phrase asked as a question sits close in embedding space. Measured false dispatches: "is chrome open" -> focus chrome 0.931, "is discord minimized" -> minimize discord 0.932, "is my computer locked" -> lock_workstation 0.870, "how many chrome windows do i have open right now" -> focus chrome 0.803 (stole a real `count_app_windows` query the LLM resolves correctly).
- "what's playing" resolved to `media_play_pause` at 0.868 and "what song is this" to `media_previous_track` at 0.831: asking would have paused/rewound the music. The guard plus new seeds both had to land before `now_playing` shipped.
- Discarding rather than declining lets the LLM rescue the genuine query.
- `_QUERY_SHAPED_ACTIONS` is a hand-maintained allowlist with no sync test against `actions.ACTIONS`: any new action that ANSWERS a question (describe_*, count_*, list_*, status, now_playing style) must be added, or it is declined whenever the user phrases it as a question.
- All three gates (`_looks_interrogative`, `_looks_like_a_move_request`, `_looks_deictic`) match whole whitespace-split tokens after edge-punctuation stripping, not substrings: "moving" does not trip the move guard, and a word glued to punctuation mid-sentence ("this,") does not match.
**Rejected — don't retry:** adding can/could/would/will to the opener list — those are the matcher's own seeded polite requests ("can you open chrome for me") and must keep dispatching; it would have broken two of its highest-confidence real seeds. Declining outright (loses the LLM rescue).

## Move vs switch_desktop guard
**Decision:** if the resolved action is `switch_desktop` and the transcript contains "move" (`_looks_like_a_move_request`), decline. A move whose destination names a physical screen ("move this window to my laptop") was already rerouted to `move_to_monitor` (screens-windows.md), so only desktop moves reach this guard.
**Why:** "move this to the next desktop" resolves to `switch_desktop:next` at 0.940. No action moves a window across desktops (see screens-windows.md: `MoveWindowToDesktop` is access-denied), so unguarded it switches the user's desktop and leaves the window behind with no error. Ships regardless of whether a move-to-desktop action ever exists.

## Spotify registry entry and now_playing
**Decision:** Spotify is a hand-curated `apps_registry` entry (like `terminal`). `window_class` is `Chrome_WidgetWin_1` (CEF, shared with Chrome/Discord/VS Code), so `_matches_app`'s exe-name check is what disambiguates it. It launches via the `spotify:` URI (`start spotify:`). `now_playing` reads Spotify's window title ("Artist - Track" only while playing); paused and nothing-queued are indistinguishable from the title, so both give the same honest "can't tell" reply.
**Why:** this machine has the MSIX/Store build (`SpotifyAB.SpotifyMusic`), invisible to `app_discovery.py`'s Start Menu `.lnk` scan.
**Rejected — don't retry:** launching via the `WindowsApps\Spotify.exe` stub — it resolves to `SpotifyMigrator.exe`, not the client; guessing paused vs idle.

## Screen context in the LLM prompt, gated on deixis
**Decision:** `actions.llm_screen_context()` (terse plain text for the model) is injected only when `transcript_gates._looks_deictic` finds one of this/that/it/here/current/focused/screen/window/looking in the utterance. It is merged into the SAME second system message `context_app` already uses, never a third message.
**Why:**
- `state["last_app"]` only remembers the last app an action touched, not what the user is looking at, so "minimize this"/"what's this page about" could not resolve.
- Cost, measured with an interleaved A/B (n=12/arm so machine-load drift hits both sides): median 2.02s -> 2.53s, min-to-min +0.49s for a ~25-token line, matching ~50 tok/s prefill. Hence the gate.
- Validated: every genuine deictic phrasing fires; ordinary commands that reach the LLM do not. A few spurious fires ("skip this track") are seeded fast-path commands that never reach the LLM, so they cost nothing.
- llama-cpp-python's KV-prefix reuse keys off the stable FIRST system message staying in position; extra messages multiply distinct prefixes for no gain.
**Rejected — don't retry:** always injecting screen context; a new LLM schema field for the screen (zero-token lexical hints are used instead); a third system message.

## Open gaps
- The interrogative guard checks only the first word; it is a cheap high-precision signal, not a question detector (mid-sentence questions slip through).
- `_DEICTIC_WORDS` is hand-picked; a deictic phrasing outside the list gets no screen context.
