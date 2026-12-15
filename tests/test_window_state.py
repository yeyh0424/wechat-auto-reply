"""Window loss, minimization and reconnection; all desktop calls are mocked."""
import unittest
from threading import Event
from unittest.mock import Mock

from reply_core import AllFriendsSession, Message, Settings
from ui_recovery import ReadCancelled, WindowRecreated, WindowUnavailable
from wechat_backend import AllFriendsBackend
from window_state import require_window_ready


class WindowStateTests(unittest.TestCase):
    def setUp(self):
        self.gui = Mock()
        self.gui.IsWindow.return_value = True
        self.gui.IsWindowVisible.return_value = True
        self.gui.IsIconic.return_value = False
        self.stop = Event()

    def test_ready_does_not_restore_or_request_foreground(self):
        require_window_ready(100, self.gui, self.stop)
        self.gui.ShowWindow.assert_not_called()
        self.gui.SetForegroundWindow.assert_not_called()

    def test_zero_handle_is_never_used(self):
        with self.assertRaises(WindowUnavailable):
            require_window_ready(0, self.gui, self.stop)
        self.gui.ShowWindow.assert_not_called()

    def test_closed_window_waits(self):
        self.gui.IsWindow.return_value = False
        with self.assertRaises(WindowUnavailable):
            require_window_ready(100, self.gui, self.stop)

    def test_hidden_tray_window_waits_for_user(self):
        self.gui.IsWindowVisible.return_value = False
        with self.assertRaisesRegex(WindowUnavailable, "系統匣"):
            require_window_ready(100, self.gui, self.stop)
        self.gui.ShowWindow.assert_not_called()

    def test_delayed_restore_is_accepted(self):
        self.gui.IsIconic.side_effect = [True, True, False]
        require_window_ready(100, self.gui, self.stop, interval=0)
        self.gui.ShowWindow.assert_called_once_with(100, 9)

    def test_failed_restore_pauses_and_can_resume(self):
        self.gui.IsIconic.return_value = True
        self.gui.ShowWindow.side_effect = OSError("restore denied")
        with self.assertRaisesRegex(WindowUnavailable, "最小化"):
            require_window_ready(100, self.gui, self.stop, checks=2, interval=0)
        self.gui.IsIconic.return_value = False
        require_window_ready(100, self.gui, self.stop)

    def test_close_during_restore_pauses(self):
        self.gui.IsIconic.return_value = True
        self.gui.IsWindow.side_effect = [True, False]
        with self.assertRaises(WindowUnavailable):
            require_window_ready(100, self.gui, self.stop, interval=0)

    def test_stop_interrupts_restore(self):
        self.gui.IsIconic.return_value = True
        self.gui.ShowWindow.side_effect = lambda *args: self.stop.set()
        with self.assertRaises(ReadCancelled):
            require_window_ready(100, self.gui, self.stop)

    def test_stopped_job_cannot_restore(self):
        self.stop.set()
        with self.assertRaises(ReadCancelled):
            require_window_ready(100, self.gui, self.stop)
        self.gui.ShowWindow.assert_not_called()


class RootRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.backend = AllFriendsBackend.__new__(AllFriendsBackend)
        self.backend.main = Mock(handle=100)
        self.backend.main.exists.return_value = True
        self.backend.main_handle = 100
        self.backend.win32gui = Mock()
        self.backend.win32gui.IsWindow.return_value = True
        self.backend.win32gui.IsWindowVisible.return_value = True
        self.backend.win32gui.IsIconic.return_value = False
        self.backend.stop = Event()
        self.backend.session_selector = {"auto_id": "session_list"}
        self.backend.Desktop = Mock()
        self.backend._resolve_handle = Mock(return_value=100)

    def test_stale_root_is_reacquired_for_same_native_window(self):
        self.backend.main.exists.return_value = False
        fresh = self.backend.Desktop.return_value.window.return_value
        fresh.exists.return_value = True
        self.assertIs(self.backend._ensure_main(), fresh)
        self.backend.Desktop.return_value.window.assert_called_once_with(handle=100)

    def test_native_state_overrides_stale_uia_minimized_flag(self):
        self.backend.main.is_minimized.return_value = True
        self.assertIs(self.backend._ensure_main(), self.backend.main)
        self.backend.main.is_minimized.assert_not_called()

    def test_uia_not_yet_ready_is_a_resumable_pause(self):
        self.backend.main.exists.return_value = False
        self.backend.Desktop.return_value.window.return_value.exists.return_value = False
        with self.assertRaises(WindowUnavailable):
            self.backend._ensure_main()

    def test_missing_native_window_rechecks_resolver(self):
        self.backend.win32gui.IsWindow.return_value = False
        self.backend._resolve_handle.side_effect = WindowUnavailable("missing")
        with self.assertRaises(WindowUnavailable):
            self.backend._ensure_main()
        self.backend._resolve_handle.assert_called_once()

    def test_replacement_window_requires_fresh_baseline(self):
        self.backend.win32gui.IsWindow.return_value = False
        self.backend._resolve_handle.return_value = 200
        with self.assertRaises(WindowRecreated):
            self.backend._ensure_main()
        self.backend.Desktop.assert_not_called()
        self.assertEqual(self.backend.main_handle, 100)

    def test_pause_keeps_pending_message_and_rest_of_stream(self):
        chat, backend = Mock(), Mock()
        chat.is_incoming.side_effect = [WindowUnavailable("restore"), True, True]
        chat.send.return_value = True
        backend.poll.return_value = iter([
            ("甲", chat, Message((1,), "text", "你好")),
            ("乙", chat, Message((2,), "text", "你好")),
        ])
        session = AllFriendsSession(Settings(preview_only=False), lambda _: None)
        with self.assertRaises(WindowUnavailable):
            session.step(backend, Event())
        chat.send.assert_not_called()
        session.step(backend, Event())
        self.assertEqual(chat.send.call_count, 2)
        backend.poll.assert_called_once()


if __name__ == '__main__':
    unittest.main()
