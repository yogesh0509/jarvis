"""
Standalone benchmark and accuracy check for the local LLM intent fallback (llm_intent.py).
Run by hand after changing the model, prompt, or schema.

Times the COLD first call separately from the warm average (production pays the cold cost once;
warming up first hides it), reports prompt/completion token counts from the API's "usage" field
so a prefill regression can be told from a decode-length one, and checks each utterance's
action name against an expected value.

Decisions: docs/decisions/llm-latency.md
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import json
import time

from llama_cpp import Llama
from llama_cpp.llama_grammar import LlamaGrammar

from llm_intent import MODEL_PATH, SCHEMA, _system_prompt

SYSTEM_PROMPT = _system_prompt()
# Imported from llm_intent so the benchmark cannot drift from the live prompt/schema.
# Recomputed per run: _system_prompt() bakes in the current date/time.

# (utterance, expected_action). Chat replies ("none") and abstains ("no_match") are checked by
# action name only; reply wording is non-deterministic.
TEST_UTTERANCES = [
    ("open chrome", "focus_or_launch_app"),  # fast-path baseline
    ("hey can you pull up chrome for me real quick", "focus_or_launch_app"),  # paraphrase
    ("minimize chrome please", "minimize_app"),
    ("can you open discord", "focus_or_launch_app"),
    ("close vs code", "minimize_app"),  # "close" means minimize
    ("open up visual studio code", "focus_or_launch_app"),
    ("pull up the file explorer", "focus_or_launch_app"),
    ("open settings", "focus_or_launch_app"),
    ("open my d drive", "focus_or_launch_app"),
    ("switch to the next desktop", "switch_desktop"),
    ("go back to the previous desktop", "switch_desktop"),
    ("can you go to the bdk wallet repo in vscode", "focus_vscode_repo"),
    ("switch over to the hashstack window in vs code", "focus_vscode_repo"),
    ("how many chrome windows do i have open right now", "count_app_windows"),
    ("what's the weather like today", "none"),  # should map to none + a spoken reply
    ("what time is it", "none"),  # should map to none + the actual current time
    ("thank you", "none"),  # should map to none + a short acknowledgement
    ("tell me a joke", "none"),  # should map to none + something in character
    # --- actions whose few-shot examples were dropped: must work from the enum + rules ---
    ("snap this window to the right", "snap_window"),
    ("move vs code from a laptop screen to monitor", "move_to_monitor"),
    ("maximize discord", "maximize_app"),
    ("skip this track", "media_next_track"),
    ("mute", "toggle_mute"),
    ("take dictation for me", "start_dictation"),
    ("explorer is acting up, give it a restart", "restart_explorer"),
    ("my taskbar froze, can you reset it", "restart_explorer"),
    ("open notepad", "none"),  # not registered -- must decline, never guess
    # --- abstain path: real hallucinated transcripts that must give no_match, not a dispatch ---
    ("or been grown for me", "no_match"),
    ("hey job is", "no_match"),
    ("follow down", "no_match"),
]


def _time_call(llm, grammar, utterance: str):
    t0 = time.perf_counter()
    result = llm.create_chat_completion(
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": utterance},
        ],
        grammar=grammar,
        temperature=0.0,
        max_tokens=220,  # matches llm_intent.infer()
    )
    elapsed = time.perf_counter() - t0
    return elapsed, result


def main():
    print("Loading model (this is NOT the number that matters for cold latency -- see below)...")
    t0 = time.perf_counter()
    llm = Llama(model_path=str(MODEL_PATH), n_ctx=2048, n_threads=4, n_threads_batch=4, verbose=False)
    print(f"  Llama(...) construction: {time.perf_counter() - t0:.2f}s")

    grammar = LlamaGrammar.from_json_schema(json.dumps(SCHEMA), verbose=False)

    prompt_chars = len(SYSTEM_PROMPT)
    print(f"\nSystem prompt: {prompt_chars} chars")

    print("\n--- COLD call (this is the number production actually pays on first use) ---")
    cold_elapsed, cold_result = _time_call(llm, grammar, TEST_UTTERANCES[0][0])
    usage = cold_result.get("usage", {})
    print(f"  {cold_elapsed:.2f}s  prompt_tokens={usage.get('prompt_tokens')}  completion_tokens={usage.get('completion_tokens')}")
    print(f"        -> {cold_result['choices'][0]['message']['content']}")

    print("\n--- warm calls (KV prefix already resident -- this is the *repeat* cost, not the first) ---")
    total = 0.0
    passed = 0
    failed = []
    for utterance, expected_action in TEST_UTTERANCES[1:]:
        elapsed, result = _time_call(llm, grammar, utterance)
        total += elapsed
        content = result["choices"][0]["message"]["content"]
        usage = result.get("usage", {})
        try:
            action = json.loads(content).get("action")
        except json.JSONDecodeError:
            action = "<invalid JSON>"
        ok = action == expected_action
        passed += ok
        if not ok:
            failed.append((utterance, expected_action, action))
        mark = "OK  " if ok else "FAIL"
        print(
            f"{mark}  {elapsed:5.2f}s  prompt={usage.get('prompt_tokens')!s:>4} "
            f'completion={usage.get("completion_tokens")!s:>3}  "{utterance}"'
        )
        print(f"          -> {content}")

    n_warm = len(TEST_UTTERANCES) - 1
    print(f"\nWarm average: {total / n_warm:.2f}s per inference over {n_warm} calls")
    print(f"Accuracy (warm calls only, action-name match): {passed}/{n_warm}")
    if failed:
        print("\nFailed:")
        for utterance, expected_action, action in failed:
            print(f'  "{utterance}" -> expected action={expected_action!r}, got {action!r}')


if __name__ == "__main__":
    main()
