import unittest
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

from reply_core import AllFriendsSession, Message, Settings, TailTracker
from session_scan import SessionChanges, SessionMark, parse_session, scan_pages
from wechat_backend import AllFriendsBackend


def mark(name, preview="舊訊息", unread=0, identity=()):
    return SessionMark("session_item_" + name, name, preview, unread, identity)


class Chat:
    def __init__(self):
        self.sent, self.messages = [], []
    def is_incoming(self, message):
        return message.native
    def send(self, text, stop):
        self.sent.append(text)
        return True
    def snapshot(self):
        return self.messages


class Multi:
    def __init__(self):
        self.events = []
    def poll(self, stop):
        events, self.events = self.events, []
        yield from events


class AllFriendsTests(unittest.TestCase):
    def setUp(self):
        self.logs, self.now = [], 0
        self.settings = Settings(preview_only=False)
        self.session = AllFriendsSession(self.settings, self.logs.append, lambda: self.now)
        self.backend, self.stop = Multi(), Event()
        self.a, self.b = Chat(), Chat()

    def event(self, name, chat, incoming=True):
        return name, chat, Message((1,), "text", "你好", incoming)

    def test_two_friends_have_independent_cooldowns(self):
        self.backend.events = [self.event("甲", self.a), self.event("乙", self.b)]
        self.session.step(self.backend, self.stop)
        self.assertEqual((len(self.a.sent), len(self.b.sent)), (1, 1))
        self.now = 5
        self.backend.events = [self.event("甲", self.a), self.event("乙", self.b)]
        self.session.step(self.backend, self.stop)
        self.assertEqual((len(self.a.sent), len(self.b.sent)), (1, 1))
        self.now = 31
        self.backend.events = [self.event("甲", self.a)]
        self.session.step(self.backend, self.stop)
        self.assertEqual((len(self.a.sent), len(self.b.sent)), (2, 1))

    def test_friend_name_in_logs(self):
        self.backend.events = [self.event("甲", self.a)]
        self.session.step(self.backend, self.stop)
        self.assertTrue(all(line.startswith("【甲】") for line in self.logs))

    def test_preview_applies_to_all(self):
        self.settings.preview_only = True
        self.backend.events = [self.event("甲", self.a), self.event("乙", self.b)]
        self.session.step(self.backend, self.stop)
        self.assertEqual(self.a.sent + self.b.sent, [])
        self.assertEqual(len(self.logs), 2)

    def test_stop_blocks_all_friends(self):
        self.backend.events = [self.event("甲", self.a), self.event("乙", self.b)]
        self.stop.set()
        self.session.step(self.backend, self.stop)
        self.assertEqual(self.a.sent + self.b.sent, [])

    def test_outgoing_is_skipped_for_each_friend(self):
        self.backend.events = [self.event("甲", self.a, False), self.event("乙", self.b)]
        self.session.step(self.backend, self.stop)
        self.assertEqual((len(self.a.sent), len(self.b.sent)), (0, 1))


class ScanTests(unittest.TestCase):
    def test_badge_languages_and_time_changes(self):
        for badge in ["[2条]", "[2則]", "[2]"]:
            first = parse_session("session_item_甲", f"甲\n{badge}\n你好\n12:01")
            later = parse_session("session_item_甲", f"甲\n{badge}\n你好\n昨天 12:01")
            self.assertEqual(first.unread, 2)
            self.assertEqual(first.preview, "你好")
            self.assertEqual(first.token, later.token)

    def test_muted_preview_is_not_excluded(self):
        item = parse_session("session_item_甲", "甲\n訊息免打擾\n新文字\n12:01")
        self.assertEqual(item.preview, "新文字")
        changes = SessionChanges({item.key: mark("甲")})
        self.assertEqual(changes.update({item.key: item}), [item])

    def test_no_old_unread_on_start(self):
        item = mark("甲", unread=3)
        changes = SessionChanges({item.key: item})
        self.assertEqual(changes.update({item.key: item}), [])

    def test_mark_read_allows_identical_next_message(self):
        first = mark("甲", "你好", 1)
        changes = SessionChanges({first.key: first})
        changes.mark_read(first)
        self.assertEqual(changes.update({first.key: first}), [first])

    def test_new_friend_is_detected(self):
        changes = SessionChanges({})
        first = mark("新好友", "你好", 1)
        self.assertEqual(changes.update({first.key: first}), [first])

    def test_lower_unread_count_alone_is_not_a_message(self):
        old, new = mark("甲", "你好", 3), mark("甲", "你好", 0)
        changes = SessionChanges({old.key: old})
        self.assertEqual(changes.update({new.key: new}), [])

    def test_scan_includes_lower_pages_and_overlaps(self):
        pages = [[mark("甲"), mark("乙")], [mark("乙"), mark("丙")], [mark("丁", "新訊息", 1)]]
        index = [0]
        def down():
            index[0] += 1
            return index[0] < len(pages)
        result = scan_pages(lambda: pages[index[0]], lambda: None, down, Event())
        self.assertEqual(set(result), {"session_item_" + name for name in "甲乙丙丁"})
        self.assertEqual(result["session_item_丁"].unread, 1)

    def test_repeating_bottom_page_stops(self):
        read = Mock(return_value=[mark("甲")])
        scan_pages(read, lambda: None, lambda: True, Event())
        self.assertEqual(read.call_count, 2)

    def test_scan_does_not_silently_truncate(self):
        counter = [0]
        def read():
            counter[0] += 1
            return [mark(str(counter[0]))]
        with self.assertRaises(RuntimeError):
            scan_pages(read, lambda: None, lambda: True, Event(), max_pages=3)

    def test_rebuilt_row_across_pages_is_merged(self):
        pages = [[mark("甲", identity=(1,)), mark("乙")], [mark("甲", "新預覽", 2, identity=(2,))]]
        index = [0]
        def down():
            index[0] += 1
            return index[0] < len(pages)
        result = scan_pages(lambda: pages[index[0]], lambda: None, down, Event())
        self.assertEqual(set(result), {"session_item_甲", "session_item_乙"})
        self.assertEqual(result["session_item_甲"].identity, (2,))
        self.assertEqual(result["session_item_甲"].preview, "新預覽")
        self.assertFalse(result["session_item_甲"].ambiguous)

    def test_same_page_ambiguity_is_preserved_across_pages(self):
        from dataclasses import replace
        ambiguous = replace(mark("甲"), ambiguous=True)
        pages = [[ambiguous, mark("乙")], [mark("甲", identity=(99,))]]
        index = [0]
        def down():
            index[0] += 1
            return index[0] < len(pages)
        result = scan_pages(lambda: pages[index[0]], lambda: None, down, Event())
        self.assertTrue(result["session_item_甲"].ambiguous)

    def test_ambiguous_friend_does_not_block_other_friends(self):
        from dataclasses import replace
        old_a, old_b = mark("甲"), mark("乙")
        ambiguous = replace(mark("甲", "新訊息", 1), ambiguous=True)
        new_b = mark("乙", "你好", 1)
        changes = SessionChanges({old_a.key: old_a, old_b.key: old_b})
        self.assertEqual(changes.update({ambiguous.key: ambiguous, new_b.key: new_b}), [new_b])

    def test_runtime_id_change_alone_is_not_a_new_message(self):
        first, rebuilt = mark("甲", identity=(1,)), mark("甲", identity=(999,))
        changes = SessionChanges({first.key: first})
        self.assertEqual(changes.update({rebuilt.key: rebuilt}), [])

    def test_cancel_during_scan(self):
        stop = Event()
        stop.set()
        read = Mock()
        self.assertEqual(scan_pages(read, lambda: None, lambda: True, stop), {})
        read.assert_not_called()


class BackendAllTests(unittest.TestCase):
    def setUp(self):
        self.backend = AllFriendsBackend.__new__(AllFriendsBackend)
        self.backend.main = Mock()
        self.backend.Tools = Mock()
        self.backend.Tools.is_group_chat.return_value = False
        self.backend.Buttons = SimpleNamespace(VideoCallButton={"title": "Video Call"})

    def test_group_is_excluded_before_sending(self):
        self.backend.Tools.is_group_chat.return_value = True
        self.assertIsNone(self.backend._attach("群聊"))

    def test_official_or_service_chat_is_excluded(self):
        self.backend.main.child_window.return_value.exists.return_value = False
        self.assertIsNone(self.backend._attach("官方帳號"))

    def test_warning_is_emitted_once_and_does_not_stop(self):
        self.backend.report = Mock()
        self.backend._warn_ambiguous("session_item_甲")
        self.backend._warn_ambiguous("session_item_甲")
        self.backend.report.assert_called_once()
        self.assertIn("其他好友繼續", self.backend.report.call_args.args[0])

    def test_ambiguous_active_chat_is_skipped(self):
        self.backend.blocked_keys = {"session_item_甲"}
        self.assertIsNone(self.backend._attach("甲"))

    def test_active_message_arriving_during_scan_is_captured(self):
        chat = Chat()
        chat.contact = "甲"
        chat.messages = [Message((1,), "text", "舊訊息", True)]
        self.backend.current = chat
        self.backend.tracker = TailTracker()
        self.backend.tracker.update(chat.messages)
        self.backend._current_name = lambda: "甲"
        def scan(stop):
            chat.messages.append(Message((2,), "text", "掃描時收到", True))
            return {}
        self.backend._scan = scan
        self.backend.changes = SessionChanges({})
        events = list(self.backend.poll(Event()))
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0][2].text, "掃描時收到")


if __name__ == "__main__":
    unittest.main()
