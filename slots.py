"""
Lexical slot parsing: numbers, amounts and durations pulled from the raw transcript. Parameters come
from the raw utterance (hint_text), not llm_intent.SCHEMA fields: zero prompt tokens, and identical on
the fast path and the LLM path. Everything here is a pure function of a string (no win32, COM, audio
or clock), so tests need no device.

Decisions: docs/decisions/intent-resolution.md
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

# Spelled-out numbers: Whisper emits small numbers as words as often as digits, so both must work.
# Capped to what's plausible for a volume percentage or timer length; not a general parser.
_UNITS = {
    "zero": 0,
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "eleven": 11,
    "twelve": 12,
    "thirteen": 13,
    "fourteen": 14,
    "fifteen": 15,
    "sixteen": 16,
    "seventeen": 17,
    "eighteen": 18,
    "nineteen": 19,
}

_TENS = {
    "twenty": 20,
    "thirty": 30,
    "forty": 40,
    # Whisper emits both spellings; "fourty" is wrong but common enough to accept.
    "fourty": 40,
    "fifty": 50,
    "sixty": 60,
    "seventy": 70,
    "eighty": 80,
    "ninety": 90,
}

# "a"/"an" read as 1 only directly before a unit noun ("an hour"), else "turn it up a bit" is 1.
_ARTICLES = {"a", "an"}

# Vague amounts mapped to concrete steps: a sensible choice beats asking "by how much?" (the same
# stance as window_context.CycleTracker).
_VAGUE_AMOUNTS = {
    "a bit": 5,
    "a little": 5,
    "a touch": 5,
    "slightly": 5,
    "a lot": 20,
    "a load": 20,
    "loads": 20,
    "way": 20,
    "right": 20,
    "quite a lot": 20,
    "a fair bit": 15,
    "a fair amount": 15,
}

_SECONDS_PER_UNIT = {
    "second": 1,
    "seconds": 1,
    "sec": 1,
    "secs": 1,
    "minute": 60,
    "minutes": 60,
    "min": 60,
    "mins": 60,
    "hour": 3600,
    "hours": 3600,
    "hr": 3600,
    "hrs": 3600,
}

# Target ("set it to 30") vs step ("down by 10"); whole-word match on the token before the number.
_ABSOLUTE_MARKERS = {"to", "at"}
_RELATIVE_MARKERS = {"by"}


@dataclass(frozen=True)
class Amount:
    """
    A parsed quantity; mode is "relative" ("by 10") or "absolute" ("to 30"). Getting it backwards is
    loud and wrong: at volume 70, "down by 10" is 60 but "down to 10" is 10.
    """

    value: int
    mode: str  # "relative" | "absolute"


def _words(text: str) -> list[str]:
    """Lowercased word tokens, punctuation stripped; hyphens split so "twenty-five" == "twenty five"."""
    return re.findall(r"[a-z0-9]+", text.lower().replace("-", " "))


def _number_at(tokens: list[str], i: int) -> tuple[Optional[int], int]:
    """
    Read one number at tokens[i]: returns (value, tokens_consumed), or (None, 0). Handles digits, units,
    tens and the two-token compound ("twenty five").
    """
    if i >= len(tokens):
        return None, 0

    token = tokens[i]

    if token.isdigit():
        return int(token), 1

    if token in _UNITS:
        return _UNITS[token], 1

    if token in _TENS:
        base = _TENS[token]
        # "twenty five": only a *unit* may follow a tens word, so "twenty twenty" isn't 40.
        if i + 1 < len(tokens) and tokens[i + 1] in _UNITS and _UNITS[tokens[i + 1]] < 10:
            return base + _UNITS[tokens[i + 1]], 2
        return base, 1

    if token in ("hundred", "hundreds"):
        return 100, 1

    return None, 0


def parse_amount(text: str) -> Optional[Amount]:
    """
    Pull a volume-style amount out of an utterance.

    "turn it down by 10" -> Amount(10, "relative"); "set the volume to 30" -> Amount(30, "absolute");
    "turn it down a bit" -> Amount(5, "relative"); "turn it up" -> None (caller uses its default step).
    None means no amount, not zero: those mean different things for volume.
    """
    tokens = _words(text)
    if not tokens:
        return None

    for i, token in enumerate(tokens):
        value, consumed = _number_at(tokens, i)
        if value is None:
            continue

        # A number followed by a time unit is a duration ("timer for ten minutes"), not a volume step:
        # each parser declines what isn't its own.
        if i + consumed < len(tokens) and tokens[i + consumed] in _SECONDS_PER_UNIT:
            return None

        previous = tokens[i - 1] if i > 0 else ""
        if previous in _ABSOLUTE_MARKERS:
            mode = "absolute"
        elif previous in _RELATIVE_MARKERS:
            mode = "relative"
        else:
            # A bare number ("volume 30") reads as a target far more than a step: default to absolute.
            mode = "absolute"

        return Amount(value, mode)

    # No number words: fall back to the vague forms, longest first so "quite a lot" isn't "a lot".
    normalized = " ".join(tokens)
    for phrase in sorted(_VAGUE_AMOUNTS, key=len, reverse=True):
        if phrase in normalized:
            return Amount(_VAGUE_AMOUNTS[phrase], "relative")

    return None


def parse_duration(text: str) -> Optional[int]:
    """
    Pull a duration out of an utterance, in whole seconds.

    "set a timer for ten minutes" -> 600; "an hour and a half" -> 5400; "half an hour" -> 1800;
    "two and a half minutes" -> 150. Multiple units add up ("one hour thirty minutes" -> 5400).
    """
    tokens = _words(text)
    if not tokens:
        return None

    total = 0
    found = False
    i = 0

    while i < len(tokens):
        token = tokens[i]

        # "half an hour": the fraction leads, so the number reader below can't pick it up.
        if token == "half" and i + 1 < len(tokens):
            rest = tokens[i + 1 :]
            offset = 1 if rest and rest[0] in _ARTICLES else 0
            if offset < len(rest) and rest[offset] in _SECONDS_PER_UNIT:
                total += _SECONDS_PER_UNIT[rest[offset]] // 2
                found = True
                i += 1 + offset + 1
                continue

        # "an hour" (article as 1), optionally + "and a half". Distinct from the number-leading case
        # below: here the unit comes before "and a half".
        if token in _ARTICLES and i + 1 < len(tokens) and tokens[i + 1] in _SECONDS_PER_UNIT:
            unit = _SECONDS_PER_UNIT[tokens[i + 1]]
            after = i + 2
            half = tokens[after : after + 3] == ["and", "a", "half"]
            total += unit + (unit // 2 if half else 0)
            found = True
            i = after + 3 if half else after
            continue

        value, consumed = _number_at(tokens, i)
        if value is not None:
            after = i + consumed

            # "two and a half minutes": the unit sits past the fraction, so read ahead first.
            half = False
            if tokens[after : after + 3] == ["and", "a", "half"]:
                half = True
                after += 3

            if after < len(tokens) and tokens[after] in _SECONDS_PER_UNIT:
                unit = _SECONDS_PER_UNIT[tokens[after]]
                total += value * unit + (unit // 2 if half else 0)
                found = True
                i = after + 1
                continue

        i += 1

    if not found or total <= 0:
        return None
    return total


def format_duration(seconds: int) -> str:
    """
    Inverse of parse_duration, for speaking a duration back: coarsest unit first, at most two units
    ("1 hour and 10 minutes"), correct singular/plural.
    """
    seconds = max(0, int(round(seconds)))
    if seconds == 0:
        return "no time at all"

    hours, remainder = divmod(seconds, 3600)
    minutes, secs = divmod(remainder, 60)

    def _unit(value, singular):
        return f"{value} {singular}" if value == 1 else f"{value} {singular}s"

    parts = []
    if hours:
        parts.append(_unit(hours, "hour"))
    if minutes:
        parts.append(_unit(minutes, "minute"))
    if not parts and secs:
        parts.append(_unit(secs, "second"))

    if len(parts) == 1:
        return parts[0]
    return f"{parts[0]} and {parts[1]}"


def extract_reminder_label(text: str) -> str:
    """
    Trailing clause after " to " or " about " ("remind me in an hour to stretch" -> "stretch"); ""
    for an unlabeled timer. Whole-word match. Narrow by design: "remind me to call mom in ten
    minutes" keeps "in ten minutes" in the label (harmless; parse_duration still finds the duration).
    """
    lowered = text.lower()
    for marker in (" to ", " about "):
        idx = lowered.find(marker)
        if idx != -1:
            return text[idx + len(marker) :].strip().rstrip(".,!?")
    return ""
