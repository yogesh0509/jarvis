"""
Local LLM fallback for phrases the embedding matcher (intent_matcher.py) can't place: Qwen2.5-1.5B-
Instruct (GGUF Q4_K_M) via llama-cpp-python, grammar-constrained (GBNF built from SCHEMA) so output
stays inside the action schema. validate_parsed re-checks every field regardless; the grammar is
never the only layer. The schema's free-text `reply` is filled only for action "none" and is spoken,
never dispatched; "no_match" lets the model abstain. The first inference in a process prefills the
whole system prompt (slow) -- see prewarm().

Decisions: docs/decisions/llm-latency.md
"""

import datetime
import hashlib
import json
import pickle
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Optional

import numpy as np

from apps_registry import CURATED_APP_KEYS

if TYPE_CHECKING:
    from llama_cpp import Llama
    from llama_cpp.llama import LlamaState
    from llama_cpp.llama_grammar import LlamaGrammar

MODEL_PATH = Path(__file__).parent / "models" / "qwen2.5-1.5b-instruct-gguf" / "qwen2.5-1.5b-instruct-q4_k_m.gguf"

# The LLM sees only the curated apps, not the full APPS: discovered apps cost ~190 prompt tokens
# and, since constrained decoding forces a pick from the enum, got chosen for garbled input.
# Dispatch and window matching still use the full APPS; widen this via apps_registry._CURATED_APPS.
LLM_APP_KEYS = list(CURATED_APP_KEYS)
_ACTION_NAMES = [
    "focus_or_launch_app",
    "minimize_app",
    "maximize_app",
    "switch_desktop",
    "snap_window",
    "focus_vscode_repo",
    "count_app_windows",
    "describe_screen",
    "now_playing",
    "move_to_monitor",
    "volume_up",
    "volume_down",
    "toggle_mute",
    "media_play_pause",
    "media_next_track",
    "media_previous_track",
    "lock_workstation",
    "restart_explorer",
    "set_timer",
    "cancel_timer",
    "list_timers",
    "system_status",
    "open_snipping_tool",
    "screenshot_full",
    "screenshot_window",
    # Not dispatchable (nothing in actions.py): a meta intent main.py intercepts, like the matcher's
    # enable/disable_listening; listed so the LLM recognizes dictation-start phrasing.
    "start_dictation",
]

# Actions with no parameter. Mirrors actions._NO_PARAM_ACTIONS (not imported, so this module needn't
# import actions); tests/test_registry_sync.py keeps the two in sync.
_NO_PARAM_ACTION_NAMES = (
    "volume_up",
    "volume_down",
    "toggle_mute",
    "media_play_pause",
    "media_next_track",
    "media_previous_track",
    "lock_workstation",
    "restart_explorer",
    "describe_screen",
    "now_playing",
    "move_to_monitor",
    "set_timer",
    "cancel_timer",
    "list_timers",
    "system_status",
    "open_snipping_tool",
    "screenshot_full",
    "screenshot_window",
)

SCHEMA = {
    "type": "object",
    "properties": {
        "action": {"type": "string", "enum": [*_ACTION_NAMES, "none", "no_match"]},
        "app": {"type": "string", "enum": [*LLM_APP_KEYS, "none"]},
        "direction": {"type": "string", "enum": ["next", "previous", "left", "right", "none"]},
        "repo": {"type": "string"},
        "reply": {"type": "string"},
    },
    "required": ["action", "app", "direction", "repo", "reply"],
}

# Prompt tokens are cold-call latency (prefill ~20ms/token): keep only what the grammar doesn't
# enforce. The free-text-repo example's name "payments_api" must stay fictional: a real repo name
# became an attractor for low-information input (a test pins this).
# See docs/decisions/llm-latency.md.
SYSTEM_PROMPT_TEMPLATE = f"""You turn a spoken command into a structured action, or handle small talk yourself. Reply with ONLY a JSON object, no other text, no extra whitespace.

Fields:
- action: {", ".join(_ACTION_NAMES)}, none, or no_match
- app: the app involved ({", ".join(LLM_APP_KEYS)}), or none
- direction: next/previous (switch_desktop), left/right (snap_window -- screen-half snap, not a virtual desktop), else none
- repo: focus_vscode_repo's repo/folder name only, else ""
- reply: only when action is none -- a short (1-2 sentence) spoken reply, in character as a formal, deferential British assistant (always "sir", think Jarvis from Iron Man). Empty "" otherwise.

Rules:
- "close" means minimize, never closing/quitting. {", ".join(_NO_PARAM_ACTION_NAMES)} and start_dictation take no app/direction/repo.
- focus_vscode_repo only for a specifically named repo/project; bare "open vscode" is focus_or_launch_app.
- No internet/live data (weather, news, search) -- say so honestly, but you do get the current date/time below, so answer those directly.
- A "Context" message may give the last app touched and/or what's currently focused -- use it for "it"/"that"/"this". No Context and such a word used -> action none, ask which app.
- A specific app is clearly meant but it's not in the app list -> action MUST be "none" (never any app action, even with app "none"), say in "reply" you don't have it registered. Never guess the closest-sounding one.
- move_to_monitor sends the focused window to a different physical screen; snap_window only splits the current screen in half.
- Garbled, fragmentary, or not something a person would actually say (a transcriber's best guess at noise) -> action no_match, empty "reply". Say nothing rather than guess.
- Screenshot, unqualified -> screenshot_full. "this/current window" -> screenshot_window. "snip"/"select an area"/"snipping tool" -> open_snipping_tool.

Examples:
"open chrome"->{{"action":"focus_or_launch_app","app":"chrome","direction":"none","repo":"","reply":""}}
"maximize chrome"->{{"action":"maximize_app","app":"chrome","direction":"none","repo":"","reply":""}}
"go to the next desktop"->{{"action":"switch_desktop","app":"none","direction":"next","repo":"","reply":""}}
"switch to the payments api window in vscode"->{{"action":"focus_vscode_repo","app":"vscode","direction":"none","repo":"payments_api","reply":""}}
"what's on my screen right now"->{{"action":"describe_screen","app":"none","direction":"none","repo":"","reply":""}}
"what's playing right now"->{{"action":"now_playing","app":"none","direction":"none","repo":"","reply":""}}
"open photoshop"->{{"action":"none","app":"none","direction":"none","repo":"","reply":"I don't have Photoshop registered, sir."}}
"what's the weather like"->{{"action":"none","app":"none","direction":"none","repo":"","reply":"I'm afraid I've no access to live weather data, sir -- fully offline, I'm blind to anything outside this machine."}}
"shu programming bitcoin bitshaka"->{{"action":"no_match","app":"none","direction":"none","repo":"","reply":""}}
(context: app is "chrome") "minimize it"->{{"action":"minimize_app","app":"chrome","direction":"none","repo":"","reply":""}}
"set a timer for ten minutes"->{{"action":"set_timer","app":"none","direction":"none","repo":"","reply":""}}
"how's my battery"->{{"action":"system_status","app":"none","direction":"none","repo":"","reply":""}}
"screenshot this window"->{{"action":"screenshot_window","app":"none","direction":"none","repo":"","reply":""}}
"""


def _system_prompt() -> str:
    # Built per call (not in the constant) so date/time questions get a real answer, not a guess.
    now = datetime.datetime.now()
    return SYSTEM_PROMPT_TEMPLATE + f"\nCurrent date/time: {now.strftime('%A, %B %d, %Y, %I:%M %p')}."


def _build_messages(
    text: str, context_app: "Optional[str]" = None, screen_context: "Optional[str]" = None
) -> list:
    """
    Messages for the chat call. context_app: main.py's last-touched app (pronoun memory for "minimize
    it"); screen_context: actions.llm_screen_context(), passed only when main.py's deictic gate wants
    it (prefill cost). Both fold into ONE optional second system message, always in that position:
    llama-cpp reuses the KV-cache prefix across calls, and a stable layout keeps few prefixes to warm.
    """
    messages = [{"role": "system", "content": _system_prompt()}]
    parts = []
    if context_app:
        parts.append(f'app is "{context_app}"')
    if screen_context:
        parts.append(f"you're currently looking at {screen_context}")
    if parts:
        messages.append({"role": "system", "content": "Context: " + "; ".join(parts) + "."})
    messages.append({"role": "user", "content": text})
    return messages


_llm: "Optional[Llama]" = None
_grammar: "Optional[LlamaGrammar]" = None

# Serializes every llama.cpp call (infer() and prewarm() via _run_inference): Llama isn't
# thread-safe. Deliberately not main's _processing_lock, which would stall push-to-talk
# transcription during a prewarm.
_lock = threading.RLock()

# Real llama.cpp calls since the last (re)load; main.py treats 0 as "the next call pays the cold
# prefill" (llm_cold).
_call_count = 0

# "cold" / "warming" / "warm" / "failed". Observational only: infer() works regardless.
_prewarm_state = "cold"

# What prewarm() runs to populate the KV cache; any well-formed command works (the prefix is
# what gets warmed).
PREWARM_UTTERANCE = "open chrome"

# Persisted KV cache: loading it into a fresh Llama turned a ~20s cold call into ~2.5s. Lives in
# logs/ with other regenerable, gitignored state. See docs/decisions/llm-latency.md.
KV_CACHE_PATH = Path(__file__).parent / "logs" / "llm_kv_cache.pkl"


def _prompt_template_fingerprint() -> str:
    """
    A cached state is valid only for the exact prompt prefix it was built from. The live date/time
    line may differ, but a changed SYSTEM_PROMPT_TEMPLATE is not assumed safe. Hashed so the pickle
    doesn't carry a second copy of the template.
    """
    return hashlib.sha256(SYSTEM_PROMPT_TEMPLATE.encode("utf-8")).hexdigest()


def _slim_llama_state(state: "LlamaState") -> "LlamaState":
    """
    Zero LlamaState.scores (full-vocab logits per token: ~297MB vs ~25MB of real KV payload);
    load_state() and inference don't need it.
    """
    from llama_cpp.llama import LlamaState as _LlamaState

    return _LlamaState(
        input_ids=state.input_ids,
        scores=np.zeros((1, state.scores.shape[1]), dtype=state.scores.dtype),
        n_tokens=state.n_tokens,
        llama_state=state.llama_state,
        llama_state_size=state.llama_state_size,
        seed=getattr(state, "seed", 0),
    )


def _save_kv_cache(llm: "Llama") -> None:
    """Best-effort: a failed save must never propagate out of prewarm() (worst case, a cold call next time)."""
    try:
        KV_CACHE_PATH.parent.mkdir(exist_ok=True)
        payload = {
            "template_fingerprint": _prompt_template_fingerprint(),
            "state": _slim_llama_state(llm.save_state()),
        }
        tmp_path = KV_CACHE_PATH.with_suffix(".pkl.tmp")
        with open(tmp_path, "wb") as fh:
            pickle.dump(payload, fh, protocol=pickle.HIGHEST_PROTOCOL)
        # Atomic replace: a crash mid-write never leaves a half-written file for _load_kv_cache to unpickle.
        tmp_path.replace(KV_CACHE_PATH)
    except Exception:
        pass


def _load_kv_cache(llm: "Llama") -> bool:
    """
    Whether the cache was present, matched this prompt template and loaded. Any failure returns False
    instead of raising, so the caller just falls back to a real inference.
    """
    try:
        with open(KV_CACHE_PATH, "rb") as fh:
            payload = pickle.load(fh)
        if payload.get("template_fingerprint") != _prompt_template_fingerprint():
            return False  # SYSTEM_PROMPT_TEMPLATE changed since this was saved -- stale, discard
        llm.load_state(payload["state"])
        return True
    except Exception:
        return False


def _get_llm() -> "Llama":
    # Importing llama_cpp loads a native backend: deferred (like the weights) so `import llm_intent`
    # stays cheap; prewarm() only runs from a background thread, so time-to-armed is unaffected.
    global _llm, _grammar
    if _llm is None:
        from llama_cpp import Llama
        from llama_cpp.llama_grammar import LlamaGrammar

        _llm = Llama(model_path=str(MODEL_PATH), n_ctx=2048, n_threads=4, n_threads_batch=4, verbose=False)
        _grammar = LlamaGrammar.from_json_schema(json.dumps(SCHEMA), verbose=False)
    return _llm


def is_loaded() -> bool:
    return _llm is not None


def call_count() -> int:
    return _call_count


def prewarm_state() -> str:
    return _prewarm_state


def unload() -> None:
    """
    Drop the model, grammar and call/prewarm bookkeeping so the next call reloads.

    Deliberately does NOT take _lock: this runs inside main's _processing_lock, and waiting out a
    prewarm (~13-27s) would stall it. An in-flight call holds its own reference to the old Llama, so
    it finishes safely and its result is discarded.
    """
    global _llm, _grammar, _call_count, _prewarm_state
    _llm = None
    _grammar = None
    _call_count = 0
    _prewarm_state = "cold"


def validate_parsed(parsed: dict) -> Optional[dict]:
    """
    Re-check every field against the real enums; the grammar is never trusted as the only layer.
    action "none" stays distinct from None (malformed): main.py speaks its "reply" instead of
    dispatching it.
    """
    action = parsed.get("action")
    if action == "no_match":
        # Deliberate abstain: "reply" is force-emptied so an abstain can never become speech (fail closed).
        return {"action": "no_match", "app": "none", "direction": "none", "repo": "", "reply": ""}
    if action == "none":
        reply = parsed.get("reply", "")
        return {
            "action": "none",
            "app": "none",
            "direction": "none",
            "repo": "",
            "reply": reply if isinstance(reply, str) else "",
        }

    if action not in _ACTION_NAMES:
        return None

    app = parsed.get("app")
    if app not in (*LLM_APP_KEYS, "none"):
        return None

    direction = parsed.get("direction")
    if direction not in ("next", "previous", "left", "right", "none"):
        return None

    repo = parsed.get("repo", "")
    if not isinstance(repo, str):
        return None

    # The grammar allows any app/direction/repo for any action, so a real action must still carry its
    # own required parameter; a mismatch (often background chatter) is declined, not dispatched to fail.
    if action in ("focus_or_launch_app", "minimize_app", "maximize_app", "count_app_windows") and app == "none":
        return None
    if action == "switch_desktop" and direction not in ("next", "previous"):
        return None
    if action == "snap_window" and direction not in ("left", "right"):
        return None
    if action == "focus_vscode_repo" and not repo.strip():
        return None
    # No check for _NO_PARAM_ACTION_NAMES or start_dictation: dispatch ignores stray app/direction/repo
    # values for them, so declining over one would be an unforced failure.

    return {"action": action, "app": app, "direction": direction, "repo": repo}


def _run_inference(
    text: str, context_app: "Optional[str]" = None, screen_context: "Optional[str]" = None
) -> Optional[dict]:
    """
    The grammar-constrained call shared by infer() and prewarm(), so a prewarm exercises the exact live
    path. Caller must hold _lock.
    """
    global _call_count
    llm = _get_llm()
    try:
        result = llm.create_chat_completion(
            messages=_build_messages(text, context_app, screen_context),
            grammar=_grammar,
            temperature=0.0,
            max_tokens=220,  # enough headroom for a short spoken "reply" plus the JSON scaffolding around it
        )
        _call_count += 1
        parsed = json.loads(result["choices"][0]["message"]["content"])
    except (json.JSONDecodeError, KeyError, IndexError):
        return None

    return validate_parsed(parsed)


def infer(
    text: str, context_app: "Optional[str]" = None, screen_context: "Optional[str]" = None
) -> Optional[dict]:
    """
    Validated action dict (action "none"/"no_match" count as valid), or None if the output was invalid.
    Serialized against prewarm() via _lock: waits for it rather than racing on the same Llama object.
    """
    with _lock:
        return _run_inference(text, context_app, screen_context)


def prewarm() -> bool:
    """
    Warm the KV cache with the system prompt's prefix: load KV_CACHE_PATH or, if missing, unreadable or
    from another template, run one discarded inference (PREWARM_UTTERANCE) and save the result. The cost
    is prompt prefill, not model load. Meant for a background daemon thread (main._start_llm_prewarm).

    Never raises: an exception in that thread would leave _prewarm_state stuck at "warming", which
    callers treat as "in progress", disabling every later prewarm. Returns whether the model is warm.
    """
    global _prewarm_state, _call_count
    if _prewarm_state in ("warming", "warm"):
        return _prewarm_state == "warm"
    _prewarm_state = "warming"
    try:
        with _lock:
            llm = _get_llm()
            if _load_kv_cache(llm):
                # Loaded, not inferred: still bump call_count so main.py's llm_cold stays truthful.
                _call_count = max(_call_count, 1)
            else:
                _run_inference(PREWARM_UTTERANCE)
                _save_kv_cache(llm)
        _prewarm_state = "warm"
        return True
    except Exception:
        _prewarm_state = "failed"
        return False
