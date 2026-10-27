"""
Pure formatting for `jarvis status` and `jarvis stats`: no I/O, no imports of main.

Decisions: docs/decisions/observability.md
"""

import time

DOT = "·"  # separator used throughout the HUD lines


_TIMED_STAGES = ("transcribe", "match", "llm", "action")

_STAT_CATEGORY_LABELS = [
    ("fast_path", "fast-path matches"),
    ("fast_path_failed", "fast-path matches that failed to take"),
    ("llm_action", "LLM-resolved actions"),
    ("llm_action_failed", "LLM-resolved actions that failed to take"),
    ("llm_chat", "LLM chat replies"),
    ("dictated", "dictated (typed verbatim)"),
    ("meta", "meta (pause/resume/dictation control)"),
    ("declined", "declined (e.g. desktop number)"),
    ("no_match", "no match at all"),
    ("rejected", "rejected as noise/misheard"),
    ("off_duty", "heard while off duty"),
    ("empty", "heard nothing intelligible"),
]


def _percentile(values: list, fraction: float) -> float:
    """Nearest-rank percentile of an already-sorted list."""
    if not values:
        return 0.0
    index = min(len(values) - 1, max(0, int(round(fraction * (len(values) - 1)))))
    return values[index]


def _format_stats(stats: dict) -> str:
    total = stats.get("total", 0)
    if total == 0:
        return "No utterances processed yet, sir."

    lines = [f"{total} utterance(s) processed since startup:"]
    for category, label in _STAT_CATEGORY_LABELS:
        count = stats.get(category, 0)
        if count:
            lines.append(f"  {label}: {count}")

    timings = stats.get("timings", {})
    timed = [(stage, sorted(timings.get(stage, ()))) for stage in _TIMED_STAGES]
    timed = [(stage, values) for stage, values in timed if values]
    if timed:
        lines.append("Stage latency (p50 / p95 / worst, seconds):")
        for stage, values in timed:
            lines.append(
                f"  {stage:<11} {_percentile(values, 0.50):6.2f} / "
                f"{_percentile(values, 0.95):6.2f} / {values[-1]:6.2f}   (n={len(values)})"
            )

    recent = list(stats.get("recent", []))
    if recent:
        lines.append(f"Last {len(recent)}:")
        for entry in recent:
            ts = time.strftime("%H:%M:%S", time.localtime(entry["ts"]))
            note = f" ({entry['note']})" if entry.get("note") else ""
            lines.append(f'  [{ts}] "{entry["text"]}" -> {entry["category"]}{note}')

    return "\n".join(lines)


# Must clear the worst legitimate block (a cold LLM fallback, 3-30s, after transcription): a busy
# listener looks the same as a dead one from the control socket.
LISTENER_STALL_SECONDS = 60.0


def _status_line(
    enabled: bool,
    mode: str,
    whisper_loaded: bool,
    dictating: bool,
    llm_state: str,
    seconds_since_listener_beat: float = 0.0,
    input_silent: bool = False,
    speaking: bool = False,
    render_error: "str | None" = None,
    aec: "str | None" = None,
) -> str:
    """The `jarvis status` reply as a pure function of the state it reports; every state needs a name."""
    if not enabled:
        name = "Paused (mic off)"
    elif mode in ("session_listening", "session_recording"):
        name = "Dictation (conversation open)" if dictating else "Conversation open"
    elif not whisper_loaded:
        name = "Wake-word armed (deep sleep)"
    else:
        name = "Wake-word armed (awake)"

    line = f"{name} {DOT} LLM {llm_state}"
    if enabled and input_silent:
        line += f" {DOT} NO MIC SIGNAL (capture device delivering silence)"
    if enabled and speaking:
        # Orthogonal to the mode name: wake detection is skipped while speaking, and a leaked tts
        # speaking count makes this stick (see _speak_now's finally).
        line += f" {DOT} speaking (wake word paused)"
    if aec:
        line += f" {DOT} AEC {aec.replace('_', ' ')}"
    if seconds_since_listener_beat > LISTENER_STALL_SECONDS:
        # A thread that dies despite crash containment would otherwise leave this socket answering
        # healthy.
        line += f" {DOT} listener stalled {seconds_since_listener_beat:.0f}s"
    if render_error:
        # Render exceptions are swallowed by design (a drawing bug must not kill the listener), so
        # this is the one place that can report one. Last line only.
        summary = render_error.strip().splitlines()[-1] if render_error.strip() else render_error
        line += f" {DOT} HUD render error: {summary}"
    return line
