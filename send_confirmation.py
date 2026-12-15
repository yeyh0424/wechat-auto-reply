"""Verify a single submission through UI reads, without ever retrying a send."""
from threading import Event


class SendUnconfirmed(RuntimeError):
    """Submission was attempted once but the visible result is uncertain."""


def confirm_sent(read_messages, read_draft, tracker, text, stop: Event, checks=25, interval=0.15):
    seen_reply = False
    has_draft = True
    for _ in range(checks):
        if stop.is_set():
            return False
        new, _ = tracker.update(read_messages())
        if any(message.kind == "text" and message.text.strip() == text.strip() for message in new):
            seen_reply = True
        has_draft = bool(read_draft().strip())
        if seen_reply and not has_draft:
            return True
        if stop.wait(interval):
            return False
    if has_draft and not seen_reply:
        detail = "回覆仍留在輸入框，聊天記錄未出現新的回覆。"
    elif has_draft:
        detail = "聊天記錄出現回覆，但輸入框仍有內容。"
    else:
        detail = "輸入框已清空，但聊天記錄未能確認新的回覆。"
    raise SendUnconfirmed(f"無法確認送出：{detail}已停止，請檢查草稿與聊天記錄；程式不會自動重送。")
