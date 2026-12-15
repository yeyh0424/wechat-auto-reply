"""Bounded recovery for stale UI reads; never wrap message submission."""
from __future__ import annotations

import platform
import sys
import time
import traceback
from pathlib import Path
from threading import Event


UIA_ELEMENT_NOT_AVAILABLE = 0x80040201
WECHAT_TITLES = {"微信", "Weixin", "WeChat"}


class AutomationPaused(RuntimeError):
    """A temporary condition detected before modifying message text."""


class WindowUnavailable(AutomationPaused):
    """The native window or its UIA tree is temporarily unavailable."""


class WindowRecreated(AutomationPaused):
    """A different native window requires a new monitoring baseline."""


def find_wechat_window(gui, window_pid, process_name) -> int:
    """Resolve a real visible WeChat window, accepting all known titles."""
    matches = []
    def inspect_window(handle, _):
        if not gui.IsWindowVisible(handle) or gui.GetWindowText(handle) not in WECHAT_TITLES:
            return
        try:
            if process_name(window_pid(handle)).casefold() in {"weixin.exe", "wechat.exe"}:
                matches.append(handle)
        except (OSError, ProcessLookupError):
            return
    gui.EnumWindows(inspect_window, None)
    if not matches:
        raise WindowUnavailable("找不到可見的微信主視窗；等待你從工作列或系統匣開啟並登入微信後自動繼續。")
    if len(matches) != 1:
        raise RuntimeError("找到多個微信主視窗，請先保留一個已登入的視窗。")
    return matches[0]


class ReadCancelled(Exception):
    """The user stopped while a read was waiting for the UI to settle."""


def is_stale_element(exc: BaseException) -> bool:
    visited = set()
    while exc is not None and id(exc) not in visited:
        visited.add(id(exc))
        candidates = [getattr(exc, "hresult", None)]
        if exc.args:
            candidates.append(exc.args[0])
        if any(isinstance(code, int) and code & 0xFFFFFFFF == UIA_ELEMENT_NOT_AVAILABLE for code in candidates):
            return True
        exc = exc.__cause__ or exc.__context__
    return False


def read_with_retry(operation, stop: Event, refresh=None, report=None, attempts=3, delay=0.3):
    """Retry only operations that cannot send a message or modify its text."""
    for attempt in range(attempts):
        if stop.is_set():
            raise ReadCancelled()
        try:
            return operation()
        except Exception as exc:
            if not is_stale_element(exc) or attempt == attempts - 1:
                raise
            if report:
                report(f"微信介面元素已更新，正在重新取得（{attempt + 2}/{attempts}）…")
            if stop.wait(delay):
                raise ReadCancelled() from None
            if refresh:
                refresh()


def describe_error(exc: BaseException, phase: str) -> str:
    if is_stale_element(exc):
        return (
            f"{phase}失敗：微信介面元素無法取得（0x80040201）。"
            "請確認微信已登入、主視窗可見，再關閉並重新開啟本程式。"
            "若相同階段持續失敗，可能是此帳號未提供可讀取的無障礙介面。"
        )
    return f"{phase}失敗：{type(exc).__name__}: {exc}"


def save_diagnostic(filename: Path, phase: str, exc: BaseException) -> None:
    # Keep a small local traceback, without serializing settings or messages.
    if filename.exists() and filename.stat().st_size > 256_000:
        filename.replace(filename.with_suffix(".previous.log"))
    text = (
        f"\n{time.strftime('%Y-%m-%d %H:%M:%S')} | version=2.1 | stage={phase}\n"
        f"Python={sys.version.split()[0]} | OS={platform.system()} {platform.release()}\n"
        + "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    )
    with filename.open("a", encoding="utf-8") as stream:
        stream.write(text)
