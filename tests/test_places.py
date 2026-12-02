"""places.py: the exact name lookup for repos and folders, and how its tables join the registries."""

import pytest

import apps_registry
import intent_matcher
import llm_intent
import places


@pytest.mark.parametrize(
    "text, label",
    [
        ("open haystack", "focus_vscode_repo:haystack"),
        ("Open Haystack.", "focus_vscode_repo:haystack"),
        ("hey jarvis, can you open the haystack repo in vs code", "focus_vscode_repo:haystack"),
        ("open notes", "focus_vscode_repo:notes"),
        ("open my notes", "focus_vscode_repo:notes"),
        ("open bdk wallet", "focus_vscode_repo:bdk_wallet"),
        ("open vdk wallet", "focus_vscode_repo:bdk_wallet"),  # a real mishearing from the log
        ("open bdk_wallet", "focus_vscode_repo:bdk_wallet"),
        ("switch to portfolio", "focus_vscode_repo:portfolio"),
        ("go to the jarvis project", "focus_vscode_repo:jarvis"),
        ("open Djed-Solidity", "focus_vscode_repo:djed_solidity"),
        ("open djed shu", "focus_vscode_repo:djedshu"),
        ("open programming bitcoin", "focus_vscode_repo:programming_bitcoin"),
        ("open downloads", "focus_or_launch_app:downloads"),
        ("could you please open my downloads folder for me", "focus_or_launch_app:downloads"),
        ("open desktop", "focus_or_launch_app:desktop_folder"),
        ("open up my documents", "focus_or_launch_app:documents"),
        ("show me my screenshots", "focus_or_launch_app:screenshots"),
        ("open the C: drive", "focus_or_launch_app:local_disk_c"),
        ("open see drive", "focus_or_launch_app:local_disk_c"),
        ("open local disk c in file explorer", "focus_or_launch_app:local_disk_c"),
    ],
)
def test_resolve_names_a_place(text, label):
    assert places.resolve(text) == label


@pytest.mark.parametrize(
    "text",
    [
        "open d drive",  # one letter from "c drive": must stay with the matcher's D-drive seed
        "open the next desktop",
        "go to desktop",  # virtual-desktop vocabulary, not the Desktop folder
        "switch to desktop 2",
        "take a screenshot",
        "take a note",
        "haystack",  # a bare name with no verb is never enough
        "bdk",
        "open",
        "open file explorer",
        "open vs code",
        "open downloads and documents",
        "open game of thrones",
        "is downloads open",
        "",
    ],
)
def test_resolve_leaves_everything_else_to_the_matcher(text):
    assert places.resolve(text) is None


def test_no_existing_seed_phrase_is_captured_by_a_place():
    # A place name that shadowed a seed would silently reroute an existing command.
    for label, seeds in intent_matcher.INTENTS.items():
        for seed in seeds:
            assert places.resolve(seed) is None, (label, seed)


def test_spoken_names_are_unambiguous_across_repos_and_folders():
    names = [places._normalize(n) for table in (places.REPOS, places.FOLDERS) for e in table.values() for n in e["names"]]
    assert len(names) == len(set(names))


def test_find_repo_accepts_key_folder_and_spoken_forms_only():
    assert places.find_repo("bdk_wallet") == "bdk_wallet"
    assert places.find_repo("BDK Wallet") == "bdk_wallet"
    assert places.find_repo("portfolio-yogesh0509") == "portfolio"
    assert places.find_repo("payments_api") is None
    assert places.find_repo("") is None


def test_repo_launch_command_is_a_fixed_string_naming_the_folder_uri():
    command = places.repo_launch_command("haystack")
    assert command.endswith('--folder-uri "vscode-remote://wsl+ubuntu-24.04/home/yogesh0509/Haystack"')
    assert "Code.exe" in command


def test_folders_are_registered_apps_but_never_shown_to_the_llm():
    # Folder keys in the LLM enum would grow the prompt and invalidate the persisted KV cache.
    for key in places.FOLDERS:
        assert key in apps_registry.APPS
        assert key not in apps_registry.CURATED_APP_KEYS
        assert key not in llm_intent.LLM_APP_KEYS
    assert not set(places.FOLDER_APPS) & set(apps_registry._CURATED_APPS)


def test_a_folder_window_still_resolves_to_file_explorer_first():
    keys = list(apps_registry.APPS)
    assert keys.index("file_explorer") < min(keys.index(k) for k in places.FOLDERS)


def test_terminal_launches_the_wsl_profile():
    assert apps_registry.APPS["terminal"]["launch_command"] == "start wt.exe -p Ubuntu-24.04"
