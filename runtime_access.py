"""Explicit UAC elevation and verified priority for this app's own process."""
from __future__ import annotations

import ctypes
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path


ABOVE_NORMAL_PRIORITY_CLASS = 0x00008000
THREAD_PRIORITY_ABOVE_NORMAL = 1
PRIORITY_NAMES = {
    0x40: "閒置", 0x4000: "低於一般", 0x20: "一般",
    ABOVE_NORMAL_PRIORITY_CLASS: "高於一般", 0x80: "高", 0x100: "即時",
}
THREAD_NAMES = {-15: "閒置", -2: "最低", -1: "低於一般", 0: "一般",
                1: "高於一般", 2: "最高", 15: "時間關鍵"}


class ElevationError(RuntimeError):
    """Windows declined/could not complete the explicit administrator launch."""


@dataclass(frozen=True)
class PriorityReport:
    value: int | None
    warning: str = ""


def priority_name(value, worker=False):
    names = THREAD_NAMES if worker else PRIORITY_NAMES
    return names.get(value, "未確認" if value is None else f"未知（{value}）")


class WindowsRuntime:
    """All priority mutations use current-process/current-thread handles only."""
    def __init__(self):
        if os.name != "nt":
            raise OSError("本程式僅支援 Windows。")
        from ctypes import wintypes
        self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self.shell = ctypes.WinDLL("shell32", use_last_error=True)
        self.kernel.GetCurrentProcess.restype = wintypes.HANDLE
        self.kernel.GetCurrentThread.restype = wintypes.HANDLE
        self.kernel.SetPriorityClass.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        self.kernel.SetPriorityClass.restype = wintypes.BOOL
        self.kernel.GetPriorityClass.argtypes = [wintypes.HANDLE]
        self.kernel.GetPriorityClass.restype = wintypes.DWORD
        self.kernel.SetThreadPriority.argtypes = [wintypes.HANDLE, ctypes.c_int]
        self.kernel.SetThreadPriority.restype = wintypes.BOOL
        self.kernel.GetThreadPriority.argtypes = [wintypes.HANDLE]
        self.kernel.GetThreadPriority.restype = ctypes.c_int
        self.shell.IsUserAnAdmin.argtypes = []
        self.shell.IsUserAnAdmin.restype = wintypes.BOOL
        self.shell.ShellExecuteW.argtypes = [wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR,
                                           wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.c_int]
        self.shell.ShellExecuteW.restype = ctypes.c_void_p

    def is_admin(self):
        return bool(self.shell.IsUserAnAdmin())

    def launch_elevated(self, executable, parameters, directory):
        ctypes.set_last_error(0)
        result = self.shell.ShellExecuteW(None, "runas", executable, parameters, directory, 1)
        if int(result or 0) <= 32:
            error = ctypes.get_last_error()
            if error == 1223:
                raise ElevationError("已取消系統管理員啟動；請重新執行 start.bat，並在 Windows UAC 提示中允許。")
            raise ElevationError(f"Windows 未能以系統管理員啟動（Shell={result or 0}，WinError={error}）。")

    def set_process_priority(self, value):
        if not self.kernel.SetPriorityClass(self.kernel.GetCurrentProcess(), value):
            raise ctypes.WinError(ctypes.get_last_error())

    def get_process_priority(self):
        value = self.kernel.GetPriorityClass(self.kernel.GetCurrentProcess())
        if not value:
            raise ctypes.WinError(ctypes.get_last_error())
        return value

    def set_worker_priority(self, value):
        if not self.kernel.SetThreadPriority(self.kernel.GetCurrentThread(), value):
            raise ctypes.WinError(ctypes.get_last_error())

    def get_worker_priority(self):
        value = self.kernel.GetThreadPriority(self.kernel.GetCurrentThread())
        if value == 0x7FFFFFFF:
            raise ctypes.WinError(ctypes.get_last_error())
        return value


def ensure_administrator(runtime, script: Path, relaunched=False):
    """Return False in the parent after UAC launch, True in the elevated app.

    The child must independently pass the administrator check. The marker
    prevents relaunch loops and never substitutes for a token check.
    """
    if runtime.is_admin():
        return True
    if relaunched:
        raise ElevationError("Windows 未授予系統管理員權限，已停止啟動；請確認 UAC 提示與帳號權限。")
    source = script.resolve(strict=True)
    parameters = subprocess.list2cmdline([str(source), "--elevated-child"])
    runtime.launch_elevated(sys.executable, parameters, str(source.parent))
    return False


def configure_priority(runtime, worker=False):
    """Request above-normal priority, then query the actual result separately."""
    setter = runtime.set_worker_priority if worker else runtime.set_process_priority
    getter = runtime.get_worker_priority if worker else runtime.get_process_priority
    target = THREAD_PRIORITY_ABOVE_NORMAL if worker else ABOVE_NORMAL_PRIORITY_CLASS
    warnings = []
    try:
        setter(target)
    except OSError as exc:
        warnings.append(f"無法提高優先級：{exc}")
    try:
        actual = getter()
    except OSError as exc:
        actual = None
        warnings.append(f"無法讀取實際優先級：{exc}")
    if actual is not None and actual != target:
        warnings.append(f"優先級未達到要求，目前為「{priority_name(actual, worker)}」。")
    return PriorityReport(actual, "；".join(warnings))
