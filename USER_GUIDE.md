# Jarvis -- User Guide

What you can say to Jarvis, the states it can be in, and the `jarvis`
command line. Design reasoning lives in `docs/decisions/`; recovery
steps are under Troubleshooting at the end.

## What you can say

Paraphrasing works -- these are representative, not exhaustive. Anything
unrecognized gets a spoken "not sure how to do that yet" instead of
being ignored, and nothing in the current command set is destructive
(nothing deletes, sends, or closes an app without minimizing first).
The one exception is restarting Explorer: any open File Explorer
folder windows close with it, the same as Task Manager's Restart.

**Talking to it**
- "hey jarvis", wait for "Yes, sir?", then speak -- hands-free, for everyday use
- Hold Right Ctrl for about a second (a tap does nothing), speak, let go -- push-to-talk; works in any state, including paused.
- "hey jarvis" works over music, a video or a call -- Jarvis cancels out whatever your computer is playing and listens for your voice underneath it.
- Hold Right Ctrl while it's talking to cut off a long reply and speak immediately
- An unfamiliar phrasing takes a couple seconds longer (local AI fallback) -- it says "One moment, sir" while it thinks; that's normal, not a hang

**Apps** (Chrome, Discord, VS Code, File Explorer, Settings, D: drive, the terminal, Spotify curated by name; anything else in your Start Menu found automatically)
- "open chrome" / "bring up discord" -- brings it forward if open, launches it otherwise
- "open terminal" -- a WSL (Ubuntu) terminal; Jarvis's own window never counts as "the terminal"
- "minimize chrome" / "close discord" -- **"close" always means minimize**, never quits an app
- "maximize chrome"
- "how many chrome windows are open" -- counts across every desktop
- Several windows of the same app open? Name what you're after ("the chrome window with the football stream"), or repeat the command within a few seconds to cycle to the next one
- An app that isn't installed/registered gets an honest decline, never a guess

**Folders** (Downloads, Desktop, Documents, Screenshots, C: drive)
- "open downloads" / "open my documents folder" / "show me my screenshots" / "open C drive" -- brings that folder's window forward, or opens it
- Start with "open" (or "bring up", "show me") and say just the folder's name; other folders aren't registered yet

**Desktops**
- "switch to the next/previous desktop" -- next/previous only, no specific numbers
- "snap this window to the left/right" -- Windows' half-screen snap of whatever has focus (it can't target an app by name; the reply says what it snapped)

**System controls**
- "turn the volume up/down" / "mute"
- "play" / "pause" / "skip this track" / "previous track"
- "play some music" / "put on some music" / "play the song" -- starts Spotify playing, opening it first if needed; never pauses music that's already on
- "lock my computer" -- genuinely locks your screen
- "take a screenshot" -- the screen your focused window is on; "screenshot my laptop screen" / "the monitor" / "the other screen" for a specific one, "both screens" for everything. Saved to Windows' own Screenshots folder (OneDrive's, if Pictures is backed up there)
- "restart windows explorer" / "restart the taskbar" -- what Task Manager's Restart does for Windows Explorer; you have to say "explorer", "taskbar" or "start menu" ("restart my computer" gets a polite no -- it can't restart the PC)

- "open snipping tool" / "take a snip" -- starts Windows' interactive snip (Win+Shift+S)
- "how's my battery" / "how much memory/disk is free" -- system status, read aloud

**Timers and reminders**
- "set a timer for ten minutes", "remind me in an hour to stretch" -- a live countdown shows in the terminal; timers survive a restart (one that came due while Jarvis was off fires on boot)
- "cancel the timer", "how much time is left"

**VS Code**
- "open haystack" / "go to notes" / "open bdk wallet" -- jumps to that repo's window, or opens the repo in VS Code if it isn't open. Named repos: Haystack, notes, bdk wallet, portfolio, jarvis, Djed Solidity, DjedShu, programming bitcoin
- "switch to the crosschain window in vscode" -- any other name only jumps to an already-open window whose title contains it

**Read-only questions**
- "what's playing" / "what song is this" -- Spotify's current track, or an honest "can't tell" if it's paused or idle

**Screens** (laptop + external monitor)
- "what's on my screen" / "what's on my laptop screen" / "what's on the monitor" -- describes it, grouped by app
- "move this to my laptop screen" / "move this to the monitor" -- moves the focused window there, resized to fit
- "move chrome to my laptop screen" / "move vs code from the laptop to the monitor" -- moves that app's window instead; only the screen after "to" counts
- Jarvis's own window is never moved or snapped -- if it has focus, click the window you mean first (or name the app)
- Numbered screens ("screen 2") aren't supported -- say "laptop" or "monitor" instead

**Small talk**
- Greetings, "what time is it", "tell me a joke" -- an in-character reply; genuinely offline, so no weather/news/live search, and it says so rather than making something up
- "thank you" / "thanks" / "okay" get an instant, in-character acknowledgment ("bye" closes the conversation, like "power down"). 
- "open chrome" then "minimize it" -- remembers the last app an action touched, for one turn

**Dictation**
- "take dictation" (inside an open conversation) -- types out whatever you say next, word for word, wherever your cursor is
- "stop dictation" to leave it -- **closing phrases get typed while dictating, not obeyed**, so this is the way out by voice (push-to-talk also works normally as an escape hatch)

## States

- **Wake-word armed** -- resting state, listening for "hey jarvis". After 30 idle minutes it quietly drops into **deep sleep** to save memory (still hears the wake word; a couple seconds slower to respond the first time back).
- **Conversation open** -- opened by "hey jarvis", takes any number of commands until a closing phrase ("power down", "we're done", ...) or ~4 minutes of silence closes it.
- **Paused** -- mic fully off, the real privacy control. Only push-to-talk ("stop listening" / "start listening" while holding Right Ctrl) or the command line can set this.
- **Quit** -- not running at all. Closing the window (✕) also stops it, less cleanly than `jarvis quit`.

```mermaid
stateDiagram-v2
    [*] --> Running : Windows login,\nlaptop wake,\nor "jarvis start"

    state Running {
        [*] --> WakeArmed

        state WakeArmed {
            [*] --> Awake
            Awake --> DeepSleep : 30 min with\nnothing happening
            DeepSleep --> Awake : "hey jarvis"\nor push-to-talk
        }

        state ConversationOpen {
            [*] --> TakingCommands
            TakingCommands --> Dictating : "take dictation"
            Dictating --> TakingCommands : "stop dictation"
        }

        WakeArmed --> ConversationOpen : say "hey jarvis"
        TakingCommands --> WakeArmed : closing phrase\n("power down" etc.)
        ConversationOpen --> WakeArmed : ~4 min of silence

        WakeArmed --> Paused : Right Ctrl + "stop listening"\nor "jarvis pause"
        ConversationOpen --> Paused : Right Ctrl + "stop listening"\nor "jarvis pause"
        Paused --> WakeArmed : Right Ctrl + "start listening"\nor "jarvis resume"
    }

    Running --> [*] : "jarvis quit",\nor system entering sleep

    note right of Running
        Closing the laptop lid quits Jarvis the
        moment sleep begins, and a fresh copy
        starts the moment the system wakes back
        up. Conversation/pause state is NOT
        restored across this -- it comes back
        wake-word-armed, awake.
    end note
```
(GitHub renders this natively; VS Code's Markdown preview needs a Mermaid extension.)

A few things the diagram alone doesn't show:
- On the way into `Running`, Jarvis speaks a short proactive briefing instead of a flat "online" line -- a time-of-day greeting, your battery level if this machine has one, and a plain count of what's already open (and whether that matches what was open when it last shut down cleanly).
- Closing/pausing share one word list ("power down", "stop listening", ...); resuming uses a different one ("start listening", "wake up") -- they aren't interchangeable.
- "hey jarvis" never resumes from Paused, with or without Ctrl -- nothing is listening for it in that state. Only Ctrl + a resume word (or `jarvis resume`) works.
- Saying a "stop" word without Ctrl only closes the conversation; the same word with Ctrl pauses entirely, conversation open or not.

| Colour | State |
|---|---|
| Deep red | Armed |
| Cyan | Conversation open |
| Bright cyan, pulsing | Recording |
| Green | Dictating |
| Amber | Thinking (LLM fallback) |
| Near-black | Low power (deep sleep) |
| Grey | Off duty (paused) |

## `jarvis` command line

`jarvis <command>`, from anywhere (open a new terminal after first setup):

```
jarvis start           # launch it (auto-starts at login/wake too)
jarvis status          # current state, LLM warm/cold, NO MIC SIGNAL if the mic's dead
jarvis stats           # usage counts, per-stage timings, last 20 utterances
jarvis debug [on|off]  # toggle detailed terminal output, no restart needed
jarvis aec [on|off]    # echo cancellation; "off" = system audio pauses "hey jarvis" again
jarvis pause           # mic off, stop listening entirely
jarvis resume          # bring it back
jarvis quit            # stop it completely, with the spoken goodbye
jarvis quit silent     # ...without the goodbye -- used by the sleep-triggered quit
```

## Troubleshooting

- `NO MIC SIGNAL` in `status` means the capture driver is delivering constant digital silence (seen after a long suspend). Restarting Jarvis does **not** fix it, and Windows keeps reporting the mic as fine. In order: (1) Settings -> System -> Sound -> Input, switch the input device away and back; (2) elevated PowerShell: `Restart-Service AudioEndpointBuilder -Force`; (3) disable and re-enable the microphone's driver in Device Manager (Sound, video and game controllers). Then `jarvis quit` and `jarvis start`.
- Wake word does nothing while music plays: check `jarvis status` / `jarvis aec on`. With echo cancellation off, any system audio pauses the wake word; push-to-talk always works.
- After sleep, Jarvis comes back by itself in the same window (see `scheduler/README.md`).