"""
Spoken and printed phrasing as pools of variants, not fixed strings: one canned reply per outcome
read as robotic. Deliberately plain (no jokes); about 70% of the variants carry "sir". The one
exception is the boot briefing's time-of-day greeting (briefing_greeting_*, actions.morning_briefing).
pick() never returns the same variant twice in a row for a key. This is the one file to change for
wording or tone.

Decisions: docs/decisions/voice-replies.md
"""

import random

import hud

_last_choice: "dict[str, str]" = {}

PHRASES = {
    # --- app focus / launch -----------------------------------------
    "app_not_registered": (
        'I don\'t have "{app}" registered, sir.',
        'Nothing registered under "{app}".',
        'I don\'t know "{app}", sir -- it\'s not in the registry.',
        '"{app}" isn\'t one I have on file.',
    ),
    "focus_already_here": (
        "Already up on this desktop, sir -- bringing it forward.",
        "It's already here. Bringing it forward.",
        "That one's on this desktop, sir. Front and centre.",
        "Already open here -- raising it now.",
    ),
    "focus_other_desktop": (
        "That's open on another desktop, sir -- opened a fresh one here instead.",
        "There's one on another desktop, so I've started a new one here.",
        "Found it elsewhere, sir. Fresh instance on this desktop.",
    ),
    "focus_launched": (
        "Wasn't running. Fired it up for you.",
        "Not running, sir -- starting it now.",
        "Opening it up.",
        "It wasn't open. Launching, sir.",
    ),
    "focus_launched_no_window": (
        "Told it to open, sir, but I haven't spotted its window yet.",
        "Launch sent. No window from it yet, sir.",
        "It's starting -- nothing on screen from it so far.",
    ),
    # --- window management ------------------------------------------
    "minimize_ok": (
        "Out of your way, sir.",
        "Tucked away.",
        "Minimised.",
        "Gone, sir.",
        "Out of sight.",
    ),
    "minimize_nothing": (
        "That's not open on this desktop, sir -- nothing to minimise.",
        "Nothing of that open here to minimise.",
        "Not on this desktop, sir. Nothing to put away.",
    ),
    "maximize_ok": (
        "Full screen, sir.",
        "Filling the screen now.",
        "There you are.",
        "Maximised.",
    ),
    "maximize_nothing": (
        "That's not open on this desktop, sir -- nothing to maximise.",
        "Nothing of that open here to bring up.",
        "Not on this desktop, sir.",
    ),
    "vscode_no_window": (
        "I don't see a VS Code window open for {repo}, sir.",
        "No VS Code window for {repo} that I can find.",
        "Nothing open in VS Code for {repo}, sir.",
    ),
    "vscode_opening": (
        "Opening {repo} in VS Code, sir.",
        "Wasn't open -- bringing up {repo} now.",
        "Starting up {repo} for you.",
    ),
    "vscode_open_no_window": (
        "I've asked VS Code for {repo}, sir, but its window hasn't appeared yet.",
        "Told VS Code to open {repo} -- nothing on screen from it so far.",
    ),
    "vscode_switching": (
        "Switching to {repo}, sir.",
        "Bringing up {repo}.",
        "That'll be {repo}.",
        "Over to {repo}, sir.",
    ),
    # --- desktops ---------------------------------------------------
    "switch_desktop": (
        "Switching to the {direction} desktop, sir.",
        "Moving {direction}.",
        "The {direction} desktop, sir.",
        "On our way {direction}.",
    ),
    "snap": (
        "Snapped {direction}, sir.",
        "Over to the {direction}.",
        "To the {direction}, sir.",
        "Snapped {direction}.",
    ),
    "snap_app": (
        "Snapped {app} {direction}, sir.",
        "Sent {app} to the {direction}.",
        "Done -- {app} is on the {direction}, sir.",
    ),
    "own_window_focused": (
        "My own window has focus, sir -- click the one you mean first.",
        "That's me in focus, sir. Click the window you mean, then ask again.",
        "I'd only be moving myself, sir -- click the window you mean first.",
    ),
    # --- media / system ---------------------------------------------
    "volume_up": ("Turning it up, sir.", "Up it goes.", "Louder, sir.", "Raising the volume."),
    "volume_down": ("Turning it down, sir.", "Down a little.", "Quieter, sir.", "Bringing it down."),
    # An exact amount was applied; {percent} is the resulting level, spoken back because a relative
    # step or a clamp at 0/100 can differ from what was asked.
    "volume_at": (
        "{percent} percent, sir.",
        "Volume's at {percent} percent now.",
        "There you go -- {percent} percent.",
        "{percent} percent.",
    ),
    # The volume endpoint couldn't be reached (no default device or COM failure); distinct from "no
    # amount said", which just takes the key-tap path.
    "volume_unavailable": (
        "I can't get an exact level right now, sir.",
        "No exact control over the volume right now, sir.",
        "Can't read the volume just now.",
    ),
    "mute": ("Silenced, sir.", "Muted.", "Sound off.", "Quiet now, sir."),
    "play_pause": ("There you go.", "Done, sir.", "Toggled.", "Right away."),
    "music_playing": ("Music's on, sir.", "Playing now.", "There you are -- Spotify's playing.", "On it goes."),
    "music_already_playing": (
        "Spotify's already playing, sir.",
        "It's already playing.",
        "Music's already on, sir.",
    ),
    "music_no_spotify_window": (
        "I started Spotify, sir, but it hasn't come up yet.",
        "Spotify's been told to open -- no sign of it so far.",
    ),
    "music_not_started": (
        "Spotify's open, sir, but nothing started playing.",
        "I pressed play and Spotify stayed quiet, sir.",
        "Spotify's up, but I can't get it to play.",
    ),
    "next_track": ("Skipping ahead, sir.", "Next one.", "Moving on.", "Ahead we go."),
    "prev_track": ("Going back a track, sir.", "Back one.", "Previous track, sir.", "Rewinding."),
    "lock": ("Locking up, sir.", "Locking the machine.", "Securing it now, sir."),
    "restart_explorer_ok": (
        "Explorer's back up, sir.",
        "Restarted -- the taskbar's back.",
        "Done, sir. Explorer's been restarted.",
    ),
    "restart_explorer_unclear": (
        "I can restart Explorer, sir, but not the machine itself.",
        "Only Explorer's within my reach, sir -- not a full restart.",
    ),
    "restart_explorer_failed": (
        "Explorer wouldn't stop, sir -- nothing's changed.",
        "Couldn't restart Explorer, sir. It's still running as it was.",
    ),
    # Said with no taskbar on screen -- so it says how to get it back.
    "restart_explorer_not_back": (
        "Explorer hasn't come back, sir. Control, Shift, Escape, then run explorer.",
        "The taskbar's not back yet, sir -- Task Manager can run explorer for you.",
    ),
    # --- counts -----------------------------------------------------
    "count_none": ("None open right now, sir.", "Nothing open at the moment.", "Not one, sir."),
    "count_one": ("One window open, sir.", "Just the one.", "A single window, sir."),
    "count_many": ("{count} windows open, sir.", "{count} of them.", "{count} windows, sir."),
    "screen_unknown": (
        "I can't tell what's in focus right now, sir.",
        "Nothing I can make out has focus at the moment.",
        "I'm not seeing a usable window in focus, sir.",
    ),
    "screen_summary_known": (
        'You\'re on {app}, sir -- "{title}", on {monitor}.',
        'That has your attention: {app}, "{title}", on {monitor}.',
        'That\'s {app}, sir: "{title}", on {monitor}.',
    ),
    "screen_summary_unknown": (
        'Something called "{title}" has focus, sir -- on {monitor}, though I don\'t have it registered.',
        'I see "{title}" in focus, on {monitor} -- not one of my registered apps, sir.',
        'You\'re looking at "{title}", sir, on {monitor} -- unregistered, so I can\'t say much more.',
    ),
    "screen_other_summary": (
        "Over on {monitor}: {summary}.",
        "Meanwhile, {monitor} has {summary}.",
        "And on {monitor}, {summary}.",
    ),
    "screen_named_summary": (
        "Over on {monitor}: {summary}.",
        "On {monitor}, sir: {summary}.",
        "That's {monitor} for you: {summary}.",
    ),
    "screen_empty": (
        "Nothing open on {monitor} right now, sir.",
        "Nothing's showing on {monitor} at the moment.",
        "I don't see anything on {monitor}, sir.",
    ),
    "screen_unnamed": (
        "I can't tell which screen you mean, sir -- try 'laptop' or 'monitor'.",
        "That screen doesn't have a name I recognise, sir -- laptop or monitor works, though.",
        "I don't have a name for that one, sir. Laptop, or monitor?",
    ),
    "screen_ambiguous": (
        "I'm not sure which screen you mean, sir -- try naming it, like 'the monitor' or 'my laptop'.",
        "There's more than one 'other' screen, sir -- could you be specific?",
        "Which one, sir? Name it and I'll have a look.",
    ),
    "screen_single": (
        "There's only the one screen, sir.",
        "Just the one screen here, sir -- nowhere else to look.",
        "I've only got the one screen to report on, sir.",
    ),
    "now_playing_track": (
        "That's {track}, sir.",
        "You've got {track} on, sir.",
        "Playing now: {track}.",
    ),
    "now_playing_unknown": (
        "Spotify's open, sir, but I can't tell what's queued up.",
        "It's open, but nothing seems to be playing right now, sir.",
        "Spotify's up, sir, but it doesn't look like anything's playing.",
    ),
    "now_playing_not_open": (
        "Spotify's not open, sir.",
        "I don't see Spotify running, sir.",
        "Nothing's playing -- Spotify isn't open, sir.",
    ),
    "now_playing_no_spotify": (
        "I don't have Spotify registered, sir.",
        "Spotify isn't something I have on file, sir.",
    ),
    "move_monitor_ok": (
        "Over on {monitor} now, sir.",
        "Sent it to {monitor}.",
        "There it is, on {monitor}, sir.",
    ),
    "move_monitor_app_ok": (
        "Sent {app} to {monitor}.",
        "Moved {app} over to {monitor}, sir.",
        "Done -- {app} is on {monitor} now, sir.",
    ),
    "move_monitor_app_missing": (
        "I don't see {app} open on this desktop, sir.",
        "There's no {app} window here to move, sir.",
        "Nothing to move, sir -- {app} isn't open on this desktop.",
    ),
    "move_monitor_already_there": (
        "That's already on {monitor}, sir.",
        "It's already there -- on {monitor}.",
        "Nowhere to send it, sir -- it's on {monitor} already.",
    ),
    "move_monitor_unnamed": (
        "I can't tell which screen you mean, sir -- try 'laptop' or 'monitor'.",
        "That screen doesn't have a name I recognise, sir -- laptop or monitor works, though.",
        "I don't have a name for that one, sir. Laptop, or monitor?",
    ),
    "move_monitor_unclear": (
        "I'm not sure which screen you mean, sir -- try naming it, like 'the monitor' or 'my laptop'.",
        "Which screen, sir? Name it and I'll send it over.",
        "Not sure where to send it, sir -- laptop, or monitor?",
    ),
    "move_monitor_single": (
        "There's only the one screen, sir -- nowhere else to send it.",
        "Just the one screen here, sir.",
        "Nowhere else to put it, sir -- only the one screen.",
    ),
    "move_monitor_minimized": (
        "That one's minimised, sir -- nothing to move.",
        "It's tucked away already, sir -- I'd need it visible first.",
        "Can't move a minimised window, sir.",
    ),
    "move_monitor_failed": (
        "That didn't take, sir -- it's still where it was.",
        "Something went wrong there, sir -- it didn't move.",
        "No luck moving that one, sir.",
    ),
    "move_monitor_no_window": (
        "I can't tell what's in focus right now, sir.",
        "Nothing I can make out has focus at the moment.",
        "I'm not seeing a usable window in focus, sir.",
    ),
    # --- conversation / meta ----------------------------------------
    "session_open": ("Yes, sir?", "Sir?", "Go ahead, sir.", "Listening.", "With you, sir."),
    "thinking": (
        "One moment, sir.",
        "Working on it.",
        "Let me think.",
        "Give me a second, sir.",
        "Checking now.",
    ),
    "no_match": (
        "I'm not sure how to do that yet, sir.",
        "That's outside what I can do so far.",
        "I don't have anything for that yet, sir.",
        "Not something I know how to do.",
    ),
    "unknown_action": (
        "I understood that as something to do, sir, but I'm not sure how to actually do it yet.",
        "I follow what you mean, sir -- I just don't have a way to do it.",
        "That parses, but there's nothing wired up behind it yet, sir.",
    ),
    "off_duty": (
        "I'm off duty right now, sir.",
        "Mic's off at the moment, sir.",
        "Standing down right now -- you'll have to bring me back first.",
    ),
    "desktop_number_declined": (
        "I can only switch to the next or previous desktop for now, sir, not a specific number.",
        "Next or previous only, sir -- I can't jump to a numbered desktop yet.",
        "I don't do numbered desktops yet, sir. Next and previous, though.",
    ),
    "declined_question": (
        "That sounded like a question, sir, not a command -- I've left it alone.",
        "That read as a question to me, sir, so I didn't act on it.",
        "Sounded like you were asking, not telling, sir. Nothing done.",
    ),
    "move_window_declined": (
        "I can't move a window to another desktop yet, sir -- only switch which one you're viewing.",
        "Moving a window between desktops isn't something I can do yet, sir.",
        "I don't have a way to send a window to another desktop yet, sir -- only switch to it.",
    ),
    "dictation_start": (
        'Go ahead, sir -- typing whatever you say. Say "stop dictation" when you\'re done.',
        'Dictating now, sir. "Stop dictation" when you\'ve finished.',
        'Ready when you are -- everything goes to the keyboard until you say "stop dictation".',
    ),
    "dictation_stop": ("Ending dictation, sir.", "Dictation off.", "Stopping there, sir."),
    "dictation_declined": (
        'Say "hey jarvis" first, sir -- dictation needs an open conversation.',
        "I'd need an open conversation for that, sir.",
    ),
    "session_close": (
        "Going quiet, sir.",
        "Standing by.",
        "I'll be here, sir.",
        "Closing up.",
    ),
    # Spoken when a session closes itself after the idle timeout; separate from "session_close" so it
    # can say why.
    "session_timeout": (
        "Quiet for a while, sir -- I'll close up.",
        "Nothing for a few minutes, sir. Closing the conversation.",
        "I'll stand by, sir -- say \"hey jarvis\" when you need me.",
    ),
    "pause": ("Going quiet, sir.", "Mic off, sir.", "Standing down."),
    "resume": ("Back online, sir.", "Listening again.", "Back with you, sir."),
    # "wake up"/"start listening" are ordinary mid-conversation phrases (enable_listening seeds); when
    # nothing was paused, acknowledge instead of a full resume.
    "already_listening": (
        "Already listening, sir.",
        "I'm right here, sir.",
        "Never stopped, sir.",
    ),
    "sleep": (
        "Easing into low power mode, sir.",
        "Powering down the heavy circuits, sir.",
        "Going into low power. Say the word whenever.",
    ),
    "wake_up": ("Back at full power, sir.", "Full power, sir.", "Everything's back up."),
    "boot": (
        "Online and at your service, sir.",
        "All systems nominal, sir.",
        "Up and running, sir.",
    ),
    "shutdown": ("Powering down. Goodbye, sir.", "Shutting down, sir.", "Goodbye, sir."),
    "stumbled": (
        "Sorry, sir, I stumbled on that one.",
        "Something went wrong there, sir.",
        "That didn't go to plan, sir. Picking back up.",
    ),
    "audio_trouble": (
        "Couldn't get a word out there, sir -- audio output seems to be having trouble.",
        "Something's wrong with the audio output, sir.",
    ),
    # One-shot boot diagnostic (main.py): the mic input level is high enough to plausibly clip speech;
    # {percent} is the measured level.
    "input_level_high": (
        "Sir, your microphone input level looks quite high, around {percent} percent -- that can clip speech and come through as garbled words.",
        "Your mic input is sitting around {percent} percent, sir -- worth turning it down a little if I keep mishearing you.",
    ),
    # --- timers -------------------------------------------------------
    "timer_set": (
        "{duration} on the clock, sir.",
        "Timer set for {duration}.",
        "You've got {duration}, sir.",
        "{duration}, starting now.",
    ),
    "timer_no_duration": (
        "I didn't catch how long, sir -- try an amount of time, like 'ten minutes'.",
        "How long should I set it for, sir?",
        "Didn't catch a duration there, sir.",
    ),
    "timer_done_unlabeled": (
        "Time's up, sir.",
        "That's your timer, sir.",
        "Timer's done.",
    ),
    "timer_done_labeled": (
        "Reminder, sir: {label}.",
        "Time to {label}, sir.",
        "Sir -- {label}.",
    ),
    "timer_overdue_prefix": (
        "Sorry for the delay, sir --",
        "This one's a bit late, sir --",
    ),
    "timer_cancelled": (
        "Cancelled, sir.",
        "Timer's off.",
        "Done -- that timer's cancelled, sir.",
    ),
    "timer_none_to_cancel": (
        "No timer running, sir.",
        "Nothing to cancel, sir.",
        "There's nothing set, sir.",
    ),
    "timer_list_none": (
        "No timers running, sir.",
        "Nothing on the clock, sir.",
    ),
    "timer_list_one": (
        "{duration} left, sir.",
        "{duration} remaining on your timer, sir.",
    ),
    "timer_list_many": (
        "{count} timers running, sir -- the next one's in {duration}.",
        "{count} on the clock, sir; soonest is {duration} out.",
    ),
    # --- system status --------------------------------------------
    "system_status": (
        "{summary}, sir.",
        "Sir -- {summary}.",
        "{summary}.",
    ),
    "system_status_no_battery": (
        "No battery detected, sir -- looks like a desktop.",
        "I'm not finding a battery to report on, sir.",
    ),
    # --- proactive briefing (boot only, see actions.morning_briefing) --
    "briefing_greeting_morning": (
        "Good morning, sir.",
        "Morning, sir.",
        "Good morning.",
    ),
    "briefing_greeting_afternoon": (
        "Good afternoon, sir.",
        "Afternoon.",
        "Good afternoon to you, sir.",
    ),
    "briefing_greeting_evening": (
        "Good evening, sir.",
        "Evening, sir.",
        "Good evening.",
    ),
    "briefing_greeting_night": (
        "Still up, sir?",
        "Online, sir -- burning the midnight oil.",
        "Evening, sir. Late one.",
    ),
    # {summary} is a noun phrase of varying number, so every variant uses a verb that needn't agree
    # with it ("got", or "is" only after "there's") rather than risk "{summary} are/is open".
    "briefing_layout_current": (
        "You've got {summary} open, sir.",
        "There's {summary} open right now.",
        "Sir, you've got {summary} open at the moment.",
    ),
    "briefing_layout_unchanged": (
        "You've still got {summary} open, sir -- right where you left them.",
        "Still got {summary} open, exactly where you left them.",
        "Sir, {summary} -- still open, right where you left them.",
    ),
    # --- screenshots --------------------------------------------------
    "snip_tool_opened": (
        "Go ahead and select the area, sir.",
        "There you go -- select what you'd like, sir.",
        "Ready when you are, sir.",
    ),
    "screenshot_saved": (
        "Saved, sir.",
        "Got it -- saved to your screenshots, sir.",
        "There you go, sir.",
    ),
    "screenshot_saved_screen": (
        "Saved {monitor}, sir.",
        "Got {monitor} -- it's in your screenshots.",
        "There you go, sir -- {monitor}, saved.",
    ),
    "screenshot_failed": (
        "Couldn't save that, sir.",
        "That didn't save, sir -- something went wrong.",
    ),
    "screenshot_no_window": (
        "I'm not seeing a usable window in focus, sir.",
        "Nothing I can make out has focus at the moment.",
    ),
    # --- social (main.py, meta intents -- see intent_matcher.py) -------
    "social_thanks_reply": (
        "You're welcome, sir.",
        "Any time, sir.",
        "Of course.",
        "My pleasure, sir.",
    ),
    "social_ack_reply": (
        "Very good, sir.",
        "Right you are.",
        "Understood, sir.",
    ),
}


def pick(key: str, **fmt: object) -> str:
    """
    A variant for `key`, never the same one twice running. An unknown key returns "" (a missing phrase
    degrades to silence instead of failing an action that already succeeded) but is noted via hud.note.
    """
    options = PHRASES.get(key)
    if not options:
        hud.note(f"phrases.pick: no such key {key!r}")
        return ""
    if len(options) > 1:
        previous = _last_choice.get(key)
        candidates = [o for o in options if o != previous] or list(options)
        choice = random.choice(candidates)
    else:
        choice = options[0]
    _last_choice[key] = choice
    return choice.format(**fmt) if fmt else choice
