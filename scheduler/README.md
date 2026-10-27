# Scheduler entries

The three Windows Task Scheduler tasks that start and stop Jarvis on
their own. Together they are the *entire* implementation of the "starts
at login, quits on sleep, comes back on wake" behaviour that
`USER_GUIDE.md`'s "States" section draws as a state diagram — **nothing in the
Python code observes power events at all.** If a wake-from-sleep leaves
nothing running, this directory is where to look, not `main.py`.

The *why* (races, the 15s delay, the silent quit, the 2026-09-17 audio
incident) lives in `docs/decisions/control-lifecycle.md`.

## Install

```powershell
.\scheduler\register_tasks.ps1          # add -WhatIf to see what it would do
```

Re-runnable: each task is registered with `/f`, so editing a template and
running it again replaces the live entry. The `{{USER}}`,
`{{JARVIS_DIR}}` and `{{WT_EXE}}` placeholders are filled in at
registration, so the committed XML isn't pinned to one machine's SID and
paths. `schtasks` insists on UTF-16 XML; the script handles that, and the
templates stay UTF-8 so they diff cleanly.

## Files

| File | What it does |
|---|---|
| `register_tasks.ps1` | Fills the XML placeholders and registers the three tasks |
| `jarvis-voice-control.xml` | Task `Jarvis Voice Control`: at logon, runs `wt.exe -F -p Jarvis` |
| `jarvis-quit-on-sleep.xml` | Task `Jarvis Quit On Sleep`: on Kernel-Power **42** (system entering sleep), sets `Local\JarvisSleepQuit`, then runs `jarvisctl.py quit silent` |
| `jarvis-restart-on-wake.xml` | Task `Jarvis Restart On Wake`: on Power-Troubleshooter **1** (resumed), runs `restart_on_wake.ps1` after a 15s delay |
| `restart_on_wake.ps1` | Reruns Jarvis in the terminal it quit from, or opens `wt.exe -F -p Jarvis` if that terminal is gone |
| `../launch.ps1` | The Jarvis terminal profile's command: loops `main.py`; after a sleep-triggered quit, waits on `Local\JarvisWake` and starts a fresh `main.py` in the same window |

## Behaviour at wake

The process still quits the moment sleep begins; a fresh one (new process,
new audio streams, nothing restored, wake-word-armed) starts on wake after
the 15s delay. Only the console carries over. Any exit other than a
sleep-triggered one (`jarvis quit`, a crash, a single-instance stand-down)
ends `launch.ps1` at a prompt.

| Situation at wake | Action |
|---|---|
| No `launch.ps1` running (window closed, or never started that way) | new window, as before |
| `launch.ps1` running, but its Jarvis never quit for sleep (no event 42) | nothing -- it's still running; a new window would only have stood down on the mutex |
| quit for sleep, still tearing down | waits up to 60s for it to reach its wait, then signals it |
| ...and it never gets there | new window, rather than leave nothing running |

## Caveats

- **The lid is never observed.** The chain is lid → Windows initiates
  sleep → Kernel-Power 42 → task. A machine on modern standby, or set to
  "do nothing" on lid close, may never emit event 42, and then none of
  this fires.
- **`StartWhenAvailable` is set on the logon task**, so a missed logon
  launch can fire late — two instances can briefly overlap, which is why
  the single-instance mutex in `main.py` waits rather than exits.
- **These tasks run as the interactive user**, not SYSTEM: Jarvis needs a
  desktop session for the mic, global hotkeys and window management.
- **A paused Jarvis still holds the microphone across a suspend.**
  `jarvis pause` closes the session-listening stream but leaves the
  push-to-talk stream open on purpose, so it is not a way to release the
  capture device before sleeping. The sleep quit is what releases it; if
  that quit never arrives (see the lid caveat), the device stays held for
  the whole suspend.
