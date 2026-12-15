"""A small Tkinter program for personal WeChat replies on Windows."""
from __future__ import annotations

import ctypes
import argparse
import os
import queue
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, scrolledtext, ttk

# pywin32/comtypes inspect this on their first import. All automation lives on
# one non-UI MTA thread for the entire lifetime of this app.
sys.coinit_flags = 0

from reply_core import AllFriendsSession, Settings, parse_rule_lines
from runtime_access import ElevationError, PriorityReport, WindowsRuntime, configure_priority, ensure_administrator, priority_name
from ui_recovery import AutomationPaused, ReadCancelled, WindowRecreated, describe_error, save_diagnostic
from window_focus import activate_wechat_on_start


BASE = Path(__file__).resolve().parent
CONFIG = BASE / "config.json"
DIAGNOSTIC = BASE / "diagnostics.log"


class App(tk.Tk):
    def __init__(self, runtime=None, process_priority=None):
        super().__init__()
        self.title("微信所有好友自動回覆 v2.1")
        self.geometry("840x1140")
        self.minsize(780, 1000)
        self.option_add("*Font", ("Microsoft JhengHei UI", 10))
        self.events = queue.Queue()
        self.stop_event = threading.Event()
        self.worker = None
        self.jobs = queue.Queue()
        self.running = False
        self.closing = False
        self.settings_error = ""
        self.runtime = runtime if runtime is not None else WindowsRuntime()
        if process_priority is None:
            try:
                process_priority = PriorityReport(self.runtime.get_process_priority())
            except OSError as exc:
                process_priority = PriorityReport(None, str(exc))
        self.process_priority = process_priority
        self.admin_label = "系統管理員" if self.runtime.is_admin() else "一般使用者"
        self.worker_priority_label = "尚未啟動"
        self.access_status = tk.StringVar(value=self.access_summary())
        try:
            settings = Settings.load(CONFIG)
        except (OSError, ValueError) as exc:
            settings = Settings()
            self.settings_error = str(exc)
        self.cooldown = tk.StringVar(value=str(settings.cooldown_seconds))
        # Each launch starts in preview mode; sending is an explicit UI choice.
        self.preview = tk.BooleanVar(value=True)
        self.background = tk.BooleanVar(value=settings.background_mode)
        self.detect_voice = tk.BooleanVar(value=settings.detect_voice)
        self.ai_enabled = tk.BooleanVar(value=settings.ai_enabled)
        self.ai_base_url = tk.StringVar(value=settings.ai_base_url)
        self.ai_model = tk.StringVar(value=settings.ai_model)
        self.ai_api_key = tk.StringVar(value=settings.ai_api_key)
        self.ai_max_chars = tk.StringVar(value=str(settings.ai_max_chars))
        self.ai_use_style = tk.BooleanVar(value=settings.ai_use_style)
        self.ai_style_dir = tk.StringVar(value=settings.ai_style_dir)
        self.scope = tk.StringVar()
        self.account_directory = tk.StringVar(value=settings.account_directory)
        self.status = tk.StringVar(value="尚未啟動")
        self._build(settings)
        self.protocol("WM_DELETE_WINDOW", self.close_app)
        self.after(150, self.drain_events)
        if process_priority.warning:
            self.append_log("提示：" + process_priority.warning)
        if self.settings_error:
            self.after(200, lambda: messagebox.showwarning("設定檔讀取失敗", self.settings_error))

    def _build(self, settings):
        frame = ttk.Frame(self, padding=18)
        frame.pack(fill="both", expand=True)
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(15, weight=1)
        ttk.Label(frame, text="微信所有好友自動回覆", font=("Microsoft JhengHei UI", 19, "bold")).grid(row=0, sticky="w")
        info = ttk.Frame(frame)
        info.grid(row=1, sticky="ew", pady=(4, 14))
        ttk.Label(info, text="自動偵測所有好友的新私訊，使用下方規則回覆。", foreground="#525b66").pack(anchor="w")
        ttk.Label(info, textvariable=self.access_status, wraplength=690, justify="left", foreground="#525b66").pack(anchor="w", pady=(4, 0))
        ttk.Label(frame, textvariable=self.scope, font=("Microsoft JhengHei UI", 11, "bold")).grid(row=2, sticky="w")
        ttk.Label(frame, text="每位好友獨立計算回覆間隔；略過群聊、官方帳號和客服會話。", foreground="#525b66").grid(row=3, sticky="w", pady=(4, 12))
        ttk.Label(frame, text="文字關鍵字規則：每行一條，依順序比對；多個關鍵字用 | 分隔").grid(row=4, sticky="w")
        self.rules_box = scrolledtext.ScrolledText(frame, height=5, wrap="word", undo=True)
        self.rules_box.grid(row=5, sticky="ew", pady=(4, 12))
        self.rules_box.insert("1.0", "\n".join("|".join(rule.keywords) + " => " + rule.reply for rule in settings.rules))
        ttk.Label(frame, text="預設回覆（文字無匹配規則、或收到語音時使用；留白則略過）").grid(row=6, sticky="w")
        self.default_box = scrolledtext.ScrolledText(frame, height=3, wrap="word", undo=True)
        self.default_box.grid(row=7, sticky="ew", pady=(4, 12))
        self.default_box.insert("1.0", settings.default_reply)
        options = ttk.Frame(frame)
        options.grid(row=8, sticky="ew")
        ttk.Label(options, text="同一好友回覆間隔（秒）").pack(side="left")
        self.cooldown_entry = ttk.Spinbox(options, from_=1, to=86400, width=8, textvariable=self.cooldown)
        self.cooldown_entry.pack(side="left", padx=(8, 20))
        self.preview_box = ttk.Checkbutton(options, text="只預覽，不發送", variable=self.preview)
        self.preview_box.pack(side="left")
        self.voice_box = ttk.Checkbutton(options, text="檢測語音", variable=self.detect_voice, command=self.refresh_voice_option)
        self.voice_box.pack(side="left", padx=(16, 0))
        background = ttk.Frame(frame)
        background.grid(row=9, sticky="ew", pady=(8, 0))
        background.columnconfigure(1, weight=1)
        self.background_box = ttk.Checkbutton(background, text="最小化背景監聽，只有需要實際回覆才彈出微信", variable=self.background, command=self.refresh_voice_option)
        self.background_box.grid(row=0, column=0, columnspan=3, sticky="w")
        ttk.Label(background, text="微信帳號資料夾").grid(row=1, column=0, sticky="w", pady=(6, 0))
        self.directory_entry = ttk.Entry(background, textvariable=self.account_directory)
        self.directory_entry.grid(row=1, column=1, sticky="ew", padx=8, pady=(6, 0))
        self.browse_button = ttk.Button(background, text="選擇…", command=self.choose_directory)
        self.browse_button.grid(row=1, column=2, pady=(6, 0))
        ttk.Label(background, text="留白時自動偵測；多帳號時選擇內含 db_storage 的帳號資料夾。", foreground="#525b66").grid(row=2, column=0, columnspan=3, sticky="w", pady=(4, 0))

        ai = ttk.LabelFrame(frame, text="AI 回覆（選用）", padding=(10, 8))
        ai.grid(row=10, sticky="ew", pady=(10, 0))
        ai.columnconfigure(1, weight=1)
        self.ai_box = ttk.Checkbutton(ai, text="啟用 AI 生成回覆（規則未命中時使用）", variable=self.ai_enabled, command=self.refresh_ai_option)
        self.ai_box.grid(row=0, column=0, columnspan=4, sticky="w")
        ttk.Label(ai, text="啟用後，好友的訊息會傳送到下方指定的第三方 AI 服務，不再只留在本機。",
                  foreground="#b45309", wraplength=720, justify="left").grid(row=1, column=0, columnspan=4, sticky="w", pady=(2, 8))
        ttk.Label(ai, text="服務位址").grid(row=2, column=0, sticky="w")
        self.ai_url_entry = ttk.Entry(ai, textvariable=self.ai_base_url)
        self.ai_url_entry.grid(row=2, column=1, columnspan=3, sticky="ew", padx=8, pady=2)
        ttk.Label(ai, text="模型").grid(row=3, column=0, sticky="w")
        self.ai_model_entry = ttk.Entry(ai, textvariable=self.ai_model)
        self.ai_model_entry.grid(row=3, column=1, sticky="ew", padx=8, pady=2)
        ttk.Label(ai, text="回覆上限").grid(row=3, column=2, sticky="w", padx=(10, 0))
        self.ai_chars_entry = ttk.Spinbox(ai, from_=5, to=200, width=6, textvariable=self.ai_max_chars)
        self.ai_chars_entry.grid(row=3, column=3, sticky="w", pady=2)
        ttk.Label(ai, text="API Key").grid(row=4, column=0, sticky="w")
        self.ai_key_entry = ttk.Entry(ai, textvariable=self.ai_api_key, show="•")
        self.ai_key_entry.grid(row=4, column=1, columnspan=3, sticky="ew", padx=8, pady=2)
        ttk.Label(ai, text="人設（可留白）").grid(row=5, column=0, sticky="nw")
        self.ai_persona_box = scrolledtext.ScrolledText(ai, height=3, wrap="word", undo=True)
        self.ai_persona_box.grid(row=5, column=1, columnspan=3, sticky="ew", padx=8, pady=(2, 0))
        self.ai_persona_box.insert("1.0", settings.ai_persona)
        ttk.Label(ai, text="用一句話描述你們的關係與說話風格，AI 會照此模仿。留白則使用預設的輕鬆口語風格。",
                  foreground="#525b66", wraplength=720, justify="left").grid(row=6, column=0, columnspan=4, sticky="w", pady=(4, 0))

        style = ttk.Frame(ai)
        style.grid(row=7, column=0, columnspan=4, sticky="ew", pady=(10, 0))
        style.columnconfigure(1, weight=1)
        self.ai_style_box = ttk.Checkbutton(
            style, text="模仿我的說話語氣（讀取聊天記錄）", variable=self.ai_use_style,
            command=self.refresh_ai_option)
        self.ai_style_box.grid(row=0, column=0, columnspan=3, sticky="w")
        ttk.Label(style, text="聊天記錄資料夾").grid(row=1, column=0, sticky="w", pady=(6, 0))
        self.ai_style_entry = ttk.Entry(style, textvariable=self.ai_style_dir)
        self.ai_style_entry.grid(row=1, column=1, sticky="ew", padx=8, pady=(6, 0))
        self.ai_style_button = ttk.Button(style, text="選擇…", command=self.choose_style_directory)
        self.ai_style_button.grid(row=1, column=2, pady=(6, 0))
        self.ai_style_hint = ttk.Label(
            style, text="", foreground="#525b66", wraplength=720, justify="left")
        self.ai_style_hint.grid(row=2, column=0, columnspan=3, sticky="w", pady=(4, 0))

        actions = ttk.Frame(frame)
        actions.grid(row=11, sticky="ew", pady=(14, 10))
        self.save_button = ttk.Button(actions, text="儲存設定", command=self.save_settings)
        self.save_button.pack(side="left")
        self.start_button = ttk.Button(actions, text="開始", command=self.start)
        self.start_button.pack(side="left", padx=10)
        self.stop_button = ttk.Button(actions, text="停止", command=self.stop, state="disabled")
        self.stop_button.pack(side="left")
        ttk.Button(actions, text="最小化程式", command=self.iconify).pack(side="right")
        ttk.Label(frame, textvariable=self.status, foreground="#166534", wraplength=740, justify="left").grid(row=12, sticky="w")
        ttk.Label(frame, text="背景模式初始化後兩窗最小化；回覆時彈出微信，完成後再最小化。\n從工作列開啟本程式可查看紀錄或停止；錯誤時會顯示程式並保留微信草稿。", foreground="#525b66").grid(row=13, sticky="w", pady=(6, 8))
        ttk.Label(frame, text="執行紀錄（僅顯示在此視窗）").grid(row=14, sticky="w")
        self.logs = scrolledtext.ScrolledText(frame, height=6, wrap="word", state="disabled")
        self.logs.grid(row=15, sticky="nsew", pady=(4, 0))
        self.refresh_voice_option()
        self.refresh_ai_option()

    def refresh_voice_option(self):
        voice = self.detect_voice.get()
        self.scope.set("回覆範圍：所有好友的文字與語音私訊" if voice else "回覆範圍：所有好友的文字私訊")
        self.voice_box.configure(state="normal" if not self.running else "disabled")

    def refresh_ai_option(self):
        state = "normal" if (self.ai_enabled.get() and not self.running) else "disabled"
        self.ai_box.configure(state="normal" if not self.running else "disabled")
        for widget in (self.ai_url_entry, self.ai_model_entry, self.ai_key_entry,
                       self.ai_chars_entry, self.ai_persona_box, self.ai_style_box):
            widget.configure(state=state)
        style_state = ("normal" if (self.ai_enabled.get() and self.ai_use_style.get()
                                    and not self.running) else "disabled")
        for widget in (self.ai_style_entry, self.ai_style_button):
            widget.configure(state=style_state)
        if not self.ai_enabled.get() or not self.ai_use_style.get():
            self.ai_style_hint.configure(
                text="啟用後，會從匯出的聊天記錄學習你的語氣。（不勾選則只用人設描述）",
                foreground="#525b66")
        elif not self.ai_style_hint.cget("text"):
            self.ai_style_hint.configure(
                text="尚未學習；按「開始」後會讀取聊天記錄並在紀錄中回報結果。",
                foreground="#525b66")

    def refresh_style_hint(self):
        """Show how many of the user's own lines were usable, before starting."""
        try:
            import style_profile
            style = style_profile.load_or_mine(self.ai_style_dir.get().strip() or None)
        except Exception as exc:  # a bad folder must not break the window
            self.ai_style_hint.configure(text=f"無法讀取聊天記錄：{exc}", foreground="#b45309")
            return
        if style:
            text = (f"已從 {style.count} 則本人訊息學到語氣"
                    f"（另有 {style.media_count} 則圖片／貼圖未計入）。")
            self.ai_style_hint.configure(text=text, foreground="#525b66")
        else:
            self.ai_style_hint.configure(
                text="找不到可用的聊天記錄；此功能會略過，改用人設描述。",
                foreground="#b45309")

    def choose_style_directory(self):
        directory = filedialog.askdirectory(title="選擇聊天記錄資料夾（內含匯出的 .txt）", parent=self)
        if directory:
            self.ai_style_dir.set(directory)
            self.refresh_style_hint()

    def choose_directory(self):
        directory = filedialog.askdirectory(title="選擇微信帳號資料夾（內含 db_storage）", parent=self)
        if directory:
            self.account_directory.set(directory)

    def get_settings(self, require_contact=False):
        settings = Settings(
            default_reply=self.default_box.get("1.0", "end-1c").strip(),
            cooldown_seconds=float(self.cooldown.get()),
            preview_only=self.preview.get(),
            background_mode=self.background.get(),
            account_directory=self.account_directory.get().strip(),
            detect_voice=self.detect_voice.get(),
            ai_enabled=self.ai_enabled.get(),
            ai_base_url=self.ai_base_url.get().strip(),
            ai_model=self.ai_model.get().strip(),
            ai_api_key=self.ai_api_key.get().strip(),
            ai_persona=self.ai_persona_box.get("1.0", "end-1c").strip(),
            ai_max_chars=int(self.ai_max_chars.get() or 40),
            ai_use_style=self.ai_use_style.get(),
            ai_style_dir=self.ai_style_dir.get().strip(),
            rules=parse_rule_lines(self.rules_box.get("1.0", "end-1c")),
        )
        settings.validate(require_contact=require_contact)
        return settings

    def access_summary(self):
        return (f"啟動權限：{self.admin_label} ｜ 程序優先級：{priority_name(self.process_priority.value)}"
                f" ｜ 自動化工作：{self.worker_priority_label}")

    def save_settings(self):
        try:
            self.get_settings(require_contact=False).save(CONFIG)
            self.append_log("設定已儲存。")
        except (ValueError, OSError) as exc:
            messagebox.showerror("無法儲存", str(exc))

    def set_running(self, running):
        for widget in (self.cooldown_entry, self.preview_box,
                       self.background_box, self.directory_entry, self.browse_button,
                       self.save_button, self.start_button, self.rules_box, self.default_box):
            widget.configure(state="disabled" if running else "normal")
        self.stop_button.configure(state="normal" if running else "disabled")
        self.voice_box.configure(state="normal" if not running else "disabled")
        self.refresh_ai_option()

    def start(self):
        if self.running:
            return
        try:
            settings = self.get_settings()
            settings.save(CONFIG)
        except (ValueError, OSError) as exc:
            messagebox.showerror("請檢查設定", str(exc))
            return
        self.stop_event = threading.Event()
        self.running = True
        self.set_running(True)
        mode = "預覽模式" if settings.preview_only else "實際傳送模式"
        self.status.set(f"{mode}，正在初始化背景讀取…" if settings.background_mode else f"{mode}，正在掃描微信會話列表…")
        self.append_log(f"{mode}；對象：所有好友私訊")
        self.append_log("檢測範圍：文字與語音；語音使用預設回覆。" if settings.detect_voice else "檢測範圍：文字。")
        if settings.ai_enabled:
            self.append_log(f"AI 回覆已啟用：規則未命中時由 {settings.ai_model} 生成（{settings.ai_base_url}）。")
            if settings.ai_use_style:
                threading.Thread(target=self.report_style, args=(settings,),
                                 daemon=True, name="StyleLearn").start()
        # Use the explicit Start click while this app is the foreground
        # process. A denied request is handled later as a resumable wait.
        if not settings.background_mode:
            try:
                activate_wechat_on_start()
            except Exception:
                pass
        if self.worker is None or not self.worker.is_alive():
            self.worker = threading.Thread(target=self.run_worker, daemon=True, name="WeChat-MTA")
            self.worker.start()
        self.jobs.put((settings, self.stop_event))

    def report_style(self, settings):
        """Learn the voice off the UI thread, then say what was learned."""
        try:
            from reply_core import load_style
            style = load_style(settings, refresh=True)
        except Exception as exc:
            self.events.put(("log", f"無法學習說話語氣，改用人設描述：{exc}"))
            return
        if style:
            self.events.put(("log", f"已從 {style.count} 則本人訊息學習說話語氣。"))
        else:
            self.events.put(("log", "聊天記錄不足，改用人設描述回覆。"))

    def report_failure(self, phase, exc):
        self.events.put(("error", describe_error(exc, phase)))
        try:
            save_diagnostic(DIAGNOSTIC, phase, exc)
            self.events.put(("log", "詳細錯誤已儲存至程式資料夾的 diagnostics.log。"))
        except OSError as log_error:
            self.events.put(("log", f"無法寫入診斷紀錄：{log_error}"))

    def run_worker(self):
        com_initialized = False
        try:
            import pythoncom
            pythoncom.CoInitializeEx(pythoncom.COINIT_MULTITHREADED)
            com_initialized = True
            priority = configure_priority(self.runtime, worker=True)
            self.events.put(("worker_priority", priority_name(priority.value, worker=True)))
            if priority.warning:
                self.events.put(("log", "提示：自動化工作執行緒：" + priority.warning))
            # Keep pywinauto's global UIA objects in this same live apartment
            # across Stop -> Start; imports cache those COM objects.
            while True:
                job = self.jobs.get()
                if job is None:
                    break
                settings, stop = job
                phase = ["載入自動化程式"]
                initialising = [True]
                backend = None
                def report(text):
                    if text.startswith("提示："):
                        self.events.put(("log", text))
                        return
                    phase[0] = text
                    if initialising[0] and not waiting:
                        self.events.put(("log", text))
                try:
                    from wechat_backend import AllFriendsBackend
                    backend, waiting = None, ""
                    session = AllFriendsSession(settings, lambda msg: self.events.put(("log", msg)))
                    mode = "所有好友：預覽中（不發送）" if settings.preview_only else "所有好友：自動回覆執行中"
                    if settings.background_mode:
                        mode += "；最小化背景監聽"
                    while not stop.is_set():
                        try:
                            if backend is None:
                                if settings.background_mode:
                                    from background_backend import BackgroundBackend
                                    backend = BackgroundBackend(stop, report=report, account_directory=settings.account_directory)
                                else:
                                    backend = AllFriendsBackend(stop, report=report)
                                initialising[0] = False
                                self.events.put(("log", "已略過現有會話訊息，開始等待所有好友的新私訊。"))
                                self.events.put(("status", mode))
                                if settings.background_mode:
                                    self.events.put(("background_ready", ""))
                            session.step(backend, stop)
                            if waiting:
                                self.events.put(("log", "微信已恢復可操作狀態，繼續監聽。"))
                                self.events.put(("status", mode))
                                waiting = ""
                        except WindowRecreated as exc:
                            # A different native window can represent a fresh
                            # login. Drop old events and establish a baseline,
                            # while retaining per-friend cooldown clocks.
                            if settings.background_mode and backend is not None:
                                backend.close()
                            backend = None
                            session.pending = None
                            session.event_stream = None
                            initialising[0] = True
                            self.events.put(("log", str(exc)))
                            self.events.put(("status", "微信視窗已重開，正在重新建立監聽起點…"))
                            waiting = str(exc)
                        except AutomationPaused as exc:
                            self.events.put(("status", str(exc)))
                            if waiting != str(exc):
                                self.events.put(("log", str(exc)))
                            waiting = str(exc)
                        stop.wait(0.5 if backend is None else settings.poll_seconds)
                except ReadCancelled:
                    pass
                except ImportError as exc:
                    self.events.put(("error", f"缺少程式依賴：{exc}。請先執行 setup.bat。"))
                    self.report_failure(phase[0], exc)
                except Exception as exc:
                    self.report_failure(phase[0], exc)
                finally:
                    if settings.background_mode and backend is not None:
                        try:
                            backend.close()
                        except Exception as exc:
                            self.report_failure("清理背景讀取快取", exc)
                    self.events.put(("done", "已停止"))
        except Exception as exc:
            self.report_failure("初始化 Windows 自動化執行緒", exc)
            self.events.put(("done", "已停止"))
        finally:
            if com_initialized:
                pythoncom.CoUninitialize()

    def stop(self):
        self.stop_event.set()
        self.status.set("正在停止，等待目前操作結束…")
        self.stop_button.configure(state="disabled")

    def append_log(self, text):
        self.logs.configure(state="normal")
        self.logs.insert("end", f"{time.strftime('%H:%M:%S')}  {text}\n")
        if int(self.logs.index("end-1c").split(".")[0]) > 250:
            self.logs.delete("1.0", "50.0")
        self.logs.see("end")
        self.logs.configure(state="disabled")

    def drain_events(self):
        try:
            while True:
                kind, text = self.events.get_nowait()
                if kind in ("log", "error"):
                    self.append_log(("錯誤：" if kind == "error" else "") + text)
                    if kind == "error" and not self.closing:
                        self.deiconify()
                        self.lift()
                elif kind == "status":
                    self.status.set(text)
                elif kind == "worker_priority":
                    self.worker_priority_label = text
                    self.access_status.set(self.access_summary())
                elif kind == "background_ready":
                    if self.running and not self.closing and not self.stop_event.is_set():
                        self.append_log("已進入最小化背景監聽；只有需要實際回覆時才彈出微信。")
                        self.iconify()
                elif kind == "done":
                    self.status.set(text)
                    self.running = False
                    if not self.closing:
                        self.deiconify()
                        self.set_running(False)
        except queue.Empty:
            pass
        if self.closing and (self.worker is None or not self.worker.is_alive()):
            self.destroy()
            return
        self.after(150, self.drain_events)

    def close_app(self):
        self.closing = True
        self.stop_event.set()
        self.jobs.put(None)
        self.status.set("正在停止並關閉…")
        self.set_running(True)
        self.stop_button.configure(state="disabled")

    def destroy(self):
        # Tk callbacks must be cancelled before their Tcl commands disappear.
        for callback_id in self.tk.call("after", "info"):
            self.after_cancel(callback_id)
        super().destroy()


def main(argv=None, runtime=None):
    parser = argparse.ArgumentParser(description="微信所有好友自動回覆")
    parser.add_argument("--elevated-child", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    try:
        runtime = runtime if runtime is not None else WindowsRuntime()
        if not ensure_administrator(runtime, Path(__file__), args.elevated_child):
            return 0  # The elevated process creates the mutex and GUI.
    except (ElevationError, OSError) as exc:
        if sys.stderr is not None:
            print(str(exc), file=sys.stderr)
        else:
            root = tk.Tk()
            root.withdraw()
            messagebox.showerror("無法啟動微信自動回覆", str(exc), parent=root)
            root.destroy()
        return 1
    mutex = None
    if os.name == "nt":
        # One instance per desktop session prevents duplicate auto-replies.
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
        kernel.CreateMutexW.restype = ctypes.c_void_p
        kernel.CloseHandle.argtypes = [ctypes.c_void_p]
        mutex = kernel.CreateMutexW(None, False, r"Local\CodexWeChatAutoReplyV1")
        if not mutex:
            raise ctypes.WinError(ctypes.get_last_error())
        if ctypes.get_last_error() == 183:
            kernel.CloseHandle(mutex)
            root = tk.Tk()
            root.withdraw()
            messagebox.showinfo("程式已開啟", "微信自動回覆程式已在執行，請使用現有視窗。")
            root.destroy()
            return
    try:
        priority = configure_priority(runtime)
        App(runtime=runtime, process_priority=priority).mainloop()
    finally:
        if mutex:
            kernel.CloseHandle(mutex)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
