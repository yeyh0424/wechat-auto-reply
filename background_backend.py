"""Minimized inbox polling, with a visible sender created only on demand."""
from __future__ import annotations

from reply_core import Message
from session_scan import SessionMark
from ui_recovery import ReadCancelled, WindowUnavailable


def minimize_wechat():
    import psutil
    import win32gui
    import win32process
    from ui_recovery import find_wechat_window
    try:
        handle = find_wechat_window(win32gui,
            lambda h: win32process.GetWindowThreadProcessId(h)[1],
            lambda pid: psutil.Process(pid).name())
    except WindowUnavailable:
        return  # A hidden/tray window is already out of the way.
    win32gui.ShowWindow(handle, 6)  # SW_MINIMIZE; never restore or focus here.


class PopupSender:
    def __init__(self, stop, report=None):
        # Defer every UIA import and visible operation until send() is needed.
        from wechat_backend import AllFriendsBackend
        from wechat_ui import SESSION_LIST, UiTools, selectors
        from pyweixin import Tools
        from pywinauto import Desktop
        import psutil
        import win32gui
        import win32process
        self.backend = AllFriendsBackend.__new__(AllFriendsBackend)
        b = self.backend
        b.stop, b.report = stop, report
        b.Tools, b.win32gui = UiTools(Tools, before_input=b._require_focus), win32gui
        b.Desktop, b.psutil, b.win32process = Desktop, psutil, win32process
        b.Buttons, b.Edits, b.Lists, b.Texts = selectors()
        b.session_selector = dict(SESSION_LIST)
        b.not_care, b.blocked_keys = set(), set()
        b._read("有待回覆新訊息：還原微信", b._open_main)
        self.pid = win32process.GetWindowThreadProcessId(b.main_handle)[1]
        from wechat_ui import ensure_session_list
        b.sessions = b._read("開啟好友會話列表",
                            lambda: ensure_session_list(b.main, before_click=b._require_focus), b._refresh)

    def send(self, event, text, stop, still_current):
        b = self.backend
        mark = SessionMark("session_item_" + event.name, event.name, "", 0)
        b._select_session(mark, stop)
        chat = b._attach(event.name)
        if chat is None:
            raise RuntimeError("無法確認待回覆對象為好友私訊；已停止，未輸入回覆。")
        b.Tools.activate_chatList(chat.chat_list)
        rows = chat.snapshot()
        kind = event.message().kind
        # Voice payloads in the DB are XML/metadata, not the bubble's visible
        # name. Validate their stable DB identity/type/sender in still_current
        # after confirming the exact private chat and the visible sender.
        # Voice UI names are checked by message_kind(), without playing audio.
        visible_match = bool(rows) and (
            (kind == "voice" and rows[-1].kind == "voice")
            or (kind == "text" and rows[-1].kind == "text"
                                and rows[-1].text == event.row.get("content")))
        if not visible_match and kind == "voice":
            b._set_phase("提示：畫面未能確認最新語音訊息，本次未輸入或傳送回覆。")
        if (not visible_match or not chat.is_incoming(rows[-1]) or not still_current(event)):
            return False  # A manual reply/new message has superseded this event.
        result = chat.send(text, stop)
        if not result and chat.editor.window_text().strip():
            raise RuntimeError("已停止傳送；微信輸入框仍有草稿，請手動檢查。")
        return result

    def minimize(self):
        b = self.backend
        handle = b.main_handle
        if (b.win32gui.IsWindow(handle)
                and b.win32process.GetWindowThreadProcessId(handle)[1] == self.pid):
            b.win32gui.ShowWindow(handle, 6)


class LazyReplyChat:
    def __init__(self, owner, event):
        self.owner, self.event = owner, event
        self.conversation_id = event.username

    def is_incoming(self, message):
        return self.event.row.get("sender_username") == self.event.username

    def send(self, text, stop):
        if stop.is_set() or not self.owner.inbox.still_current(self.event):
            return False
        sender = self.owner.sender_factory(stop, report=self.owner.report)
        # No retry/finally-minimize: errors must leave the draft visible.
        result = sender.send(self.event, text, stop, self.owner.inbox.still_current)
        sender.minimize()
        return result


class BackgroundBackend:
    def __init__(self, stop, report=None, account_directory="", inbox_factory=None,
                 sender_factory=PopupSender, minimizer=minimize_wechat):
        if inbox_factory is None:
            from local_inbox import LocalInbox
            inbox_factory = LocalInbox
        self.report, self.sender_factory = report, sender_factory
        self.inbox = inbox_factory(stop, account_directory=account_directory, report=report)
        try:
            if stop.is_set():
                raise ReadCancelled()
            minimizer()
        except BaseException:
            self.close()
            raise

    def poll(self, stop):
        for event in self.inbox.poll():
            if stop.is_set():
                return
            yield event.name, LazyReplyChat(self, event), event.message()

    def close(self):
        self.inbox.close()
