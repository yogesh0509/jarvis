# Named places: repos, folders, the WSL terminal, play-music
Code: places.resolve, places.find_repo, places.REPOS, places.FOLDERS, places.FOLDER_APPS, places.repo_launch_command, actions.focus_vscode_repo, actions._focus_or_open_repo, actions._repo_windows, actions._REPO_OPEN_TIMEOUT, app_titles.vscode_root, actions.play_music, actions._own_terminal_window, actions._matches_app, actions.parse_fast_path_intent, apps_registry.APPS, intent_matcher.INTENTS, intent_matcher.MatchResult
Tests: tests/test_places.py::test_resolve_names_a_place, tests/test_places.py::test_resolve_leaves_everything_else_to_the_matcher, tests/test_places.py::test_no_existing_seed_phrase_is_captured_by_a_place, tests/test_places.py::test_folders_are_registered_apps_but_never_shown_to_the_llm, tests/test_places.py::test_terminal_launches_the_wsl_profile, tests/test_state_machine.py::test_a_named_place_dispatches_without_the_matcher_or_the_llm, tests/test_actions.py::test_named_repo_focuses_its_own_window_not_a_file_of_the_same_name, tests/test_actions.py::test_named_repo_opens_in_vscode_when_no_window_has_it, tests/test_actions.py::test_an_unlisted_repo_name_still_only_focuses_and_never_launches, tests/test_actions.py::test_play_music_leaves_a_playing_spotify_alone, tests/test_actions.py::test_play_music_retries_while_a_starting_spotify_ignores_it, tests/test_actions.py::test_the_hud_s_own_terminal_window_is_never_an_app_match, tests/test_registry_sync.py::test_fast_path_only_actions_have_seeds, tests/test_app_titles.py::test_vscode_root_is_the_workspace_folder

## Places are an exact name lookup before the matcher
**Decision:** `places.resolve` runs in `main`'s transcript handler before `matcher.match`. It accepts optional lead words (hey jarvis / can you / please), an open verb, then, after dropping filler (my, the, folder, repo, in vs code...), exactly one name from `REPOS` or `FOLDERS`. A hit becomes a synthetic `MatchResult(label, 1.0, None)` with label `focus_vscode_repo:<key>` or `focus_or_launch_app:<key>`, so the off-duty check, guards, HUD line, stats and dispatch are the ordinary fast path and the embedder is skipped. "go to"/"switch to" resolve repos only. No LLM prompt, enum, Whisper hotword or seed carries a place name.
**Why:**
- The log showed names as the commonest unmet request: "open haystack", "open notes" and "open game of thrones" got no match, and "open vdk wallet" opened a bare VS Code after a 9s LLM call.
- Measured on the real embedder, sibling names collide above the 0.80 threshold: "open c drive" vs "open d drive" 0.86, "open see drive" -> D drive 0.89, "open screenshots" vs "take a screenshot" 0.87, "open documents" vs "open word" 0.85, "open my notes" vs "take a note" 0.83. Seeds would misroute paraphrases; an exact lookup cannot.
- It costs nothing at runtime: no seed embeddings at load (about 25ms each), no prompt tokens, and the persisted KV cache stays valid.
- Whisper writes "C drive" as "see drive"/"sea drive"; those and the logged "vdk wallet" are explicit aliases.
- "go to desktop" is virtual-desktop vocabulary, which is why folders need an open verb.
**Rejected — don't retry:**
- Fuzzy-matching the name in `resolve` — "d drive" scores 0.86 against "c drive" and would steal the D-drive seed.
- Putting folder keys in `apps_registry._CURATED_APPS` — that list is the LLM's app enum: prompt growth, a cold KV re-prefill, and more forced picks on noise.
- Accepting a bare name with no verb — a bare "bdk" from near-silence dispatched three times (transcription.md).
- Repo names as Whisper hotwords or LLM prompt examples — see transcription.md and llm-latency.md.

## Repos: focus the window, else open it
**Decision:** `focus_vscode_repo` first asks `places.find_repo` (exact after normalizing; key, alias or folder name; also reached from the LLM's free-text `repo`). A known repo matches windows whose `app_titles.vscode_root` (the title's workspace-folder segment) equals the entry's `folder`, on any desktop. With none it runs the fixed `repo_launch_command` (`Code.exe --folder-uri <uri>`) and reports `ok` only once such a window exists (`_REPO_OPEN_TIMEOUT`, 20s), else `failed`. Any other name keeps the substring/fuzzy focus-only path and never launches.
**Why:**
- URIs are copied from VS Code's own recent list (`%APPDATA%\Code\User\globalStorage\storage.json`); most repos live in WSL (`vscode-remote://wsl+ubuntu-24.04/...`).
- Substring matching is too loose once a miss launches something: "notes" is in the title of any window editing a file called notes.
- Verified live: an unopened WSL repo had a window titled with its folder after 1.8s, in the foreground; a repeat request focused it in 10ms.
- `ELECTRON_RUN_AS_NODE=1` (set inside VS Code's extension host) makes `Code.exe` run as Node and open nothing. Test launches from a clean shell, not from an agent running inside VS Code.

## Folders are registry entries
**Decision:** `places.FOLDER_APPS` (Explorer `CabinetWClass`, a `title_contains`, and `explorer.exe shell:<name>` or `C:\`) is merged last into `apps_registry.APPS`, so `focus_or_launch_app` treats a folder like `local_disk_d`. Folder keys are not in `CURATED_APP_KEYS`. After a folder, `main` records `last_app` as `file_explorer`.
**Why:**
- `shell:` names follow OneDrive's relocation of Desktop, Documents and Pictures (the reason `actions._screenshots_dir` exists).
- Merged last, a folder window still resolves to `file_explorer` first, so describe_screen and layout summaries keep their wording.
- The LLM's enum has no folder key; given one as Context it could not name the app back for "minimize it".
- Verified live: each folder opened in about 1.3s titled "<Name> - File Explorer"; a repeat was `no_effect`.

## "Terminal" is a WSL shell, never the HUD
**Decision:** `_matches_app` rejects `_own_terminal_window()` for every app: `GetAncestor(GetConsoleWindow(), GA_ROOTOWNER)`, the Windows Terminal window hosting Jarvis's own console. The `terminal` entry launches `wt.exe -p Ubuntu-24.04`.
**Why:**
- The HUD is itself a `WindowsTerminal.exe` window running PowerShell, so "open terminal" found it on the current desktop and raised it instead of opening a shell, and "minimize the terminal" minimized the HUD.
- A WSL tab cannot be told from another profile by title (the shell sets it, e.g. "~"), so the one known non-shell window is excluded instead of WSL ones being recognised.
- The profile is named so a changed Windows Terminal default cannot turn "terminal" into PowerShell.
- Verified live inside a Windows Terminal window: the hosting window was excluded and the other two matched; the launch started `wsl.exe` in a new window on the current desktop.
- Consequence: describe_screen and the layout summary now name the HUD by its title, not as "the terminal".

## play_music is fast-path only
**Decision:** `play_music` (seeds "play some music", "play music", "put on some music", "play music on spotify") launches Spotify if it has no window, posts `WM_APPCOMMAND` / `APPCOMMAND_MEDIA_PLAY` to Spotify's own window up to four times, and is `ok` only when the title shows a track; already playing is `no_effect`. It is absent from `llm_intent._ACTION_NAMES` (`FAST_PATH_ONLY` in `tests/test_registry_sync.py`). "play music" moved here from `media_play_pause`, whose seeds are now bare play/pause.
**Why:**
- The log showed "open spotify" followed by "play the song"/"play the music" four times.
- The media key toggles (it would pause a playing Spotify) and goes to whichever app holds the media session; command 46 never toggles and is addressed. Verified live: the title became a track in 0.1s, and a second call was `no_effect`.
- Shown to the LLM it would grow the prompt, force a cold KV re-prefill, and give noise an audible action to land on ("go" and "home" were both forced to Spotify).
- Embedder check: "play the song", "play something" and "put some music on" hit `play_music`; "play", "pause the music", "stop the music", "resume the music" and "pause spotify" stay on `media_play_pause`.

## Open gaps
- `play_music` with Spotify not running is covered by tests only; it was not run live.
- The tables are hand-maintained: a moved or renamed repo needs its `uri` and `folder` edited.
- `app_titles.vscode_root` assumes VS Code's default `window.title`; a custom one makes every known repo look closed, so each request re-launches (VS Code turns that into a focus) and then reports `failed` at the timeout.
- "music"/"song" phrasings start Spotify even when the paused media is a browser video; bare "play" still toggles that.
- An unlisted place ("open game of thrones") still falls through to the LLM and is declined.
