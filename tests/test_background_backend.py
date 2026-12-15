import sqlite3
import tempfile
import unittest
from pathlib import Path
from threading import Event
from unittest.mock import Mock, patch

from background_backend import BackgroundBackend, LazyReplyChat, PopupSender
from local_inbox import InboxEvent, LocalInbox, memory_only_reader, select_account, wechat_processes
from reply_core import AllFriendsSession, Rule, Settings
from send_confirmation import SendUnconfirmed
from ui_recovery import ReadCancelled
from window_focus import FocusUnavailable


def row(number=2, content="你好", sender="alice", kind="文本", **extra):
    return dict(local_id=number, sort_seq=number, shard="message_0", content=content,
                sender_username=sender, type=kind, create_time=1001, **extra)


class BackgroundTests(unittest.TestCase):
    def setUp(self):
        self.stop, self.inbox, self.sender = Event(), Mock(), Mock()
        self.inbox.still_current.return_value = True
        self.sender.send.return_value = True
        self.factory = Mock(return_value=self.sender)
        self.event = InboxEvent("alice", "甲", row())
        self.minimizer = Mock()
        self.backend = BackgroundBackend(self.stop, inbox_factory=Mock(return_value=self.inbox),
            sender_factory=self.factory, minimizer=self.minimizer)
        self.logs = []

    def session(self, **settings):
        return AllFriendsSession(Settings(**settings), self.logs.append)

    def test_idle_never_creates_visible_sender(self):
        self.inbox.poll.return_value = []
        session = self.session(preview_only=False)
        for _ in range(4):
            session.step(self.backend, self.stop)
        self.factory.assert_not_called()
        self.minimizer.assert_called_once()

    def test_preview_never_opens_wechat(self):
        self.inbox.poll.return_value = [self.event]
        self.session().step(self.backend, self.stop)
        self.factory.assert_not_called()
        self.assertTrue(any("預覽回覆" in text for text in self.logs))

    def test_only_actual_reply_opens_then_minimizes_once(self):
        self.inbox.poll.return_value = [self.event]
        self.session(preview_only=False).step(self.backend, self.stop)
        self.factory.assert_called_once()
        self.sender.send.assert_called_once()
        self.sender.minimize.assert_called_once()
        self.assertTrue(any("已確認回覆" in text for text in self.logs))

    def test_excluded_text_never_opens_wechat(self):
        for value in [row(kind="图片"), row(content=""), row(content="[自動回覆] 收到"),
                      row(sender="self")]:
            with self.subTest(value=value):
                self.inbox.poll.return_value = [InboxEvent("alice", "甲", value)]
                self.session(preview_only=False).step(self.backend, self.stop)
        self.factory.assert_not_called()

    def test_unmatched_rule_never_opens_wechat(self):
        self.inbox.poll.return_value = [self.event]
        self.session(preview_only=False, default_reply="", rules=[]).step(self.backend, self.stop)
        self.factory.assert_not_called()

    def test_cooldown_uses_account_id_after_contact_is_renamed(self):
        self.inbox.poll.side_effect = [[self.event], [InboxEvent("alice", "新備註", row(3))]]
        session = self.session(preview_only=False)
        session.step(self.backend, self.stop)
        session.step(self.backend, self.stop)
        self.factory.assert_called_once()
        self.assertEqual(list(session.friends), ["alice"])

    def test_stale_message_never_opens_wechat(self):
        self.inbox.still_current.return_value = False
        self.inbox.poll.return_value = [self.event]
        self.session(preview_only=False).step(self.backend, self.stop)
        self.factory.assert_not_called()

    def test_stop_before_open_does_not_open_or_send(self):
        self.stop.set()
        self.assertFalse(LazyReplyChat(self.backend, self.event).send("test", self.stop))
        self.factory.assert_not_called()

    def test_uncertain_send_keeps_window_visible_and_never_retries(self):
        self.sender.send.side_effect = SendUnconfirmed("草稿仍在")
        self.inbox.poll.return_value = [self.event]
        with self.assertRaises(SendUnconfirmed):
            self.session(preview_only=False).step(self.backend, self.stop)
        self.sender.send.assert_called_once()
        self.sender.minimize.assert_not_called()
        self.assertFalse(any("已確認回覆" in text for text in self.logs))

    def test_focus_wait_keeps_message_pending_before_input(self):
        self.sender.send.side_effect = [FocusUnavailable("wait"), True]
        self.inbox.poll.return_value = [self.event]
        session = self.session(preview_only=False)
        with self.assertRaises(FocusUnavailable):
            session.step(self.backend, self.stop)
        self.assertIsNotNone(session.pending)
        self.sender.minimize.assert_not_called()
        session.step(self.backend, self.stop)
        self.sender.minimize.assert_called_once()
        self.assertIsNone(session.pending)

    def test_stop_after_initialization_cleans_reader_without_minimizing(self):
        self.stop.set()
        minimizer = Mock()
        with self.assertRaises(ReadCancelled):
            BackgroundBackend(self.stop, inbox_factory=Mock(return_value=self.inbox), minimizer=minimizer)
        self.inbox.close.assert_called_once()
        minimizer.assert_not_called()

    def test_initial_minimize_failure_cleans_reader(self):
        with self.assertRaises(OSError):
            BackgroundBackend(self.stop, inbox_factory=Mock(return_value=self.inbox),
                              minimizer=Mock(side_effect=OSError("fail")))
        self.inbox.close.assert_called_once()

    def test_close_cleans_reader(self):
        self.backend.close()
        self.inbox.close.assert_called_once()


class InboxTests(unittest.TestCase):
    def setUp(self):
        self.contacts = [("alice", "甲", "", 3, 0, 0), ("bob", "乙", "", 3, 0, 0)]
        self.messages = {"alice": row(1), "bob": row(1, sender="bob")}
        self.users = ["alice", "bob"]
        self.inbox = LocalInbox.__new__(LocalInbox)
        self.inbox.stop = Event()
        self.inbox.report = Mock()
        self.inbox.started_at = 1000
        self.inbox.previous = {u: ("message_0", 1, 1) for u in self.users}
        self.inbox.names = {}
        self.inbox.db = Mock(wxid="self")
        self.inbox.db._contact_conn.side_effect = self.contact_connection
        self.inbox.db.get_sessions.side_effect = lambda limit: [{"username": u} for u in self.users]
        self.inbox.db.get_messages.side_effect = lambda user, limit: [self.messages[user]] if user in self.messages else []

    def contact_connection(self):
        c = sqlite3.connect(":memory:")
        c.row_factory = sqlite3.Row
        c.execute("CREATE TABLE contact(username,nick_name,remark,flag,verify_flag,delete_flag)")
        c.execute("CREATE TABLE biz_info(username)")
        c.executemany("INSERT INTO contact VALUES(?,?,?,?,?,?)", self.contacts)
        return c

    def test_baseline_and_idle_do_not_yield_history(self):
        self.assertEqual(self.inbox.poll(), [])

    def test_new_private_text_and_duplicate(self):
        self.messages["alice"] = row()
        events = self.inbox.poll()
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].username, "alice")
        self.assertEqual(self.inbox.poll(), [])

    def test_own_outgoing_does_not_yield(self):
        self.messages["alice"] = row(sender="self")
        self.assertEqual(self.inbox.poll(), [])

    def test_groups_officials_services_and_strangers_are_excluded(self):
        for user, flag, verified in [("group@chatroom", 3, 0), ("gh_public", 3, 0),
                                     ("stranger", 4, 0), ("verified", 3, 1), ("filehelper", 3, 0)]:
            self.contacts.append((user, user, "", flag, verified, 0))
            self.users.append(user)
            self.messages[user] = row(sender=user)
        self.assertEqual(self.inbox.poll(), [])

    def test_duplicate_name_with_friend_or_group_is_not_selected(self):
        self.contacts.append(("group@chatroom", "甲", "", 3, 0, 0))
        self.messages["alice"] = row()
        self.assertEqual(self.inbox.poll(), [])
        self.inbox.poll()
        self.inbox.report.assert_called_once()

    def test_same_content_new_id_is_new(self):
        self.messages["alice"] = row()
        self.assertEqual(len(self.inbox.poll()), 1)
        self.messages["alice"] = row(3)
        self.assertEqual(len(self.inbox.poll()), 1)

    def test_old_snapshot_does_not_regress_cursor_and_replay(self):
        self.messages["alice"] = row(3)
        self.inbox.poll()
        self.messages["alice"] = row(1)
        self.assertEqual(self.inbox.poll(), [])
        self.messages["alice"] = row(3)
        self.assertEqual(self.inbox.poll(), [])

    def test_newly_discovered_old_history_is_skipped(self):
        self.contacts.append(("charlie", "丙", "", 3, 0, 0))
        self.users.append("charlie")
        value = row(5, sender="charlie")
        value["create_time"] = 900
        self.messages["charlie"] = value
        self.assertEqual(self.inbox.poll(), [])
        self.messages["charlie"] = row(6, sender="charlie")
        self.assertEqual(len(self.inbox.poll()), 1)

    def test_same_second_new_friend_history_is_conservatively_skipped(self):
        self.inbox.previous.pop("alice")
        self.messages["alice"]["create_time"] = 1000
        self.assertEqual(self.inbox.poll(), [])

    def test_current_message_rechecked_for_id_content_and_name(self):
        self.messages["alice"] = row()
        event = self.inbox.poll()[0]
        self.assertTrue(self.inbox.still_current(event))
        self.messages["alice"] = row(3)
        self.assertFalse(self.inbox.still_current(event))

    def test_stop_interrupts_poll(self):
        self.inbox.stop.set()
        with self.assertRaises(ReadCancelled):
            self.inbox.poll()

    def test_cleanup_drops_keys_and_removes_cache(self):
        with tempfile.TemporaryDirectory() as parent:
            self.inbox.cache = tempfile.TemporaryDirectory(dir=parent)
            location = Path(self.inbox.cache.name)
            (location / "cache.db").write_bytes(b"fixture")
            self.inbox.db._keys = {"fixture": b"private"}
            self.inbox.close()
            self.assertFalse(location.exists())
            self.assertIsNone(self.inbox.db)


class AccountTests(unittest.TestCase):
    def test_other_windows_users_processes_are_never_inspected(self):
        import psutil
        current = Mock()
        current.username.return_value = "PC\\Owner"
        own = Mock(info={"name": "Weixin.exe"})
        own.username.return_value = "pc\\owner"
        other = Mock(info={"name": "WeChat.exe"})
        other.username.return_value = "PC\\Other"
        unrelated = Mock(info={"name": "unrelated.exe"})
        gone = Mock(info={"name": "Weixin.exe"})
        gone.username.side_effect = psutil.NoSuchProcess(4)
        with patch("psutil.Process", return_value=current), patch("psutil.process_iter", return_value=[own, other, unrelated, gone]):
            self.assertEqual(wechat_processes(), [own])
        unrelated.username.assert_not_called()
        other.open_files.assert_not_called()

    def test_active_account_is_selected_from_open_files_not_mtime(self):
        module = Mock()
        account = Path("C:/fixtures/current")
        with patch("local_inbox.active_account_directories", return_value=[account]):
            self.assertEqual(select_account(module), (str(account.parent), account.name))
        module.auto_detect_db_dir.assert_not_called()

    def test_multiple_active_accounts_require_selection(self):
        with patch("local_inbox.active_account_directories", return_value=[Path("a"), Path("b")]):
            with self.assertRaisesRegex(RuntimeError, "多個"):
                select_account(Mock())

    def test_explicit_folder_must_contain_db_storage(self):
        with tempfile.TemporaryDirectory() as parent:
            account = Path(parent) / "selected"
            account.mkdir()
            with self.assertRaises(RuntimeError):
                select_account(Mock(), str(account))
            (account / "db_storage").mkdir()
            self.assertEqual(select_account(Mock(), str(account))[1], "selected")

    def test_background_settings_validate_and_roundtrip(self):
        for field, value in [("background_mode", "yes"), ("account_directory", 12)]:
            with self.subTest(field=field), self.assertRaises(ValueError):
                Settings(**{field: value}).validate(require_contact=False)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            settings = Settings(background_mode=True, account_directory="C:/資料/微信")
            settings.save(path)
            self.assertEqual(Settings.load(path), settings)


if __name__ == "__main__":
    unittest.main()
