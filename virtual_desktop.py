"""
Virtual-desktop membership via the documented IVirtualDesktopManager COM interface (no
reverse-engineered internal interfaces). GetWindowDesktopId/MoveWindowToDesktop are declared to
keep the vtable right but never called.

Decisions: docs/decisions/screens-windows.md
"""

import ctypes
import threading
from ctypes import wintypes

import comtypes
from comtypes import COMMETHOD, GUID, HRESULT, IUnknown

CLSID_VirtualDesktopManager = GUID("{AA509086-5CA9-4C25-8F95-589D3C07B48A}")
IID_IVirtualDesktopManager = GUID("{A5CD92FF-29BE-454C-8D04-D82879FB3F1B}")


class IVirtualDesktopManager(IUnknown):
    _case_insensitive_ = True
    _iid_ = IID_IVirtualDesktopManager
    _methods_ = [
        COMMETHOD(
            [],
            HRESULT,
            "IsWindowOnCurrentVirtualDesktop",
            (["in"], wintypes.HWND, "topLevelWindow"),
            (["out"], ctypes.POINTER(wintypes.BOOL), "onCurrentDesktop"),
        ),
        COMMETHOD(
            [],
            HRESULT,
            "GetWindowDesktopId",
            (["in"], wintypes.HWND, "topLevelWindow"),
            (["out"], ctypes.POINTER(GUID), "desktopId"),
        ),
        COMMETHOD(
            [],
            HRESULT,
            "MoveWindowToDesktop",
            (["in"], wintypes.HWND, "topLevelWindow"),
            (["in"], ctypes.POINTER(GUID), "desktopId"),
        ),
    ]


_thread_local = threading.local()

# Bumped by invalidate(); a thread whose manager predates the current
# generation builds a fresh one on its next call.
_generation = 0


def invalidate() -> None:
    """
    Drop every thread's cached manager. Called once explorer.exe has restarted
    (actions.restart_explorer): a manager built against the old shell may answer wrongly,
    indistinguishable from the fail-closed False.
    """
    global _generation
    _generation += 1


def _get_manager():
    """
    Thread-local COM manager (one CoCreateInstance per thread, a few ms).

    Never a shared global: a raw comtypes pointer must not cross threads, and a cross-thread
    manager silently returned False for windows that were on the current desktop. Callers include
    the listener thread and per-press push-to-talk workers.
    """
    if not hasattr(_thread_local, "manager") or _thread_local.generation != _generation:
        if not hasattr(_thread_local, "manager"):
            comtypes.CoInitialize()
        # In-process server (twinapi/shell): CLSCTX_LOCAL_SERVER fails with "Class not registered".
        _thread_local.manager = comtypes.CoCreateInstance(
            CLSID_VirtualDesktopManager,
            interface=IVirtualDesktopManager,
            clsctx=comtypes.CLSCTX_INPROC_SERVER,
        )
        _thread_local.generation = _generation
    return _thread_local.manager


def is_window_on_current_desktop(hwnd: int) -> bool:
    """
    True only if confirmed. Fails CLOSED (unconfirmed = not on this desktop): SetForegroundWindow
    on a window on another desktop makes Windows switch the user's desktop. Worst case is a
    redundant extra window.
    """
    try:
        return bool(_get_manager().IsWindowOnCurrentVirtualDesktop(hwnd))
    except Exception:
        return False
