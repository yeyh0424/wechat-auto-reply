import unittest
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock, patch

from reply_core import AllFriendsSession, Message, Settings
from session_scan import SessionChanges, SessionMark
from ui_recovery import ReadCancelled
from wechat_backend import AllFriendsBackend
from wechat_ui import SessionRowUnavailable
from window_focus import FocusUnavailable, has_foreground, require_foreground


class FocusTests(unittest.TestCase):
    def setUp(self):
        self.gui, self.window = Mock(), SimpleNamespace(handle=100)
        self.gui.GetAncestor.return_value = 200

    def test_already_foreground_needs_no_request(self):
        self.gui.GetForegroundWindow.return_value = 100
        require_foreground(self.window, self.gui, Event(), interval=0)
        self.gui.SetForegroundWindow.assert_not_called()

    def test_delayed_foreground_is_accepted(self):
        self.gui.GetForegroundWindow.side_effect = [200, 200, 200, 100]
        require_foreground(self.window, self.gui, Event(), interval=0)
        self.gui.SetForegroundWindow.assert_called_once_with(100)

    def test_denied_focus_is_resumable(self):
        self.gui.GetForegroundWindow.return_value = 200
        self.gui.SetForegroundWindow.side_effect = OSError("Windows denied focus")
        with self.assertRaises(FocusUnavailable):
            require_foreground(self.window, self.gui, Event(), checks=3, interval=0)

    def test_target_child_is_accepted(self):
        self.gui.GetForegroundWindow.return_value = 101
        self.gui.GetAncestor.return_value = 100
        self.assertTrue(has_foreground(self.gui, 100))
        self.gui.GetAncestor.assert_called_once_with(101, 2)

    def test_other_popup_is_not_accepted(self):
        self.gui.GetForegroundWindow.return_value = 201
        self.gui.GetAncestor.return_value = 201
        self.assertFalse(has_foreground(self.gui, 100))

    def test_stop_cancels_focus_wait(self):
        stop = Event()
        stop.set()
        with self.assertRaises(ReadCancelled):
            require_foreground(self.window, self.gui, stop)
        self.gui.SetForegroundWindow.assert_not_called()


class ScanFocusTests(unittest.TestCase):
    def backend(self):
        backend = AllFriendsBackend.__new__(AllFriendsBackend)
        backend.main, backend.win32gui, backend.sessions = Mock(), Mock(), Mock()
        backend.main.exists.return_value = True
        backend.main.is_minimized.return_value = False
        backend.main_handle = 100
        backend.main.handle = 100
        backend.win32gui.IsWindow.return_value = True
        backend.win32gui.IsWindowVisible.return_value = True
        backend.win32gui.IsIconic.return_value = False
        backend.scan_stop = Event()
        return backend

    def test_targeted_scan_does_not_require_foreground(self):
        backend = self.backend()
        backend.main.set_focus.side_effect = AssertionError("Read-only scan must not steal focus")
        backend.win32gui.GetForegroundWindow.side_effect = AssertionError("Read-only scan must not require foreground")
        with patch('wechat_backend.scan_pages', return_value={}):
            self.assertEqual(backend._scan(Event()), {})

    def test_wheel_fallback_waits_before_scrolling(self):
        backend = self.backend()
        backend.sessions.wrapper_object.side_effect = RuntimeError("No ScrollPattern")
        backend._require_focus = Mock(side_effect=FocusUnavailable("wait"))
        with self.assertRaises(FocusUnavailable):
            backend._down()
        backend.sessions.wheel_mouse_input.assert_not_called()

    def test_scrollpattern_does_not_need_foreground(self):
        backend = self.backend()
        scroll = backend.sessions.wrapper_object.return_value.iface_scroll
        scroll.CurrentVerticallyScrollable = True
        scroll.CurrentVerticalScrollPercent = 0
        backend._require_focus = Mock(side_effect=AssertionError("No input is required"))
        self.assertTrue(backend._down())
        backend._require_focus.assert_not_called()


class PendingTests(unittest.TestCase):
    def chat(self):
        chat = Mock()
        chat.is_incoming.return_value = True
        chat.send.return_value = True
        return chat

    def test_focus_pause_preserves_current_and_remaining_friend_events(self):
        a, b, backend = self.chat(), self.chat(), Mock()
        a.is_incoming.side_effect = [FocusUnavailable("wait"), True]
        events = [("甲", a, Message((1,), "text", "你好")), ("乙", b, Message((2,), "text", "你好"))]
        backend.poll.side_effect = lambda stop: iter(events)
        session = AllFriendsSession(Settings(preview_only=False), lambda _: None)
        stop = Event()
        with self.assertRaises(FocusUnavailable):
            session.step(backend, stop)
        a.send.assert_not_called()
        session.step(backend, stop)
        a.send.assert_called_once()
        b.send.assert_called_once()
        backend.poll.assert_called_once()
        self.assertIsNone(session.pending)

    def test_focus_denial_before_selection_keeps_conversation_queued(self):
        backend = AllFriendsBackend.__new__(AllFriendsBackend)
        stop = Event()
        old = SessionMark("session_item_甲", "甲", "舊", 0)
        new = SessionMark("session_item_甲", "甲", "新", 1)
        backend.current, backend.tracker = None, None
        backend.changes = SessionChanges({old.key: old})
        backend._scan = Mock(return_value={new.key: new})
        backend.Tools = Mock()
        name = [""]
        backend._current_name = lambda: name[0]
        chat = self.chat()
        chat.contact = "甲"
        chat.snapshot.return_value = [Message((1,), "text", "你好")]
        backend._attach = lambda who: chat if who == "甲" else None
        selected = [0]
        def select(mark, event):
            selected[0] += 1
            if selected[0] == 1:
                raise FocusUnavailable("wait")
            name[0] = "甲"
        backend._select_session = select
        with self.assertRaises(FocusUnavailable):
            list(backend.poll(stop))
        self.assertIn(new.key, backend.pending_marks)
        self.assertEqual(len(list(backend.poll(stop))), 1)
        self.assertEqual(backend.pending_marks, {})

    def test_pause_after_selection_before_activation_does_not_drop_message(self):
        backend = AllFriendsBackend.__new__(AllFriendsBackend)
        stop = Event()
        mark = SessionMark("session_item_甲", "甲", "新", 1)
        backend.current, backend.tracker = None, None
        backend.changes = SessionChanges({})
        backend._scan = Mock(return_value={mark.key: mark})
        backend.Tools = Mock()
        backend.Tools.activate_chatList.side_effect = [FocusUnavailable("wait"), None]
        name = [""]
        backend._current_name = lambda: name[0]
        chat = self.chat()
        chat.contact = "甲"
        chat.snapshot.return_value = [Message((1,), "text", "你好")]
        backend._attach = lambda who: chat if who == "甲" else None
        backend._select_session = lambda mark, event: name.__setitem__(0, "甲")
        with self.assertRaises(FocusUnavailable):
            list(backend.poll(stop))
        self.assertIsNone(backend.tracker)
        self.assertEqual(len(list(backend.poll(stop))), 1)
        self.assertEqual(backend.pending_marks, {})


if __name__ == '__main__':
    unittest.main()
