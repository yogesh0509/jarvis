"""
Named places: VS Code repos and Explorer folders opened by saying their name. resolve() is an exact
name lookup main runs before the embedding matcher; it only returns a label for an existing action,
and the LLM never sees these names. Fixed tables: restart to pick up a change.

Decisions: docs/decisions/places.md
"""

import re

_CODE_EXE = r'start "" "%LOCALAPPDATA%\Programs\Microsoft VS Code\Code.exe" --folder-uri '
_WSL = "vscode-remote://wsl+ubuntu-24.04/home/yogesh0509/"

# names: what may be said after the verb. folder: the workspace name VS Code shows in its title.
REPOS = {
    "haystack": {"spoken": "Haystack", "names": ("haystack",), "folder": "Haystack", "uri": _WSL + "Haystack"},
    "notes": {"spoken": "notes", "names": ("notes",), "folder": "notes", "uri": _WSL + "notes"},
    "bdk_wallet": {
        "spoken": "BDK wallet",
        "names": ("bdk wallet", "vdk wallet", "bdk"),
        "folder": "bdk_wallet",
        "uri": _WSL + "bdk_wallet",
    },
    "portfolio": {
        "spoken": "portfolio",
        "names": ("portfolio",),
        "folder": "portfolio-yogesh0509",
        "uri": _WSL + "portfolio-yogesh0509",
    },
    "jarvis": {"spoken": "Jarvis", "names": ("jarvis",), "folder": "jarvis", "uri": "file:///d:/jarvis"},
    "djed_solidity": {
        "spoken": "Djed Solidity",
        "names": ("djed solidity", "jed solidity"),
        "folder": "Djed-Solidity",
        "uri": _WSL + "AOSSIE/Djed-Solidity",
    },
    "djedshu": {
        "spoken": "DjedShu",
        "names": ("djedshu", "djed shu", "jed shu"),
        "folder": "DjedShu-Paper",
        "uri": _WSL + "AOSSIE/DjedShu-Paper",
    },
    "programming_bitcoin": {
        "spoken": "programming bitcoin",
        "names": ("programming bitcoin",),
        "folder": "programmingbitcoin",
        "uri": _WSL + "programmingbitcoin",
    },
}

# shell: names, not paths: OneDrive folder backup relocates Desktop, Documents and Pictures.
FOLDERS = {
    "downloads": {"names": ("downloads",), "title_contains": "Downloads", "target": "shell:Downloads"},
    "desktop_folder": {"names": ("desktop",), "title_contains": "Desktop", "target": "shell:Desktop"},
    "documents": {"names": ("documents",), "title_contains": "Documents", "target": "shell:Personal"},
    "screenshots": {"names": ("screenshots",), "title_contains": "Screenshots", "target": "shell:Screenshots"},
    "local_disk_c": {
        "names": ("c drive", "local disk c", "see drive", "sea drive"),
        "title_contains": "(C:)",
        "target": "C:\\",
    },
}

# apps_registry.APPS-shaped, so focus_or_launch_app handles a folder like any other app.
FOLDER_APPS = {
    key: {
        "process_names": ["explorer.exe"],
        "window_class": "CabinetWClass",
        "title_contains": entry["title_contains"],
        "launch_command": "explorer.exe " + entry["target"],
    }
    for key, entry in FOLDERS.items()
}

_LEAD_WORDS = {"hey", "jarvis", "okay", "ok", "please", "can", "could", "would", "will", "you", "just"}
_OPEN_VERBS = ("open up", "open", "bring up", "pull up", "show me", "launch")
# Repos only: "go to desktop" is virtual-desktop vocabulary, not the Desktop folder.
_GOTO_VERBS = ("go to", "switch to", "take me to", "jump to")
_FILLER_WORDS = {
    "my", "the", "a", "folder", "directory", "repo", "repository", "project", "window", "workspace",
    "in", "on", "vs", "code", "vscode", "visual", "studio", "file", "explorer", "for", "me", "please",
    "again", "now",
}


def _normalize(text: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9]+", " ", text.lower()).split())


def _name_index(table: dict, extra_fields: tuple = ()) -> "dict[str, str]":
    index = {}
    for key, entry in table.items():
        for name in (key, *entry["names"], *(entry[f] for f in extra_fields)):
            index[_normalize(name)] = key
    return index


_REPO_NAMES = _name_index(REPOS, ("folder",))
_FOLDER_NAMES = _name_index(FOLDERS)


def find_repo(name: str) -> "str | None":
    """REPOS key for a spoken or LLM-supplied repo name (exact after normalizing), else None."""
    return _REPO_NAMES.get(_normalize(name))


def repo_launch_command(repo_key: str) -> str:
    return f'{_CODE_EXE}"{REPOS[repo_key]["uri"]}"'


def resolve(text: str) -> "str | None":
    """
    Fast-path label ("focus_vscode_repo:haystack", "focus_or_launch_app:downloads") when the utterance
    is an open verb followed by exactly one known place name, else None. No fuzzy matching: "d drive"
    must never resolve to "c drive".
    """
    words = _normalize(text).split()
    while words and words[0] in _LEAD_WORDS:
        words.pop(0)
    rest = " ".join(words)
    verb = next((v for v in _OPEN_VERBS + _GOTO_VERBS if rest.startswith(v + " ")), None)
    if verb is None:
        return None
    name = " ".join(w for w in rest[len(verb) :].split() if w not in _FILLER_WORDS)
    if name in _REPO_NAMES:
        return f"focus_vscode_repo:{_REPO_NAMES[name]}"
    if verb in _OPEN_VERBS and name in _FOLDER_NAMES:
        return f"focus_or_launch_app:{_FOLDER_NAMES[name]}"
    return None
