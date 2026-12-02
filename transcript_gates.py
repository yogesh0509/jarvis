"""
Pure transcript checks used by the listener: hallucination/low-confidence gate, wake-echo and
dictation-stop phrases, interrogative/move/deictic guards. No I/O, no imports of main.

Decisions: docs/decisions/transcription.md
"""

# "switch to desktop 2"/"two" false-positives onto "next desktop" seeds (0.87+); absolute desktop
# numbers are declined. See docs/decisions/intent-resolution.md
_NUMBER_WORDS = {"one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten"}

_DICTATION_STOP_PHRASES = {
    "stop dictation",
    "end dictation",
    "finish dictation",
    "done dictating",
    "stop dictating",
}


def _is_dictation_stop_phrase(text: str) -> bool:
    return text.strip().lower().rstrip(".,!?") in _DICTATION_STOP_PHRASES


# --- pre-LLM transcript gate ---
# Shadow-only (logs "transcript_would_reject") except while system output plays, when lyrics and
# dialogue make most would-rejects noise. Gates only the LLM-bound branch, never a >=0.80
# fast-path match.
# See docs/decisions/transcription.md
TRANSCRIPT_GATE_ENFORCED = False


def gate_enforced(output_playing: bool) -> bool:
    return TRANSCRIPT_GATE_ENFORCED or output_playing

_REJECT_NO_SPEECH_PROB = 0.6
_REJECT_AVG_LOGPROB = -1.0
_REJECT_COMPRESSION_RATIO = 2.4

# Saturated, not just loud: many samples pinned at the ceiling (a flat-topped waveform) mean
# clipping; one loud instant does not. Measured pre-normalization; module-level so
# _should_reject_transcript can see it.
_CLIP_SAMPLE_FLOOR = 0.995
# Provisional: no raw audio exists to validate this fraction.
_REJECT_CLIP_FRACTION = 0.10

# Exact match on the whole normalized transcript, never substring ("thank you, now open chrome" must
# pass), and deliberately no word-count floor: "mute", "play", "lock" are one-word commands.
_HALLUCINATION_DENYLIST = {
    "you",
    "thank you",
    "thanks",
    "thanks for watching",
    "thank you for watching",
    "bye",
    "okay",
    "ok",
    "yeah",
    "uh",
    "um",
    "hmm",
    "so",
    "and",
    "the",
    "music",
    "subscribe",
}

# A transcript that IS the wake word: discarded by the gate, re-arms the session mid-session.
_WAKE_ECHO_PHRASES = {"hey jarvis", "jarvis"}

# Fast-path seeds that also need acoustic confidence: most are in _HALLUCINATION_DENYLIST because
# Whisper hallucinates them from near-silence, so a cosine match is no evidence. Deliberately
# narrow.
# See docs/decisions/intent-resolution.md
_ACOUSTICALLY_GATED_SEEDS = {"thank you", "thanks", "okay", "ok", "bye", "goodbye"}


def _normalize_transcript(text: str) -> str:
    return " ".join(text.lower().strip(" .,!?").split())


def _acoustic_reject_reason(quality: dict) -> "str | None":
    """Acoustic-only subset of _should_reject_transcript (no text checks).

    For the social-intent gate: most of its seeds are in _HALLUCINATION_DENYLIST, so the full check
    would reject them whatever the audio quality.
    """
    if quality.get("no_speech_prob", 0.0) >= _REJECT_NO_SPEECH_PROB:
        return "no_speech_prob"
    if quality.get("avg_logprob", 0.0) <= _REJECT_AVG_LOGPROB:
        return "avg_logprob"
    if quality.get("compression_ratio", 0.0) >= _REJECT_COMPRESSION_RATIO:
        return "compression_ratio"
    if quality.get("clipped_fraction", 0.0) >= _REJECT_CLIP_FRACTION:
        return "clipped"
    return None


def _should_reject_transcript(text: str, quality: dict) -> "str | None":
    """Return a short machine-readable reason to reject the transcript, or None to proceed.

    `quality` is _transcribe's dict (no_speech_prob, avg_logprob, compression_ratio from Whisper;
    clipped_fraction measured off the raw audio).
    """
    normalized = _normalize_transcript(text)
    if not normalized:
        return "empty"

    acoustic_reason = _acoustic_reject_reason(quality)
    if acoustic_reason is not None:
        return acoustic_reason

    if normalized in _HALLUCINATION_DENYLIST:
        return "denylist"
    if normalized in _WAKE_ECHO_PHRASES:
        return "wake_echo"

    return None


# --- interrogative-question guard ---
# A question about an imperative seed's state ("is chrome open") can false-positive onto it at
# 0.87-0.93. _QUERY_SHAPED_ACTIONS answer questions or have no side effect, so they are exempt.
# See docs/decisions/window-context.md
_QUERY_SHAPED_ACTIONS = frozenset(
    {
        "describe_screen",
        "now_playing",
        "count_app_windows",
        "list_timers",
        "system_status",
        "none",
        "no_match",
        "start_dictation",
    }
)

# No "can"/"could"/"would"/"will": those are the seeded polite commands ("can you open chrome for
# me").
_INTERROGATIVE_OPENERS = {
    "is",
    "are",
    "am",
    "was",
    "were",
    "does",
    "did",
    "do",
    "what",
    "what's",
    "whats",
    "which",
    "who",
    "who's",
    "whos",
    "where",
    "when",
    "why",
    "how",
}


def _looks_interrogative(text: str) -> bool:
    """True if the first word is a question opener: cheap and high-precision, not a question detector."""
    words = _normalize_transcript(text).split()
    return bool(words) and words[0] in _INTERROGATIVE_OPENERS


def _is_dangerous_interrogative_match(action: str, text: str) -> bool:
    """Shared by the fast-path override and the final pre-dispatch check."""
    return action not in _QUERY_SHAPED_ACTIONS and _looks_interrogative(text)


# --- "move" vs switch_desktop guard ---
# "move this to the next desktop" matches switch_desktop:next (0.94) and would silently leave the
# window behind; no move-between-desktops action exists, so it is declined.
# See docs/decisions/intent-resolution.md
def _looks_like_a_move_request(text: str) -> bool:
    return "move" in _normalize_transcript(text).split()


# --- deictic gate for LLM screen context ---
# llm_screen_context() adds ~0.5s of prefill per LLM call; include it only when the utterance
# references what is on screen. See docs/decisions/llm-latency.md
_DEICTIC_WORDS = {"this", "that", "it", "here", "current", "focused", "screen", "window", "looking"}


def _looks_deictic(text: str) -> bool:
    return bool(set(_normalize_transcript(text).split()) & _DEICTIC_WORDS)
