"""
Expands apps_registry.APPS at import from the Start Menu's .lnk shortcuts (fixed for the process's
life; never overrides a curated entry). Only shortcuts resolving to an existing .exe count, minus
exes a curated entry already covers. Entries get window_class None (unknowable until the app runs),
so they match on the owning exe name alone (windows of one exe that need a class or title to tell
apart must be curated; see actions._matches_app). They have no fast-path seeds and aren't in the
LLM's app enum: curate one by hand to make it voice-targetable.

Decisions: docs/decisions/intent-resolution.md
"""

import os
from pathlib import Path

import win32com.client

_START_MENU_DIRS = [
    Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs",
    Path(os.environ.get("PROGRAMDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs",
]

# Shortcut names (not targets) skipped outright: cheap to filter before the COM resolver. "(x86)"/
# "x86": a legacy 32-bit duplicate beside the real shortcut (e.g. "Windows PowerShell (x86)").
_SKIP_NAME_SUBSTRINGS = (
    "uninstall",
    "readme",
    "release notes",
    "documentation",
    "help",
    "website",
    "license",
    "(x86)",
    "x86",
    "administrative tools",
)

# Start Menu subfolders that are Windows' admin/accessibility utility dumping ground (regedit,
# msconfig, narrator, ...); matched against every folder component, not just the parent.
_SKIP_FOLDER_NAMES = {"administrative tools", "accessibility", "system tools", "startup"}

# Length cap (a simple check) on shortcut names: some driver utilities run to 90+ characters, a
# useless voice target.
_MAX_NAME_LENGTH = 60


def _normalize_key(name: str) -> str:
    key = "".join(c.lower() if c.isalnum() else "_" for c in name)
    while "__" in key:
        key = key.replace("__", "_")
    return key.strip("_")


def _resolve_shortcut_target(shell, lnk_path: Path) -> "str | None":
    try:
        target = shell.CreateShortCut(str(lnk_path)).TargetPath
    except Exception:
        # Any one shortcut being corrupt/unreadable shouldn't sink the
        # whole scan -- skip it and move on.
        return None
    if not target or not target.lower().endswith(".exe"):
        return None
    if not os.path.isfile(target):
        return None
    return target


def discover_apps(curated: dict) -> dict:
    """
    New APPS-shaped entries for Start Menu shortcuts not already covered by `curated` (matched by
    target exe name, not shortcut name); never overwrites a curated entry. Fails closed to {} on any
    error: a convenience layer must not crash startup.
    """
    try:
        curated_exe_names = {exe.lower() for entry in curated.values() for exe in entry.get("process_names", [])}
        discovered: dict = {}

        shell = win32com.client.Dispatch("WScript.Shell")

        for start_dir in _START_MENU_DIRS:
            if not start_dir.is_dir():
                continue
            for lnk_path in start_dir.rglob("*.lnk"):
                name = lnk_path.stem
                if len(name) > _MAX_NAME_LENGTH:
                    continue
                if any(skip in name.lower() for skip in _SKIP_NAME_SUBSTRINGS):
                    continue
                folder_parts = lnk_path.relative_to(start_dir).parts[:-1]
                if any(part.lower() in _SKIP_FOLDER_NAMES for part in folder_parts):
                    continue

                key = _normalize_key(name)
                if not key or key in curated or key in discovered:
                    continue

                target = _resolve_shortcut_target(shell, lnk_path)
                if target is None:
                    continue

                exe_name = os.path.basename(target).lower()
                if exe_name in curated_exe_names:
                    continue

                discovered[key] = {
                    "process_names": [os.path.basename(target)],
                    "window_class": None,
                    "launch_command": f'start "" "{target}"',
                }
                # First shortcut per exe wins; a later duplicate doesn't add a second, differently-keyed entry.
                curated_exe_names.add(exe_name)

        return discovered
    except Exception:
        return {}
