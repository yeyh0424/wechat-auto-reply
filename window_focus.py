"""Foreground acquisition is a resumable condition, not a fatal read error."""
from __future__ import annotations

from threading import Event

from ui_recovery import AutomationPaused, ReadCancelled


class FocusUnavailable(AutomationPaused):
    """Raised before an input action when the user must activate WeChat."""


def activate_wechat_on_start() -> bool:
    """Request activation directly from the user's Start-button handler.

    Only native window APIs are used here; UI Automation stays on the MTA
    worker. The request remains subject to normal Windows foreground rules.
    """
    import psutil
    import win32gui
    import win32process
    from ui_recovery import find_wechat_window
    handle = find_wechat_window(
        win32gui,
        lambda hwnd: win32process.GetWindowThreadProcessId(hwnd)[1],
        lambda pid: psutil.Process(pid).name(),
    )
    win32gui.ShowWindow(handle, 9)  # SW_RESTORE
    try:
        win32gui.SetForegroundWindow(handle)
    except Exception:
        return False
    return has_foreground(win32gui, handle)


def has_foreground(gui, target: int) -> bool:
    foreground = gui.GetForegroundWindow()
    if foreground == target:
        return True
    if not foreground:
        return False
    try:
        # Accept a child of the exact target, not arbitrary windows belonging
        # to WeChat or owned dialogs that could intercept input.
        return gui.GetAncestor(foreground, 2) == target  # GA_ROOT
    except Exception:
        return False


def require_foreground(window, gui, stop: Event, checks=8, interval=0.08):
    if stop.is_set():
        raise ReadCancelled()
    target = window.handle
    if has_foreground(gui, target):
        return
    # A best-effort request through the normal Windows API. Do not bypass
    # foreground locks with synthetic Alt keys or AttachThreadInput.
    try:
        gui.SetForegroundWindow(target)
    except Exception:
        pass
    for _ in range(checks):
        if stop.is_set():
            raise ReadCancelled()
        if has_foreground(gui, target):
            return
        if stop.wait(interval):
            raise ReadCancelled()
    raise FocusUnavailable("等待微信切到前景；請點一下微信主視窗，程式會自動繼續。")
