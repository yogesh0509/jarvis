"""
Fast path: embeds a transcript and takes the best cosine match against intent seed phrases. Below
MATCH_THRESHOLD it falls back to llm_intent.py; parameterized/free-text phrases (VS Code repo
names not listed in places.py) always go there. App-targeted labels are compound "{action}:{app_or_dir}" (e.g.
"switch_desktop:next"); actions.parse_fast_path_intent turns them into the LLM's dict shape.

Decisions: docs/decisions/intent-resolution.md
"""

from dataclasses import dataclass

import numpy as np

from local_embedder import LocalEmbedder
from seed_promotion import load_learned_seeds

MATCH_THRESHOLD = 0.80

INTENTS: dict[str, list[str]] = {
    # Seeds stay short per app: the embedder treats open/bring up/switch to as near-synonyms, and each
    # seed is embedding work at every startup. Frequent LLM-resolved phrases get promoted by hand
    # (seed_promotion.py).
    "focus_or_launch_app:chrome": [
        "open chrome",
        "open google chrome",
        "bring up chrome",
        "switch to chrome",
        "pull up chrome",
    ],
    "focus_or_launch_app:discord": [
        "open discord",
        "bring up discord",
        "switch to discord",
    ],
    "focus_or_launch_app:vscode": [
        "open vs code",
        "open vscode",
        "open visual studio code",
        "switch to vscode",
    ],
    "focus_or_launch_app:file_explorer": [
        "open file explorer",
        "open explorer",
    ],
    "focus_or_launch_app:settings": [
        "open settings",
        "open windows settings",
    ],
    "focus_or_launch_app:local_disk_d": [
        "open local disk d",
        "open my d drive",
        "open d drive",
    ],
    "focus_or_launch_app:terminal": [
        "open the terminal",
        "open terminal",
        "open windows terminal",
        "bring up the terminal",
    ],
    "focus_or_launch_app:spotify": [
        "open spotify",
        "bring up spotify",
        "switch to spotify",
    ],
    "minimize_app:terminal": [
        "minimize the terminal",
        "close the terminal",
    ],
    "minimize_app:chrome": [
        "minimize chrome",
        "close chrome",
        "hide chrome",
    ],
    "minimize_app:discord": [
        "minimize discord",
        "close discord",
    ],
    "minimize_app:vscode": [
        "minimize vs code",
        "close vs code",
    ],
    "minimize_app:file_explorer": [
        "minimize file explorer",
        "close file explorer",
    ],
    "switch_desktop:next": [
        "switch to the next desktop",
        "go to the next desktop",
        "next desktop",
    ],
    "switch_desktop:previous": [
        "switch to the previous desktop",
        "go to the previous desktop",
        "previous desktop",
    ],
    "snap_window:left": [
        "snap left",
        "snap this window to the left",
        "snap to the left",
    ],
    "snap_window:right": [
        "snap right",
        "snap this window to the right",
        "snap to the right",
    ],
    # System/media controls: no app or direction, so each is a bare intent. maximize_app has no
    # seeds on purpose (LLM-only until proven common; seed_promotion.py already knows the label).
    "volume_up": ["turn the volume up", "volume up", "louder"],
    "volume_down": ["turn the volume down", "volume down", "quieter"],
    "toggle_mute": ["mute", "mute the volume", "unmute"],
    "media_play_pause": ["play", "pause", "pause the music"],
    # "music"/"song" phrasings start Spotify (never toggle); bare play/pause stay on the media key.
    "play_music": ["play some music", "play music", "put on some music", "play music on spotify"],
    "media_next_track": ["next track", "skip this track", "next song"],
    "media_previous_track": ["previous track", "go back a track", "previous song"],
    "lock_workstation": ["lock my computer", "lock the screen", "lock windows"],
    # "restart my computer"/"restart windows" also clear 0.80 against these; restart_explorer itself
    # declines anything that doesn't name the shell.
    "restart_explorer": ["restart windows explorer", "restart explorer", "restart file explorer", "restart the taskbar"],
    "describe_screen": ["what's on my screen", "what's on screen right now", "what am I looking at"],
    "now_playing": ["what's playing", "what's currently playing", "what song is this", "what's on spotify"],
    "move_to_monitor": ["move this to my laptop", "move this to my monitor", "move this to the other screen"],
    # Duration/label are lexical hints from the raw utterance (slots.py); seeds only pick the action.
    "set_timer": ["set a timer", "set a timer for ten minutes", "start a timer", "remind me in ten minutes"],
    "cancel_timer": ["cancel the timer", "cancel my timer", "stop the timer"],
    "list_timers": ["how much time is left", "how much time do i have left", "what timers do i have"],
    "system_status": [
        "how is my battery",
        "how much battery do i have",
        "how much memory am i using",
        "is my disk full",
        "how much space do i have left",
    ],
    "open_snipping_tool": ["open snipping tool", "take a snip", "let me select an area to screenshot"],
    # Which screen comes from the utterance (actions._screenshot_target); the laptop seed is here
    # because "screenshot my laptop screen" otherwise lands on screenshot_window.
    "screenshot_full": [
        "take a screenshot",
        "screenshot my screen",
        "capture my screen",
        "take a screenshot of my laptop screen",
    ],
    "screenshot_window": [
        "screenshot this window",
        "screenshot the current window",
        "take a screenshot of this window",
    ],
    # Meta intents, handled in main.py (they toggle listener state), not via actions.py. Said
    # mid-session this closes the session; said via push-to-talk with none active, it pauses everything.
    "disable_listening": [
        "stop listening",
        "disable listening",
        "go to sleep",
        "stand down",
        "that's enough for now",
        "power down",
        "we're done",
        "I'm done",
        "that's it",
        # "bye"/"goodbye" are _ACOUSTICALLY_GATED_SEEDS (main.py): a hallucinated "bye" must not close
        # a real session.
        "bye",
        "goodbye",
    ],
    "enable_listening": [
        "start listening",
        "enable listening",
        "wake up",
        "come back online",
    ],
    # Meta intents: main.py speaks a reply, nothing routes through actions.py. Both are
    # _ACOUSTICALLY_GATED_SEEDS: these phrases are known near-silence hallucinations (see main.py).
    "social_thanks": ["thank you", "thanks"],
    "social_ack": ["okay", "ok"],
    # Only meaningful inside an open session (main.py's start_dictation handling).
    # Exiting dictation is deliberately NOT matched here: main.py checks the raw transcript against a
    # fixed phrase set, since fuzzy-matching dictated prose could exit early.
    "start_dictation": [
        "take dictation",
        "start dictation",
        "begin dictation",
        "dictate this",
        "start dictating",
        "let's dictate",
        "i want to dictate something",
        "take a note",
    ],
}


@dataclass
class MatchResult:
    intent: str | None
    score: float
    closest_seed: str | None


class IntentMatcher:
    def __init__(self, intents: dict[str, list[str]] = INTENTS, threshold: float = MATCH_THRESHOLD):
        self.threshold = threshold
        self.model = LocalEmbedder()

        merged = {label: list(seeds) for label, seeds in intents.items()}
        for label, learned in load_learned_seeds().items():
            merged.setdefault(label, []).extend(s for s in learned if s not in merged.get(label, []))

        self._labels: list[str] = []
        self._seeds: list[str] = []
        for intent, seeds in merged.items():
            for seed in seeds:
                self._labels.append(intent)
                self._seeds.append(seed)

        self._seed_vectors = self.model.embed(self._seeds)  # already L2-normalized

    def match(self, text: str) -> MatchResult:
        vec = self.model.embed([text])[0]

        sims = self._seed_vectors @ vec
        best_idx = int(np.argmax(sims))
        best_score = float(sims[best_idx])

        if best_score >= self.threshold:
            return MatchResult(self._labels[best_idx], best_score, self._seeds[best_idx])
        return MatchResult(None, best_score, self._seeds[best_idx])


if __name__ == "__main__":
    print("Spinning up the pattern-recognition circuits...")
    matcher = IntentMatcher()
    print("Ready. Quick self-test first:\n")

    test_phrases = [
        "can you open chrome for me",
        "hey open up chrome for me",
        "what's the weather today",
        "switch to desktop 2",
        "yo pull up chrome real quick",
        "can you open discord",
        "close vs code",
        "go to the next desktop",
    ]
    for phrase in test_phrases:
        result = matcher.match(phrase)
        verdict = result.intent or "NO MATCH"
        print(f'  "{phrase}" -> {verdict}  (score={result.score:.3f}, closest="{result.closest_seed}")')

    print("\nType a phrase to test live (blank line to quit).")
    while True:
        try:
            text = input("> ").strip()
        except EOFError:
            break
        if not text:
            break
        result = matcher.match(text)
        verdict = result.intent or "no match, sir -- that one's above my pay grade"
        print(f'  -> {verdict}  (score={result.score:.3f}, closest seed="{result.closest_seed}")')
