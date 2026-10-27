"""
Pure difflib near-match scoring (stdlib only): which candidate is closest to a query, and how close.
No vocabulary or cutoff policy here. Deliberately narrow: whole-transcript word repair was rejected
(ordinary words score higher against unrelated vocabulary than real mistranscriptions do); the one
use is actions.focus_vscode_repo against titles of VS Code windows that are actually open.

Decisions: docs/decisions/transcription.md
"""

import difflib


def best_match(query: str, candidates, cutoff: float = 0.80):
    """(candidate, ratio) closest to `query` by SequenceMatcher, or None below `cutoff`; ties keep the first."""
    best = None
    best_ratio = 0.0
    for candidate in candidates:
        ratio = difflib.SequenceMatcher(None, query, candidate).ratio()
        if ratio > best_ratio:
            best_ratio = ratio
            best = candidate
    if best is not None and best_ratio >= cutoff:
        return best, best_ratio
    return None


def ngrams(words, max_n: int = 4):
    """
    Every contiguous run of 1..max_n words, each joined into one string. Scoring n-grams lets a
    title's relevant part ("jarvis" in "main.py - jarvis backend - Visual Studio Code") compete
    instead of being diluted by the surrounding words.
    """
    result = []
    count = len(words)
    for n in range(1, max_n + 1):
        for i in range(count - n + 1):
            result.append(" ".join(words[i : i + n]))
    return result
