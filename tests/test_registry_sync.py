"""
The action lists that must agree: actions.ACTIONS, llm_intent's two lists,
intent_matcher.INTENTS seeds, and dispatch_llm_action's routing.
"""

import pytest

import actions
import intent_matcher
import llm_intent

LLM_ONLY_META = {"start_dictation"}
SEED_META = {"disable_listening", "enable_listening", "social_ack", "social_thanks", "start_dictation"}
# Reachable by LLM (or a labelled fast-path seed) only, deliberately without bare seeds.
NO_BARE_SEED = {"count_app_windows", "focus_vscode_repo", "maximize_app"}
# Seeds only, deliberately absent from the LLM's lists (docs/decisions/places.md).
FAST_PATH_ONLY = {"play_music"}

_DUMMY_PARSED = {"app": "chrome", "direction": "next", "repo": "x"}


def test_llm_action_names_match_actions():
    assert set(llm_intent._ACTION_NAMES) - LLM_ONLY_META == set(actions.ACTIONS) - FAST_PATH_ONLY


def test_no_param_lists_match():
    assert set(llm_intent._NO_PARAM_ACTION_NAMES) == set(actions._NO_PARAM_ACTIONS) - FAST_PATH_ONLY


def test_fast_path_only_actions_have_seeds():
    assert FAST_PATH_ONLY <= set(intent_matcher.INTENTS) & set(actions.ACTIONS)


def test_seed_label_prefixes_are_real_actions_or_meta():
    prefixes = {label.split(":")[0] for label in intent_matcher.INTENTS}
    assert prefixes <= set(actions.ACTIONS) | SEED_META


def test_every_action_has_seeds_except_the_allowlist():
    prefixes = {label.split(":")[0] for label in intent_matcher.INTENTS}
    assert set(actions.ACTIONS) - prefixes == NO_BARE_SEED


@pytest.mark.parametrize("action", sorted(actions.ACTIONS))
def test_every_action_reaches_a_dispatch_branch(action, monkeypatch):
    monkeypatch.setitem(actions.ACTIONS, action, lambda *a, **k: "ok")
    outcome = actions.dispatch_llm_action({"action": action, **_DUMMY_PARSED}, "text")
    assert outcome.status == "ok"
