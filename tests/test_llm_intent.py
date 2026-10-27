"""validate_parsed / _build_messages: re-validation and prompt assembly.

Never imports the real Llama/GGUF model.
"""

from llm_intent import _NO_PARAM_ACTION_NAMES, _build_messages, validate_parsed


def test_accepts_well_formed_focus_action():
    parsed = {"action": "focus_or_launch_app", "app": "chrome", "direction": "none", "repo": ""}
    assert validate_parsed(parsed) == parsed


def test_accepts_start_dictation():
    # Meta intent: main.py checks only parsed["action"]; other fields must not cause a decline.
    parsed = validate_parsed({"action": "start_dictation", "app": "none", "direction": "none", "repo": ""})
    assert parsed is not None
    assert parsed["action"] == "start_dictation"


def test_start_dictation_tolerates_stray_values_in_unused_fields():
    parsed = validate_parsed({"action": "start_dictation", "app": "chrome", "direction": "next", "repo": "x"})
    assert parsed is not None
    assert parsed["action"] == "start_dictation"


def test_accepts_well_formed_switch_desktop():
    parsed = {"action": "switch_desktop", "app": "none", "direction": "next", "repo": ""}
    assert validate_parsed(parsed) == parsed


def test_accepts_well_formed_focus_vscode_repo():
    parsed = {"action": "focus_vscode_repo", "app": "vscode", "direction": "none", "repo": "bdk_wallet"}
    assert validate_parsed(parsed) == parsed


def test_rejects_unknown_action():
    assert validate_parsed({"action": "delete_system32", "app": "none", "direction": "none", "repo": ""}) is None


def test_rejects_unregistered_app():
    assert validate_parsed({"action": "focus_or_launch_app", "app": "notepad", "direction": "none", "repo": ""}) is None


def test_rejects_bad_direction():
    assert validate_parsed({"action": "switch_desktop", "app": "none", "direction": "sideways", "repo": ""}) is None


def test_rejects_non_string_repo():
    assert validate_parsed({"action": "focus_vscode_repo", "app": "vscode", "direction": "none", "repo": 123}) is None


def test_declines_app_action_with_app_none():
    # Missing required parameter (model latching onto chatter) must decline, not dispatch.
    for action in ("focus_or_launch_app", "minimize_app", "maximize_app", "count_app_windows"):
        assert validate_parsed({"action": action, "app": "none", "direction": "none", "repo": ""}) is None


def test_declines_switch_desktop_with_direction_none():
    assert validate_parsed({"action": "switch_desktop", "app": "none", "direction": "none", "repo": ""}) is None


def test_declines_switch_desktop_with_left_or_right():
    # switch_desktop takes next/previous only; left/right belong to snap_window.
    for bad_direction in ("left", "right"):
        assert validate_parsed({"action": "switch_desktop", "app": "none", "direction": bad_direction, "repo": ""}) is None


def test_accepts_well_formed_snap_window():
    for direction in ("left", "right"):
        parsed = {"action": "snap_window", "app": "none", "direction": direction, "repo": ""}
        assert validate_parsed(parsed) == parsed


def test_declines_snap_window_with_next_or_previous():
    for bad_direction in ("next", "previous", "none"):
        assert validate_parsed({"action": "snap_window", "app": "none", "direction": bad_direction, "repo": ""}) is None


def test_accepts_no_param_actions():
    for action in _NO_PARAM_ACTION_NAMES:
        parsed = {"action": action, "app": "none", "direction": "none", "repo": ""}
        assert validate_parsed(parsed) == parsed


def test_no_param_actions_tolerate_stray_values_in_unused_fields():
    # Lenient on purpose: these dispatch with no arguments, so stray values are harmless.
    parsed = validate_parsed({"action": "volume_up", "app": "chrome", "direction": "next", "repo": "x"})
    assert parsed is not None
    assert parsed["action"] == "volume_up"


def test_declines_focus_vscode_repo_with_blank_repo():
    assert validate_parsed({"action": "focus_vscode_repo", "app": "vscode", "direction": "none", "repo": "   "}) is None


def test_action_none_is_a_valid_chat_outcome_not_a_decline():
    # "none" is the small-talk path (main speaks "reply"), distinct from a malformed response.
    parsed = validate_parsed(
        {"action": "none", "app": "none", "direction": "none", "repo": "", "reply": "All systems nominal, sir."}
    )
    assert parsed == {
        "action": "none",
        "app": "none",
        "direction": "none",
        "repo": "",
        "reply": "All systems nominal, sir.",
    }


def test_action_none_tolerates_missing_or_non_string_reply():
    assert validate_parsed({"action": "none", "app": "none", "direction": "none", "repo": ""})["reply"] == ""
    assert (
        validate_parsed({"action": "none", "app": "none", "direction": "none", "repo": "", "reply": 123})["reply"]
        == ""
    )


def test_rejects_missing_fields_gracefully():
    assert validate_parsed({}) is None
    assert validate_parsed({"action": "focus_or_launch_app"}) is None


def test_build_messages_without_context_is_system_then_user():
    messages = _build_messages("open chrome")
    assert [m["role"] for m in messages] == ["system", "user"]
    assert messages[-1] == {"role": "user", "content": "open chrome"}


def test_build_messages_with_context_inserts_a_context_system_message():
    messages = _build_messages("minimize it", context_app="chrome")
    assert [m["role"] for m in messages] == ["system", "system", "user"]
    assert 'app is "chrome"' in messages[1]["content"]
    assert messages[-1] == {"role": "user", "content": "minimize it"}


def test_build_messages_omits_context_message_when_falsy():
    assert len(_build_messages("open chrome", context_app=None)) == 2
    assert len(_build_messages("open chrome", context_app="")) == 2


def test_no_match_is_a_valid_abstain_outcome():
    # Model's own abstain: silent in main.py, unlike the "none" chat path.
    parsed = validate_parsed(
        {"action": "no_match", "app": "none", "direction": "none", "repo": "", "reply": ""}
    )
    assert parsed == {"action": "no_match", "app": "none", "direction": "none", "repo": "", "reply": ""}


def test_no_match_forces_reply_empty_even_if_model_wrote_one():
    # Fail closed: an abstain must never become speech, so reply is force-emptied.
    parsed = validate_parsed(
        {"action": "no_match", "app": "none", "direction": "none", "repo": "", "reply": "I don't know, sir."}
    )
    assert parsed["reply"] == ""


def test_no_match_tolerates_stray_values_in_unused_fields():
    parsed = validate_parsed({"action": "no_match", "app": "chrome", "direction": "next", "repo": "x", "reply": "x"})
    assert parsed == {"action": "no_match", "app": "none", "direction": "none", "repo": "", "reply": ""}


def test_llm_app_keys_matches_the_schema_enum():
    # Prompt and grammar must share one source of truth, or the model picks from a list it cannot see.
    from llm_intent import LLM_APP_KEYS, SCHEMA

    assert SCHEMA["properties"]["app"]["enum"] == [*LLM_APP_KEYS, "none"]


def test_llm_app_keys_names_all_appear_in_the_prompt_text():
    from llm_intent import LLM_APP_KEYS, SYSTEM_PROMPT_TEMPLATE

    for app_key in LLM_APP_KEYS:
        assert app_key in SYSTEM_PROMPT_TEMPLATE


def test_system_prompt_template_stays_within_a_shrink_budget():
    # Char-budget proxy for the token budget; raises are recorded in
    # docs/decisions/llm-latency.md, so do not bump silently.
    from llm_intent import SYSTEM_PROMPT_TEMPLATE

    assert len(SYSTEM_PROMPT_TEMPLATE) < 4400


def test_prompt_repo_example_is_not_a_real_user_repo_name_regression():
    # Bare noise ("bdk") collapsed onto a real repo name used as the only example; keep it fictional.
    from llm_intent import SYSTEM_PROMPT_TEMPLATE

    assert "bdk" not in SYSTEM_PROMPT_TEMPLATE.lower()


def test_rejects_no_match_missing_from_action_enum_regression():
    # "no_match" is its own outcome; treating it as malformed would hide main.py's llm_abstain stat.
    assert validate_parsed({"action": "no_match", "app": "none", "direction": "none", "repo": "", "reply": ""}) is not None


def test_build_messages_with_screen_context_only():
    messages = _build_messages("what's this page about", screen_context='Chrome -- "github.com" on your monitor')
    assert [m["role"] for m in messages] == ["system", "system", "user"]
    assert "you're currently looking at" in messages[1]["content"]
    assert 'Chrome -- "github.com" on your monitor' in messages[1]["content"]


def test_build_messages_merges_context_app_and_screen_context_into_one_message():
    # Both must land in the SAME second system message (KV-prefix reuse), never a third.
    messages = _build_messages("move this to the other screen", context_app="chrome", screen_context="Chrome -- on your monitor")
    assert [m["role"] for m in messages] == ["system", "system", "user"]
    assert 'app is "chrome"' in messages[1]["content"]
    assert "Chrome -- on your monitor" in messages[1]["content"]


def test_build_messages_screen_context_alone_omits_context_app_phrasing():
    messages = _build_messages("what's this", screen_context="Chrome -- on your monitor")
    assert 'app is' not in messages[1]["content"]


def test_build_messages_with_neither_is_unchanged():
    # Adding screen_context must not change the two-message format when absent.
    assert len(_build_messages("open chrome")) == 2
