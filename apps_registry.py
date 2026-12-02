"""
The registered-apps table: the security boundary for "open/minimize apps in general" (the LLM's
grammar and actions.py both restrict `app` to these keys). Entry fields: process_names (exe names
matched against open windows), window_class (required when the exe alone is ambiguous), title_contains
(optional title substring), launch_command (run when no window exists). APPS = _CURATED_APPS (add one
when an app needs precise disambiguation) + app_discovery's Start Menu scan (curated wins on
collision) + places.FOLDER_APPS. Fixed for the process's life: restart to pick up a new app.

Decisions: docs/decisions/intent-resolution.md
"""

from app_discovery import discover_apps
from places import FOLDER_APPS

_CURATED_APPS = {
    "chrome": {
        "process_names": ["chrome.exe"],
        "window_class": "Chrome_WidgetWin_1",
        "launch_command": 'start "" chrome.exe',
    },
    "discord": {
        "process_names": ["Discord.exe"],
        "window_class": "Chrome_WidgetWin_1",  # Discord is Electron too
        "launch_command": r'start "" "%LOCALAPPDATA%\Discord\Update.exe" --processStart Discord.exe',
    },
    "vscode": {
        "process_names": ["Code.exe"],
        "window_class": "Chrome_WidgetWin_1",  # VS Code is Electron too
        "launch_command": r'start "" "%LOCALAPPDATA%\Programs\Microsoft VS Code\Code.exe"',
    },
    "file_explorer": {
        "process_names": ["explorer.exe"],
        "window_class": "CabinetWClass",  # explorer.exe is also the desktop/taskbar -- this class is specifically file-browser windows
        "launch_command": "explorer.exe",
    },
    "settings": {
        "process_names": ["SystemSettings.exe"],
        "window_class": None,
        "launch_command": "start ms-settings:",
    },
    "local_disk_d": {
        "process_names": ["explorer.exe"],
        "window_class": "CabinetWClass",
        "title_contains": "(D:)",  # verified live: "Local Disk (D:) - File Explorer"
        "launch_command": "explorer.exe D:\\",
    },
    "terminal": {
        # Curated by hand: Windows Terminal is MSIX-packaged, invisible to app_discovery's .lnk scan.
        # wt.exe is the PATH launcher stub; the running process is WindowsTerminal.exe. "Terminal"
        # means a WSL shell: the profile is named so a changed default can't make it PowerShell.
        "process_names": ["WindowsTerminal.exe"],
        "window_class": "CASCADIA_HOSTING_WINDOW_CLASS",
        "launch_command": "start wt.exe -p Ubuntu-24.04",
    },
    "spotify": {
        # Curated by hand (MSIX build, invisible to discovery). window_class is shared with other
        # CEF apps, so _matches_app's exe check disambiguates. Launched via "spotify:" because the
        # WindowsApps Spotify.exe stub resolves to SpotifyMigrator.exe, not the client.
        "process_names": ["Spotify.exe"],
        "window_class": "Chrome_WidgetWin_1",
        "launch_command": "start spotify:",
    },
}

# Folders last: a folder window still resolves to the generic file_explorer entry first.
APPS = {**discover_apps(_CURATED_APPS), **_CURATED_APPS, **FOLDER_APPS}

# The curated subset, public so llm_intent can narrow the LLM's app enum without touching the
# private table.
CURATED_APP_KEYS = tuple(_CURATED_APPS.keys())
