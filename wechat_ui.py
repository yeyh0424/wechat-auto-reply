"""Language-independent selectors for the WeChat 4.1 main window.

IDs were checked against the installed 4.1.15.13 client. The client can expose
mixed-language labels, so a single guessed language is not sufficient.
"""
from __future__ import annotations

from types import SimpleNamespace
import re


SESSION_LIST = {"auto_id": "session_list", "control_type": "List"}
MESSAGE_LIST = {"auto_id": "chat_message_list", "control_type": "List"}
NAVIGATION = {"auto_id": "MainView.main_tabbar", "control_type": "ToolBar"}
EDITOR = {"auto_id": "chat_input_field", "control_type": "Edit"}
CURRENT_NAME = {
    "auto_id": "content_view.top_content_view.title_h_view.left_v_view.left_content_v_view.left_ui_.big_title_line_h_view.current_chat_name_label",
    "control_type": "Text",
}
GROUP_COUNT = {
    "auto_id": "content_view.top_content_view.title_h_view.left_v_view.left_content_v_view.left_ui_.big_title_line_h_view.current_chat_count_label",
    "control_type": "Text",
}
CHAT_TAB_NAMES = {"微信", "WeChat", "Weixin", "Chats", "聊天", "對話", "会话"}
VIDEO_CALL = {
    "control_type": "Button",
    "title_re": r"^(?:视频聊天|视频通话|視訊通話|視訊聊天|Video [Cc]all|Video [Cc]hat)$",
}
PRIVATE_CALL = {"auto_id": "voip_button", "control_type": "Button"}
TICKLE = {"control_type": "MenuItem", "title_re": r"^(?:拍一拍|Tickle|Nudge)$"}
NOT_CARE = {"session_item_" + name for name in (
    "服务号", "公众号", "服務賬號", "官方賬號", "Service Accounts", "Official Accounts"
)}

# The installed pyweixin 1.9.8 describes voice accessibility names as
# `语音3"秒` / `語音3"秒` / `Audio3"sec`; some clients use [语音].
# A literal text message with the same words must remain a text message.
VOICE_BUBBLE = re.compile(
    r'^(?:\[(?:语音|語音|Audio|Voice)\](?=\s|\d|$)|'
    r'(?:语音|語音|Audio|Voice)\s*\d{1,2}\s*'
    r'(?:["″”]\s*(?:秒|sec(?:onds?)?)?|(?:秒|sec(?:onds?)?)(?=\s|$)))', re.I)
VOICE_CALL_LABEL = re.compile(r"^(?:(?:Voice|Audio)\s+(?:Call|Chat)\b|(?:语音|語音)\s*(?:通话|通話|聊天))", re.I)


def message_kind(class_name, text):
    if class_name == "mmui::ChatTextItemView":
        return "text"
    if (isinstance(class_name, str) and class_name.startswith("mmui::")
            and isinstance(text, str) and VOICE_BUBBLE.match(text.strip())
            and not VOICE_CALL_LABEL.match(text.strip())):
        return "voice"
    return "other"


class SessionRowUnavailable(Exception):
    """The row disappeared or cannot be uniquely selected in this viewport."""


class SessionSelectionFailed(Exception):
    """A specific conversation was not confirmed; no reply may be entered."""


def session_click_point(sessions, row):
    """Return a screen point inside the visible intersection, never row center.

    Virtualized rows can extend below the list's bottom edge. Their default
    center can be outside the list, even though the row is reported visible.
    """
    viewport, rect = sessions.rectangle(), row.rectangle()
    left, right = max(viewport.left, rect.left), min(viewport.right, rect.right)
    top, bottom = max(viewport.top, rect.top), min(viewport.bottom, rect.bottom)
    if right - left < 8 or bottom - top < 8:
        raise SessionSelectionFailed("會話列的可見範圍不足，未點選或輸入回覆。")
    return (left + right) // 2, (top + bottom) // 2


def wait_for_chat_name(read_name, expected, stop, checks=30, interval=0.1):
    """Require the exact header twice; do not accept partial/fuzzy names."""
    from ui_recovery import ReadCancelled
    matches = 0
    for _ in range(checks):
        if stop.is_set():
            raise ReadCancelled()
        matches = matches + 1 if read_name() == expected else 0
        if matches >= 2:
            return True
        if stop.wait(interval):
            raise ReadCancelled()
    return False


def visible_session_rows(sessions):
    """Group visible physical rows by key; overlapping UI wrappers are one row."""
    box = sessions.rectangle()
    groups = {}
    bounds = {}
    for row in sessions.children(control_type="ListItem"):
        rect = row.rectangle()
        if rect.bottom <= rect.top or rect.right <= rect.left:
            continue
        if rect.bottom <= box.top or rect.top >= box.bottom:
            continue
        if rect.right <= box.left or rect.left >= box.right:
            continue
        key = row.automation_id()
        if not key.startswith("session_item_"):
            continue
        existing = groups.setdefault(key, [])
        rectangles = bounds.setdefault(key, [])
        duplicate_index = None
        for index, other in enumerate(rectangles):
            vertical = min(rect.bottom, other.bottom) - max(rect.top, other.top)
            horizontal = min(rect.right, other.right) - max(rect.left, other.left)
            if vertical > 0.6 * min(rect.bottom - rect.top, other.bottom - other.top) and horizontal > 0.6 * min(rect.right - rect.left, other.right - other.left):
                duplicate_index = index
                break
        if duplicate_index is None:
            existing.append(row)
            rectangles.append(rect)
        else:
            # Prefer the newer wrapper if the UIA provider reported the same
            # physical row twice while refreshing the viewport.
            existing[duplicate_index], rectangles[duplicate_index] = row, rect
    return groups


def unique_session_row(sessions, key):
    rows = visible_session_rows(sessions).get(key, [])
    if len(rows) != 1:
        raise SessionRowUnavailable("會話暫時無法唯一定位，本次略過。")
    return rows[0]


def selectors():
    return (
        SimpleNamespace(VideoCallButton=dict(VIDEO_CALL), PrivateCallButton=dict(PRIVATE_CALL)),
        SimpleNamespace(InputEdit=dict(EDITOR)),
        SimpleNamespace(FriendChatList=dict(MESSAGE_LIST)),
        SimpleNamespace(CurrentChatNameText=dict(CURRENT_NAME), GroupLabelText=dict(GROUP_COUNT)),
    )


def has_private_call_controls(window):
    """Positive person-chat check after the caller has excluded group chats.

    4.1.15.13 exposes voip_button ('语音通话') without a separate video
    button. Only inspect controls; never activate either call action.
    """
    for selector in (PRIVATE_CALL, VIDEO_CALL):
        control = window.child_window(**selector)
        if control.exists(timeout=0.2) and control.is_visible():
            return True
    return False


def ensure_session_list(main, before_click=None):
    """Use the visible list directly; click the nav tab only if needed."""
    sessions = main.child_window(**SESSION_LIST)
    if sessions.exists(timeout=0.3) and sessions.is_visible():
        return sessions
    toolbar = main.child_window(**NAVIGATION)
    if not toolbar.exists(timeout=1):
        raise RuntimeError("找不到微信左側導覽列（MainView.main_tabbar）。")
    candidates = [button for button in toolbar.descendants(control_type="Button", class_name="mmui::XTabBarItem")
                  if button.window_text() in CHAT_TAB_NAMES]
    if len(candidates) != 1:
        raise RuntimeError("無法唯一辨識聊天導覽按鈕，請先在微信手動切到聊天頁面後再開始。")
    if before_click:
        before_click()
    candidates[0].click_input()
    if not sessions.exists(timeout=3) or not sessions.is_visible():
        raise RuntimeError("聊天頁面已開啟，但無法讀取會話列表（session_list）。")
    return sessions


class UiTools:
    def __init__(self, raw_tools, before_input=None):
        self.raw_tools = raw_tools
        self.before_input = before_input

    def _ready(self):
        if self.before_input:
            self.before_input()

    def activate_chatList(self, chat_list):
        self._ready()
        return self.raw_tools.activate_chatList(chat_list)

    def is_group_chat(self, window):
        return window.child_window(**GROUP_COUNT).exists(timeout=0.1)

    def is_my_bubble(self, window, item, editor):
        # Open the avatar's menu only; never invoke the Tickle/Nudge action.
        # An own message has no contact-avatar menu on the left.
        self._ready()
        item.right_click_input(coords=(40, 20))
        try:
            incoming = window.child_window(**TICKLE).exists(timeout=0.2)
        finally:
            self._ready()
            editor.click_input()
        return not incoming
