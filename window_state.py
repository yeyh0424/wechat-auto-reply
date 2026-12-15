"""Native window readiness checks before reading or interacting with WeChat."""
from threading import Event

from ui_recovery import ReadCancelled, WindowUnavailable


def require_window_ready(handle: int, gui, stop: Event, checks=8, interval=0.1):
    """Restore a minimized window once, then wait a bounded time for it.

    Native IsIconic is used instead of a cached UIA WindowPattern. A hidden
    tray window is left for the user to reopen. No foreground request or
    input is issued here, and Stop interrupts the wait.
    """
    if stop.is_set():
        raise ReadCancelled()
    if not handle or not gui.IsWindow(handle):
        raise WindowUnavailable("等待微信主視窗開啟；開啟並登入微信後會自動繼續。")
    if not gui.IsWindowVisible(handle):
        raise WindowUnavailable("微信主視窗已隱藏；等待你從工作列或系統匣開啟後自動繼續。")
    if not gui.IsIconic(handle):
        return
    try:
        gui.ShowWindow(handle, 9)  # SW_RESTORE, once per readiness check
    except Exception:
        # A racing close/restore is handled by the native checks below.
        pass
    for _ in range(checks):
        if stop.is_set():
            raise ReadCancelled()
        if not gui.IsWindow(handle):
            break
        if gui.IsWindowVisible(handle) and not gui.IsIconic(handle):
            return
        if stop.wait(interval):
            raise ReadCancelled()
    raise WindowUnavailable("等待微信從最小化狀態還原；請點開微信主視窗，程式會自動繼續。")
