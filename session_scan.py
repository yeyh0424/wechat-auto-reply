"""Pure session-list scanning and change detection, with no Windows imports."""
from __future__ import annotations

import re
from dataclasses import dataclass, replace
from threading import Event


BADGE = re.compile(r"(?:^|\n)\[(\d+)(?:条|則)?\](?=\s|$)")
TIME = re.compile(
    r"^(?:(?:今天|昨天|前天|今日|昨日|Today|Yesterday|星期[一二三四五六日天]|週[一二三四五六日天]|"
    r"Mon(?:day)?|Tue(?:sday)?|Wed(?:nesday)?|Thu(?:rsday)?|Fri(?:day)?|Sat(?:urday)?|Sun(?:day)?)"
    r"(?:\s+.*)?|(?:上午|下午|晚上)?\s*\d{1,2}:\d{2}(?:\s*[AP]M)?|"
    r"\d{2,4}[年/.-]\d{1,2}[月/.-]\d{1,2}日?(?:\s+.*)?)$", re.IGNORECASE
)
FLAGS = {"已置顶", "已置頂", "置顶", "置頂", "Pinned", "Sticky on Top",
         "消息免打扰", "訊息免打擾", "Mute Notifications"}


@dataclass(frozen=True)
class SessionMark:
    key: str
    name: str
    preview: str
    unread: int
    identity: tuple[int, ...] = ()
    ambiguous: bool = False

    @property
    def token(self):
        return self.unread, self.preview


def parse_session(key: str, text: str) -> SessionMark | None:
    if not key.startswith("session_item_"):
        return None
    name = key[len("session_item_"):]
    if not name:
        return None
    match = BADGE.search(text)
    unread = int(match.group(1)) if match else 0
    lines = [line.strip() for line in BADGE.sub("\n", text).splitlines() if line.strip()]
    if lines and lines[-1] != name and TIME.fullmatch(lines[-1]):
        lines.pop()
    # A friend can legitimately send a message equal to a flag or their name;
    # remove metadata only from the start, leaving the message preview intact.
    if lines and lines[0] == name:
        lines.pop(0)
    while len(lines) > 1 and lines[0] in FLAGS:
        lines.pop(0)
    return SessionMark(key, name, "\n".join(lines), unread)


def scan_pages(read_page, go_top, go_down, stop: Event, max_pages=1000):
    """Walk to the bottom, merging overlapping pages; never quietly truncate."""
    if stop.is_set():
        return {}
    go_top()
    result = {}
    previous = None
    for _ in range(max_pages):
        if stop.is_set():
            return result
        page = read_page()
        signature = tuple(mark.key for mark in page)
        for mark in page:
            old = result.get(mark.key)
            # Runtime IDs identify realized UI controls, not conversations.
            # Scrolling may rebuild a row, so merge by its automation key.
            # Only a same-viewport ambiguity reported by the row reader counts.
            result[mark.key] = replace(mark, ambiguous=mark.ambiguous or bool(old and old.ambiguous))
        if signature == previous:
            return result
        previous = signature
        if not page or not go_down():
            return result
    raise RuntimeError("會話列表未能完整掃描，已停止；請確認列表沒有被其他操作持續捲動。")


class SessionChanges:
    def __init__(self, baseline: dict[str, SessionMark]):
        self.previous = dict(baseline)

    def update(self, current: dict[str, SessionMark]) -> list[SessionMark]:
        changed = []
        for key, mark in current.items():
            old = self.previous.get(key)
            if mark.ambiguous:
                self.previous[key] = mark
                continue
            if old is None:
                if mark.unread or mark.preview:
                    changed.append(mark)
            elif mark.preview != old.preview or mark.unread > old.unread:
                changed.append(mark)
            self.previous[key] = mark
        return changed

    def mark_read(self, mark: SessionMark) -> None:
        self.previous[mark.key] = replace(mark, unread=0)
