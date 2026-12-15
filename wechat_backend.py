"""Adapter for pyweixin in the pywechat127 distribution, WeChat 4.1 UI.

No network protocol, DLL injection, or account credentials are used.
Import the automation library only after the user starts the program.
"""
from __future__ import annotations

from dataclasses import replace
from threading import Event

from reply_core import Message, TailTracker
from send_confirmation import confirm_sent
from session_scan import SessionChanges, parse_session, scan_pages
from ui_recovery import AutomationPaused, ReadCancelled, WindowRecreated, WindowUnavailable, find_wechat_window, is_stale_element, read_with_retry
from wechat_ui import NOT_CARE, SESSION_LIST, SessionRowUnavailable, SessionSelectionFailed, UiTools, ensure_session_list, has_private_call_controls, message_kind, selectors, session_click_point, unique_session_row, visible_session_rows, wait_for_chat_name
from window_focus import has_foreground, require_foreground
from window_state import require_window_ready


class WeChatBackend:
    def __init__(self, contact: str):
        from pyweixin import Navigator, Tools
        from pyweixin.Uielements import Buttons, Edits, Lists, Texts
        import win32gui

        self.Tools, self.win32gui = Tools, win32gui
        self.contact = contact
        self.dialog = None
        self.Edits, self.Lists, self.Texts = Edits, Lists, Texts
        try:
            main = Navigator.open_dialog_window(friend=contact, select=False, is_maximize=False, search_pages=0)
            title = main.child_window(**Texts.CurrentChatNameText)
            if title.window_text() != contact:
                raise RuntimeError("找到的聊天對象與備註名不一致。請使用唯一且完整的好友備註。")
            if Tools.is_group_chat(main) or not has_private_call_controls(main):
                raise RuntimeError("此版本僅處理好友私訊，請選擇一般好友。")
            self.dialog = Navigator.open_seperate_dialog_window(
                friend=contact, select=False, window_minimize=False, close_weixin=False, is_maximize=False
            )
            self.check_identity()
            self.chat_list = self.dialog.child_window(**Lists.FriendChatList)
            self.editor = self.dialog.child_window(**Edits.InputEdit)
            if not self.chat_list.exists(timeout=2) or not self.editor.exists(timeout=2):
                raise RuntimeError("無法讀取聊天訊息或輸入框。")
            self.dialog.set_focus()
            Tools.activate_chatList(self.chat_list)
        except Exception as exc:
            raise RuntimeError(
                "無法連接指定好友。請確認微信已登入、備註名稱正確，且帳號的聊天介面可透過無障礙介面讀取。"
                f"\n詳細原因：{type(exc).__name__}: {exc}"
            ) from exc

    def check_identity(self) -> None:
        self._ensure_window()
        if self.dialog is None or not self.dialog.exists(timeout=0.3):
            raise RuntimeError("好友的獨立聊天視窗已關閉，已停止。")
        if self.dialog.window_text() != self.contact:
            raise RuntimeError("聊天視窗名稱已改變，已停止。")
        if self.dialog.child_window(**self.Texts.GroupLabelText).exists(timeout=0.1):
            raise RuntimeError("偵測到群聊，已停止。")

    def snapshot(self) -> list[Message]:
        self.check_identity()
        messages = []
        for item in self.chat_list.children(control_type="ListItem"):
            runtime_id = item.element_info.runtime_id
            text = item.window_text()
            kind = message_kind(item.class_name(), text)
            messages.append(Message(tuple(runtime_id or []), kind, text, item))
        return messages

    def is_incoming(self, message: Message) -> bool:
        if getattr(self, "phase_callback", None):
            self.phase_callback("確認訊息來源")
        self.check_identity()
        # Version 1.9.8 checks the avatar's context menu to distinguish sender
        # direction. Its signature differs from the current GitHub source.
        self._require_focus()
        refresh = getattr(self, "refresh_pending_message", None)
        if refresh and not refresh(message):
            return False
        rectangle = message.native.rectangle()
        chat_rectangle = self.chat_list.rectangle()
        if rectangle.top < chat_rectangle.top or rectangle.bottom > chat_rectangle.bottom:
            raise RuntimeError("最新訊息未完整顯示，請捲動到聊天最底部後重新開始。")
        return not self.Tools.is_my_bubble(self.dialog, message.native, self.editor)

    def send(self, text: str, stop: Event) -> bool:
        if getattr(self, "phase_callback", None):
            self.phase_callback("傳送回覆")
        if stop.is_set():
            return False
        self.check_identity()
        self._require_focus(stop)
        if self.editor.window_text().strip():
            raise RuntimeError("好友輸入框已有草稿，已停止以保留草稿。")
        self._send_button()  # Confirm a unique target before changing the draft.
        tracker = TailTracker()
        tracker.update(self.snapshot())
        if stop.is_set():
            return False
        try:
            self.editor.set_text(text)
            # If Stop was clicked during input, leave a draft rather than send.
            if stop.is_set():
                return False
            handle = self.dialog.handle
            if (not self.win32gui.IsWindow(handle)
                    or not self.win32gui.IsWindowVisible(handle)
                    or self.win32gui.IsIconic(handle)):
                raise RuntimeError("輸入回覆後微信視窗已隱藏、最小化或關閉，已停止；請檢查草稿。")
            self.check_identity()
            if not has_foreground(self.win32gui, handle):
                raise RuntimeError("輸入時前景視窗已改變，已停止；回覆可能留在草稿中。")
            if self.editor.window_text().strip() != text.strip():
                raise RuntimeError("輸入框內容與預期回覆不同，已停止。")
            # Qt's Invoke pattern can return successfully without submitting.
            # Select ONE physical click in advance; never invoke then retry.
            button = self._send_button()
            if not button.is_enabled():
                raise RuntimeError("微信傳送按鈕目前不可用，已停止並保留草稿。")
            point = self._send_point(button)
            hit = self.win32gui.WindowFromPoint(point)
            if hit != handle and self.win32gui.GetAncestor(hit, 2) != handle:
                raise RuntimeError("微信傳送按鈕被其他視窗遮擋，已停止並保留草稿。")
            if stop.is_set():
                return False
            if getattr(self, "phase_callback", None):
                self.phase_callback("點擊微信傳送按鈕")
            self.check_identity()
            if not has_foreground(self.win32gui, handle) or self.editor.window_text().strip() != text.strip():
                raise RuntimeError("點擊前微信前景或草稿內容已改變，已停止；請檢查草稿。")
            if stop.is_set():
                return False
            button.click_input(coords=point, absolute=True)
            if getattr(self, "phase_callback", None):
                self.phase_callback("確認微信傳送結果")
            return confirm_sent(self.snapshot, lambda: self.editor.window_text(), tracker, text, stop)
        except AutomationPaused as exc:
            # A wait is resumable only BEFORE text entry. Never replay a send
            # when text may already be a draft or submission may have begun.
            raise RuntimeError("輸入回覆後微信視窗狀態改變，已停止；請檢查草稿與傳送記錄。") from exc

    def _send_button(self):
        names = {"发送", "发送(S)", "傳送", "傳送(S)", "Send", "Send(S)", "send"}
        editor_rect = self.editor.rectangle()
        buttons = [button for button in self.dialog.descendants(control_type="Button")
                   if button.window_text() in names and button.is_visible()
                   and button.rectangle().top >= editor_rect.top]
        if len(buttons) != 1:
            raise RuntimeError("無法唯一辨識這個聊天視窗的傳送按鈕，已停止。")
        return buttons[0]

    def _send_point(self, button):
        target, window = button.rectangle(), self.dialog.rectangle()
        left, right = max(target.left, window.left), min(target.right, window.right)
        top, bottom = max(target.top, window.top), min(target.bottom, window.bottom)
        if right - left < 8 or bottom - top < 8:
            raise RuntimeError("微信傳送按鈕沒有足夠可見範圍，已停止並保留草稿。")
        return (left + right) // 2, (top + bottom) // 2

    def _require_focus(self, stop=None):
        self._ensure_window()
        require_foreground(self.dialog, self.win32gui, stop or getattr(self, "stop", Event()))

    def _ensure_window(self):
        if getattr(self, "ensure_main", None):
            self.dialog = self.ensure_main()
            self.chat_list = self.dialog.child_window(**self.Lists.FriendChatList)
            self.editor = self.dialog.child_window(**self.Edits.InputEdit)
        else:
            require_window_ready(self.dialog.handle, self.win32gui, getattr(self, "stop", Event()))


class MainChatBackend(WeChatBackend):
    """Use the same guarded sender for the current main-window conversation."""
    def __init__(self, main, name, Tools, win32gui, Buttons, Edits, Lists, Texts):
        self.dialog, self.contact = main, name
        self.Tools, self.win32gui = Tools, win32gui
        self.Buttons, self.Edits, self.Lists, self.Texts = Buttons, Edits, Lists, Texts
        self.chat_list = main.child_window(**Lists.FriendChatList)
        self.editor = main.child_window(**Edits.InputEdit)
        self.check_identity()

    def refresh_pending_message(self, message):
        # Focus may have been unavailable for a while. Reacquire the latest
        # control before clicking; skip an older message if the chat moved on.
        latest = self.snapshot()
        if not latest or latest[-1].kind != message.kind or latest[-1].text != message.text:
            return False
        message.native = latest[-1].native
        return True

    def check_identity(self):
        self._ensure_window()
        if not self.dialog.exists(timeout=0.3):
            raise WindowUnavailable("等待微信主介面載入，介面恢復後會自動繼續。")
        title = self.dialog.child_window(**self.Texts.CurrentChatNameText)
        if not title.exists(timeout=0.2) or title.window_text() != self.contact:
            raise RuntimeError("目前聊天對象已改變，已停止以避免回覆到其他會話。")
        if self.Tools.is_group_chat(self.dialog):
            raise RuntimeError("目前是群聊，已停止處理此會話。")
        if not has_private_call_controls(self.dialog):
            raise RuntimeError("無法確認目前會話為好友私訊。")


class AllFriendsBackend:
    def __init__(self, stop: Event, report=None):
        import importlib
        self.stop, self.report = stop, report
        self._read("載入微信自動化套件", lambda: importlib.import_module("pyweixin"))
        from pyweixin import Tools
        from pywinauto import Desktop
        import psutil
        import win32gui
        import win32process

        self.Tools, self.win32gui = UiTools(Tools, before_input=self._require_focus), win32gui
        self.Desktop, self.psutil, self.win32process = Desktop, psutil, win32process
        self.Buttons, self.Edits, self.Lists, self.Texts = selectors()
        self.session_selector = dict(SESSION_LIST)
        self.current = None
        self.tracker = None
        self.pending_marks = {}
        # pywechat127 1.9.8's opener only looks for 微信 / Weixin, and passes
        # handle=0 to UIA when the international client's title is WeChat.
        self._read("尋找微信主視窗（微信／Weixin／WeChat）", self._open_main)
        self.sessions = self._read("開啟微信會話列表", lambda: ensure_session_list(self.main, before_click=self._require_focus), self._refresh)
        self.not_care = set(NOT_CARE)
        # Scan all pages once. Existing unread messages are the baseline.
        self.changes = SessionChanges(self._scan(stop))
        name = self._current_name()
        self.current = self._attach(name) if name else None
        if self.current:
            self.tracker = TailTracker()
            self.tracker.update(self._read("讀取目前聊天訊息", self.current.snapshot, self._refresh))

    def _set_phase(self, text):
        if getattr(self, "report", None):
            self.report(text)

    def _read(self, phase, operation, refresh=None):
        self._set_phase(phase)
        def checked_read():
            if getattr(self, "main_handle", None):
                self._ensure_main()
            return operation()
        return read_with_retry(checked_read, getattr(self, "stop", Event()), refresh=refresh,
                               report=lambda text: self._set_phase(f"{phase}：{text}"))

    def _resolve_handle(self):
        return find_wechat_window(
            self.win32gui,
            lambda handle: self.win32process.GetWindowThreadProcessId(handle)[1],
            lambda pid: self.psutil.Process(pid).name(),
        )

    def _refresh(self):
        handle = self._resolve_handle()
        previous = getattr(self, "main_handle", None)
        if previous is not None and previous != handle:
            raise WindowRecreated("微信主視窗已重新建立，正在重新建立監聽起點；舊視窗的待處理訊息會略過。")
        self.main_handle = handle
        self.main = self.Desktop(backend="uia").window(handle=handle)
        self.sessions = self.main.child_window(**self.session_selector)

    def _ensure_main(self):
        stop = getattr(self, "stop", Event())
        handle = self.main_handle
        if not self.win32gui.IsWindow(handle) or not self.win32gui.IsWindowVisible(handle):
            self._refresh()
            handle = self.main_handle
        require_window_ready(handle, self.win32gui, stop)
        if not self.main.exists(timeout=0.2):
            # Same native window, new UIA tree: replace cached root locators.
            self._refresh()
            if not self.main.exists(timeout=0.3):
                raise WindowUnavailable("等待微信主介面載入，介面恢復後會自動繼續。")
        return self.main

    def _open_main(self):
        self._refresh()
        handle = self.main.handle
        # Native operations work with the international title as well.
        self.win32gui.ShowWindow(handle, 9)  # SW_RESTORE
        self.win32gui.ShowWindow(handle, 3)  # SW_MAXIMIZE
        require_window_ready(handle, self.win32gui, self.stop)
        kind = self.main.class_name()
        if kind == "mmui::LoginWindow":
            raise WindowUnavailable("等待微信登入；請先在電腦版完成登入，程式會自動繼續。")
        if kind != "mmui::MainWindow":
            raise RuntimeError(f"已找到微信視窗，但無法讀取主介面（UI 類別：{kind!r}）。")

    def _current_name(self):
        return self._read("讀取目前會話名稱", self._current_name_once, self._refresh)

    def _current_name_once(self):
        title = self.main.child_window(**self.Texts.CurrentChatNameText)
        return title.window_text() if title.exists(timeout=0.1) else ""

    def _attach(self, name):
        if "session_item_" + name in getattr(self, "blocked_keys", set()):
            return None
        if not name or self.Tools.is_group_chat(self.main):
            return None
        if not has_private_call_controls(self.main):
            return None
        chat = MainChatBackend(self.main, name, self.Tools, self.win32gui,
                               self.Buttons, self.Edits, self.Lists, self.Texts)
        chat.phase_callback = self._set_phase
        chat.stop = getattr(self, "stop", Event())
        chat.ensure_main = self._ensure_main
        return chat

    def _page(self):
        return self._read("讀取會話列表", self._page_once, self._refresh)

    def _page_once(self):
        # Create fresh locators after every scroll; virtualized row wrappers
        # must not be kept between pages.
        self.sessions = self.main.child_window(**self.session_selector)
        visible = []
        for key, rows in visible_session_rows(self.sessions).items():
            if key in self.not_care:
                continue
            row = rows[-1]
            mark = parse_session(key, row.window_text())
            if mark:
                runtime_id = tuple(row.element_info.runtime_id or [])
                visible.append(replace(mark, identity=runtime_id, ambiguous=len(rows) > 1))
        return visible

    def _top(self):
        try:
            scroll = self.sessions.wrapper_object().iface_scroll
            if scroll.CurrentVerticallyScrollable:
                scroll.SetScrollPercent(-1, 0)
                self.scan_stop.wait(0.2)
            return
        except Exception:
            # The wheel scrolls the list without selecting a different chat.
            previous = None
            for _ in range(1000):
                signature = tuple(mark.key for mark in self._page())
                if signature == previous:
                    return
                previous = signature
                self._require_focus()
                self.sessions.wheel_mouse_input(wheel_dist=30)
                if self.scan_stop.wait(0.08):
                    return
            raise RuntimeError("無法將會話列表捲動到頂部。")

    def _down(self):
        if self.scan_stop.is_set():
            return False
        try:
            wrapper = self.sessions.wrapper_object()
            scroll = wrapper.iface_scroll
            if not scroll.CurrentVerticallyScrollable or scroll.CurrentVerticalScrollPercent >= 100:
                return False
            wrapper.scroll("down", "page", retry_interval=0.2)
        except Exception:
            self._require_focus()
            self.sessions.wheel_mouse_input(wheel_dist=-4)
        self.scan_stop.wait(0.08)
        return True

    def _scan(self, stop):
        self._set_phase("掃描微信會話列表")
        self._ensure_main()
        self.scan_stop = stop
        result = scan_pages(self._page, self._top, self._down, stop)
        self.blocked_keys = {key for key, mark in result.items() if mark.ambiguous}
        for key in self.blocked_keys:
            self._warn_ambiguous(key)
        return result

    def _require_focus(self):
        self._ensure_main()
        require_foreground(self.main, self.win32gui, getattr(self, "stop", Event()))

    def _warn_ambiguous(self, key):
        if not hasattr(self, "warned_keys"):
            self.warned_keys = set()
        if key not in self.warned_keys:
            self.warned_keys.add(key)
            self._set_phase(f"提示：會話「{key.removeprefix('session_item_')}」目前無法唯一辨識，本次略過；其他好友繼續監聽。")

    def _select_session(self, mark, stop):
        self._set_phase("切換好友會話")
        # Open the actual list row instead of calling Navigator's title-bound
        # open_dialog_window -> open_weixin chain.
        self.scan_stop = stop
        self._top()
        previous = None
        for _ in range(1000):
            if stop.is_set():
                raise ReadCancelled()
            page = self._page()
            if any(item.key == mark.key for item in page):
                if any(item.key == mark.key and item.ambiguous for item in page):
                    raise SessionRowUnavailable("同一畫面有多個同名會話，本次略過。")
                # Prefer the provider's SelectionItem pattern. If it does not
                # navigate, try a bounded mouse fallback on a newly found row.
                for attempt in range(2):
                    if self._current_name() != mark.name:
                        self._read("開啟好友會話", lambda: self._activate_session_row(mark, attempt == 0), self._refresh)
                    if wait_for_chat_name(self._current_name, mark.name, stop):
                        return
                self._set_phase("確認切換後的聊天對象")
                raise SessionSelectionFailed("會話標題未能完整核對，未輸入或傳送回覆。")
            signature = tuple(item.key for item in page)
            if signature == previous or not self._down():
                break
            previous = signature
        raise SessionSelectionFailed("會話列表已變動，找不到待處理會話，未輸入或傳送回覆。")

    def _activate_session_row(self, mark, prefer_pattern=True):
        self._require_focus()
        self.sessions = self.main.child_window(**self.session_selector)
        row = unique_session_row(self.sessions, mark.key)
        if prefer_pattern:
            try:
                row.iface_selection_item.Select()
                return
            except Exception as exc:
                # A stale row must be reacquired by _read; never click it.
                if isinstance(exc, (AutomationPaused, ReadCancelled)) or is_stale_element(exc):
                    raise
        # Reacquire after a failed pattern; UIA may have rebuilt the row.
        self._require_focus()
        self.sessions = self.main.child_window(**self.session_selector)
        row = unique_session_row(self.sessions, mark.key)
        point = session_click_point(self.sessions, row)
        row.click_input(coords=point, absolute=True)

    def _warn_selection(self, mark, error):
        self._set_phase(f"提示：本次無法確認會話「{mark.name}」，此筆訊息略過，其他好友繼續監聽。原因：{error}")

    def poll(self, stop: Event):
        if stop.is_set():
            return
        name = self._current_name()
        if self.current and name != self.current.contact:
            # A user manually switched chats: establish a fresh baseline there.
            self.current, self.tracker = None, None
        if not self.current:
            self.current = self._attach(name)
            if self.current:
                self.tracker = TailTracker()
                self.tracker.update(self._read("讀取目前聊天訊息", self.current.snapshot, self._refresh))
        yield from self._active_events(stop)

        changed = self.changes.update(self._scan(stop))
        if not hasattr(self, "pending_marks"):
            self.pending_marks = {}
        self.pending_marks.update((mark.key, mark) for mark in changed)
        # A message can arrive while scanning other pages of the list.
        yield from self._active_events(stop)
        while self.pending_marks:
            mark = next(iter(self.pending_marks.values()))
            if stop.is_set():
                return
            if mark.key in getattr(self, "blocked_keys", set()):
                self.pending_marks.pop(mark.key, None)
                continue
            if self.current and self.tracker is not None and mark.name == self.current.contact:
                # The active chat is tracked by runtime IDs, including arrivals
                # during the list scan. Do not process its preview a second time.
                self.pending_marks.pop(mark.key, None)
                continue
            yield from self._active_events(stop)
            if stop.is_set():
                return
            try:
                self._select_session(mark, stop)
                if self._current_name() != mark.name:
                    raise SessionSelectionFailed("切換後聊天對象再次改變，未輸入或傳送回覆。")
            except SessionRowUnavailable:
                self._warn_ambiguous(mark.key)
                self.pending_marks.pop(mark.key, None)
                # A row can disappear after a selection request. Do not keep
                # reading an old chat adapter against a newly opened chat.
                self.current, self.tracker = None, None
                continue
            except SessionSelectionFailed as exc:
                self._warn_selection(mark, exc)
                self.pending_marks.pop(mark.key, None)
                self.current, self.tracker = None, None
                continue
            chat = self._attach(mark.name)
            self.current, self.tracker = None, None
            if not chat:
                # Groups, official accounts, and service chats are excluded.
                self.changes.mark_read(mark)
                self.pending_marks.pop(mark.key, None)
                continue
            self.current = chat
            self.Tools.activate_chatList(chat.chat_list)
            messages = self._read("讀取好友聊天訊息", chat.snapshot, self._refresh)
            self.tracker = TailTracker()
            self.tracker.update(messages)
            self.changes.mark_read(mark)
            self.pending_marks.pop(mark.key, None)
            if messages:
                yield mark.name, chat, messages[-1]

    def _active_events(self, stop):
        if not stop.is_set() and self.current and self.tracker:
            if "session_item_" + self.current.contact in getattr(self, "blocked_keys", set()):
                return
            new, _ = self.tracker.update(self._read("讀取目前聊天訊息", self.current.snapshot, self._refresh))
            if new:
                yield self.current.contact, self.current, new[-1]
