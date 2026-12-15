import tempfile
import unittest
from pathlib import Path
from threading import Event

from reply_core import Message, PREFIX, ReplySession, Rule, Settings, TailTracker, parse_rule_lines


def msg(number, text="你好", kind="text", incoming=True):
    return Message((number,), kind, text, incoming)


class FakeBackend:
    def __init__(self, messages=None):
        self.messages = messages or []
        self.sent = []
        self.error_on_send = False
        self.cancel_on_classify = None

    def snapshot(self):
        return self.messages

    def is_incoming(self, message):
        if self.cancel_on_classify:
            self.cancel_on_classify.set()
        return message.native

    def send(self, text, stop):
        if self.error_on_send:
            raise RuntimeError("模擬傳送失敗")
        if stop.is_set():
            return False
        self.sent.append(text)
        return True


class RulesTests(unittest.TestCase):
    def test_keyword_priority_and_casefold(self):
        settings = Settings(rules=[Rule(["急事"], "請打電話"), Rule(["hello"], "你好")])
        self.assertEqual(settings.reply_for("HELLO 急事"), PREFIX + "請打電話")
        self.assertEqual(settings.reply_for("HELLO"), PREFIX + "你好")

    def test_default_and_empty_default(self):
        settings = Settings(default_reply="稍後回覆", rules=[])
        self.assertEqual(settings.reply_for("unknown"), PREFIX + "稍後回覆")
        settings.default_reply = ""
        self.assertEqual(settings.reply_for("unknown"), "")

    def test_rule_lines_and_arrow_in_reply(self):
        rules = parse_rule_lines("你好|hello => 你好 => 收到\n\n地址 => 稍後提供")
        self.assertEqual(rules[0], Rule(["你好", "hello"], "你好 => 收到"))
        self.assertEqual(len(rules), 2)

    def test_invalid_lines_or_empty_keyword(self):
        with self.assertRaises(ValueError):
            parse_rule_lines("錯誤格式")
        with self.assertRaises(ValueError):
            Settings(contact="好友", rules=parse_rule_lines("|hello => 嗨")).validate()

    def test_invalid_cooldowns(self):
        for value in [0, -1, float("nan"), float("inf"), True, "30"]:
            with self.subTest(value=value), self.assertRaises(ValueError):
                Settings(contact="好友", cooldown_seconds=value).validate()

    def test_config_round_trip_with_unicode(self):
        with tempfile.TemporaryDirectory() as directory:
            filename = Path(directory) / "config.json"
            settings = Settings(contact="測試好友😀", preview_only=False)
            settings.save(filename)
            self.assertEqual(Settings.load(filename), settings)
            self.assertFalse(filename.with_suffix(".tmp").exists())

    def test_invalid_config_is_not_silently_overwritten(self):
        with tempfile.TemporaryDirectory() as directory:
            filename = Path(directory) / "config.json"
            filename.write_text('{"rules": "invalid"}', encoding="utf-8")
            with self.assertRaises(ValueError):
                Settings.load(filename)
            self.assertEqual(filename.read_text(encoding="utf-8"), '{"rules": "invalid"}')


class SessionTests(unittest.TestCase):
    def setUp(self):
        self.settings = Settings(contact="測試好友", preview_only=False, cooldown_seconds=30)
        self.now = 0.0
        self.logs = []
        self.stop = Event()
        self.backend = FakeBackend([msg(1, "舊訊息")])
        self.session = ReplySession(self.settings, self.logs.append, clock=lambda: self.now)
        self.session.step(self.backend, self.stop)

    def add(self, number, text="你好", kind="text", incoming=True):
        self.backend.messages.append(msg(number, text, kind, incoming))
        self.session.step(self.backend, self.stop)

    def test_history_is_not_replied_to(self):
        self.assertEqual(self.backend.sent, [])
        self.assertIn("現有聊天記錄已略過", self.logs[0])

    def test_fresh_incoming_then_duplicate(self):
        self.add(2)
        self.session.step(self.backend, self.stop)
        self.assertEqual(len(self.backend.sent), 1)

    def test_own_message_and_nontext_ignored(self):
        self.add(2, incoming=False)
        self.add(3, kind="other")
        self.assertEqual(self.backend.sent, [])

    def test_cooldown_skips_without_later_replay(self):
        self.add(2)
        self.now = 5
        self.add(3)
        self.now = 40
        self.session.step(self.backend, self.stop)
        self.assertEqual(len(self.backend.sent), 1)
        self.add(4)
        self.assertEqual(len(self.backend.sent), 2)

    def test_preview_does_not_send(self):
        self.settings.preview_only = True
        self.add(2)
        self.assertEqual(self.backend.sent, [])
        self.assertTrue(any("未傳送" in log for log in self.logs))

    def test_stop_before_poll_and_before_send(self):
        self.stop.set()
        self.add(2)
        self.assertEqual(self.backend.sent, [])
        self.stop.clear()
        self.backend.cancel_on_classify = self.stop
        self.add(3)
        self.assertEqual(self.backend.sent, [])

    def test_rebuilt_ui_does_not_replay_history(self):
        self.backend.messages = [msg(100, "歷史訊息"), msg(101, "你好")]
        self.session.step(self.backend, self.stop)
        self.assertEqual(self.backend.sent, [])
        self.assertTrue(any("重新建立起點" in log for log in self.logs))
        self.add(102)
        self.assertEqual(len(self.backend.sent), 1)

    def test_empty_snapshot_keeps_existing_anchor(self):
        self.backend.messages = []
        self.session.step(self.backend, self.stop)
        self.backend.messages = [msg(1, "舊訊息"), msg(2)]
        self.session.step(self.backend, self.stop)
        self.assertEqual(len(self.backend.sent), 1)

    def test_start_with_empty_chat_then_first_message(self):
        session = ReplySession(self.settings, self.logs.append)
        backend = FakeBackend()
        session.step(backend, self.stop)
        backend.messages = [msg(20)]
        session.step(backend, self.stop)
        self.assertEqual(len(backend.sent), 1)

    def test_burst_uses_final_message(self):
        self.backend.messages.extend([msg(2, "你好"), msg(3, "緊急")])
        self.session.step(self.backend, self.stop)
        self.assertEqual(self.backend.sent, [PREFIX + "如果有急事，請直接打電話給我，謝謝。"])

    def test_manual_reply_after_incoming_suppresses_auto_reply(self):
        self.backend.messages.extend([msg(2), msg(3, "已手動回覆", incoming=False)])
        self.session.step(self.backend, self.stop)
        self.assertEqual(self.backend.sent, [])

    def test_repeated_content_with_new_runtime_id_is_valid(self):
        self.add(2, "相同文字")
        self.now = 31
        self.add(3, "相同文字")
        self.assertEqual(len(self.backend.sent), 2)

    def test_bot_marked_messages_are_ignored(self):
        self.add(2, "[自動回覆] 收到")
        self.add(3, "[自动回复] 收到")
        self.assertEqual(self.backend.sent, [])

    def test_send_failure_does_not_advance_cooldown_or_auto_retry(self):
        self.backend.error_on_send = True
        with self.assertRaises(RuntimeError):
            self.add(2)
        self.assertIsNone(self.session.last_reply)
        self.backend.error_on_send = False
        self.session.step(self.backend, self.stop)
        self.assertEqual(self.backend.sent, [])

    def test_unconfirmed_send_never_logs_success(self):
        from send_confirmation import SendUnconfirmed
        def uncertain(text, stop):
            raise SendUnconfirmed('回覆仍留在輸入框')
        self.backend.send = uncertain
        with self.assertRaises(SendUnconfirmed):
            self.add(2)
        self.assertFalse(any('已確認回覆' in log for log in self.logs))
        self.assertIsNone(self.session.last_reply)

    def test_ambiguous_runtime_ids_stop(self):
        tracker = TailTracker()
        with self.assertRaises(RuntimeError):
            tracker.update([msg(1), msg(1)])
        with self.assertRaises(RuntimeError):
            tracker.update([Message((), "text", "你好")])


if __name__ == "__main__":
    unittest.main()
