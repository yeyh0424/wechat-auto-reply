"""Regressions for clipped rows, delayed headers and per-conversation failure."""
import unittest
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from reply_core import Message, TailTracker
from session_scan import SessionChanges, SessionMark
from ui_recovery import ReadCancelled
from wechat_backend import AllFriendsBackend
from wechat_ui import SESSION_LIST, SessionRowUnavailable, SessionSelectionFailed, session_click_point, wait_for_chat_name
from window_focus import FocusUnavailable


def rect(left=0, top=0, right=300, bottom=300):
    return SimpleNamespace(left=left, top=top, right=right, bottom=bottom)


class GeometryTests(unittest.TestCase):
    def point(self, viewport, row):
        sessions, item = Mock(), Mock()
        sessions.rectangle.return_value, item.rectangle.return_value = viewport, row
        return session_click_point(sessions, item)

    def test_bottom_clipped_row_default_center_is_outside_list(self):
        self.assertEqual(self.point(rect(), rect(top=280, bottom=380)), (150, 290))

    def test_top_clipped_row_clicks_visible_region(self):
        self.assertEqual(self.point(rect(), rect(top=-80, bottom=20)), (150, 10))

    def test_horizontal_clipping_and_negative_monitor_coordinates(self):
        self.assertEqual(self.point(rect(-200, 0, -100, 300), rect(-250, 20, -50, 120)), (-150, 70))

    def test_too_small_region_does_not_produce_a_click(self):
        with self.assertRaises(SessionSelectionFailed):
            self.point(rect(), rect(top=297, bottom=380))

    def test_offscreen_row_does_not_produce_a_click(self):
        with self.assertRaises(SessionSelectionFailed):
            self.point(rect(), rect(top=320, bottom=420))


class HeaderTests(unittest.TestCase):
    def test_header_can_take_longer_than_old_fifteen_checks(self):
        names = Mock(side_effect=['原會話'] * 20 + ['甲', '甲'])
        self.assertTrue(wait_for_chat_name(names, '甲', Event(), interval=0))

    def test_one_transient_match_is_not_confirmation(self):
        names = Mock(side_effect=['甲', '原會話', '甲'])
        self.assertFalse(wait_for_chat_name(names, '甲', Event(), checks=3, interval=0))

    def test_truncated_names_are_never_accepted(self):
        self.assertFalse(wait_for_chat_name(lambda: '長名字…', '長名字完整備註', Event(), checks=2, interval=0))

    def test_different_whitespace_is_not_fuzzily_matched(self):
        self.assertFalse(wait_for_chat_name(lambda: '甲 乙', '甲乙', Event(), checks=2, interval=0))

    def test_stop_interrupts_confirmation(self):
        stop = Event()
        stop.set()
        read = Mock()
        with self.assertRaises(ReadCancelled):
            wait_for_chat_name(read, '甲', stop)
        read.assert_not_called()


class ActivationTests(unittest.TestCase):
    def setUp(self):
        self.backend = AllFriendsBackend.__new__(AllFriendsBackend)
        self.backend.main, self.sessions, self.row = Mock(), Mock(), Mock()
        self.backend.main.child_window.return_value = self.sessions
        self.backend.session_selector = SESSION_LIST
        self.backend._require_focus = Mock()
        self.sessions.rectangle.return_value = rect()
        self.row.rectangle.return_value = rect(top=280, bottom=380)
        self.row.automation_id.return_value = 'session_item_甲'
        self.sessions.children.return_value = [self.row]
        self.mark = SessionMark('session_item_甲', '甲', '新訊息', 1)

    def test_uia_selection_needs_no_mouse_click(self):
        self.backend._activate_session_row(self.mark)
        self.row.iface_selection_item.Select.assert_called_once()
        self.row.click_input.assert_not_called()

    def test_unavailable_pattern_uses_visible_intersection(self):
        self.row.iface_selection_item.Select.side_effect = RuntimeError('No pattern')
        self.backend._activate_session_row(self.mark)
        self.row.click_input.assert_called_once_with(coords=(150, 290), absolute=True)

    def test_second_attempt_uses_mouse_without_repeating_select(self):
        self.backend._activate_session_row(self.mark, prefer_pattern=False)
        self.row.iface_selection_item.Select.assert_not_called()
        self.row.click_input.assert_called_once_with(coords=(150, 290), absolute=True)

    def test_stale_pattern_does_not_click_stale_row(self):
        self.row.iface_selection_item.Select.side_effect = OSError(-2147220991, 'stale')
        with self.assertRaises(OSError):
            self.backend._activate_session_row(self.mark)
        self.row.click_input.assert_not_called()

    def test_denied_foreground_keeps_selection_resumable(self):
        self.backend._require_focus.side_effect = FocusUnavailable('wait')
        with self.assertRaises(FocusUnavailable):
            self.backend._activate_session_row(self.mark)
        self.row.iface_selection_item.Select.assert_not_called()
        self.row.click_input.assert_not_called()

    def test_fallback_reacquires_after_provider_updates_row(self):
        fresh = Mock()
        fresh.automation_id.return_value = self.mark.key
        fresh.rectangle.return_value = rect(top=200, bottom=280)
        self.row.iface_selection_item.Select.side_effect = RuntimeError('No pattern')
        self.sessions.children.side_effect = [[self.row], [fresh]]
        self.backend._activate_session_row(self.mark)
        self.row.click_input.assert_not_called()
        fresh.click_input.assert_called_once_with(coords=(150, 240), absolute=True)


class SelectionTests(unittest.TestCase):
    def setUp(self):
        self.backend = AllFriendsBackend.__new__(AllFriendsBackend)
        self.mark = SessionMark('session_item_甲', '甲', '新訊息', 1)
        self.backend._top = Mock()
        self.backend._page = Mock(return_value=[self.mark])
        self.backend._current_name = Mock(return_value='原會話')
        self.backend._activate_session_row = Mock()

    def test_failed_first_selection_can_recover_with_fresh_click(self):
        with patch('wechat_backend.wait_for_chat_name', side_effect=[False, True]):
            self.backend._select_session(self.mark, Event())
        self.assertEqual(self.backend._activate_session_row.call_args_list, [call(self.mark, True), call(self.mark, False)])

    def test_unconfirmed_chat_is_bounded_and_never_treated_as_ready(self):
        with patch('wechat_backend.wait_for_chat_name', return_value=False):
            with self.assertRaises(SessionSelectionFailed):
                self.backend._select_session(self.mark, Event())
        self.assertEqual(self.backend._activate_session_row.call_count, 2)

    def test_already_open_chat_does_not_need_click(self):
        self.backend._current_name.return_value = '甲'
        with patch('wechat_backend.wait_for_chat_name', return_value=True):
            self.backend._select_session(self.mark, Event())
        self.backend._activate_session_row.assert_not_called()

    def test_ambiguous_rows_are_not_selected(self):
        self.backend._page.return_value = [SessionMark('session_item_甲', '甲', '新', 1, ambiguous=True)]
        with self.assertRaises(SessionRowUnavailable):
            self.backend._select_session(self.mark, Event())
        self.backend._activate_session_row.assert_not_called()

    def test_disappeared_row_only_fails_this_conversation(self):
        self.backend._page.return_value = []
        self.backend._down = Mock(return_value=False)
        with self.assertRaises(SessionSelectionFailed):
            self.backend._select_session(self.mark, Event())
        self.backend._activate_session_row.assert_not_called()

    def test_failed_friend_does_not_stop_other_friends(self):
        backend = AllFriendsBackend.__new__(AllFriendsBackend)
        bad, good = self.mark, SessionMark('session_item_乙', '乙', '新訊息', 1)
        backend.current, backend.tracker = None, None
        backend.changes = SessionChanges({})
        backend._scan = Mock(return_value={bad.key:bad, good.key:good})
        backend.Tools, backend.report = Mock(), Mock()
        name = ['']
        backend._current_name = lambda: name[0]
        chat = Mock()
        chat.contact = '乙'
        chat.snapshot.return_value = [Message((1,), 'text', '你好')]
        backend._attach = lambda who: chat if who == '乙' else None
        def select(mark, stop):
            if mark == bad:
                raise SessionSelectionFailed('header not confirmed')
            name[0] = '乙'
        backend._select_session = select
        events = list(backend.poll(Event()))
        self.assertEqual([event[0] for event in events], ['乙'])
        self.assertEqual(backend.pending_marks, {})
        self.assertTrue(any('此筆訊息略過' in item.args[0] for item in backend.report.call_args_list))
        chat.send.assert_not_called()

    def test_row_disappearing_after_click_does_not_read_previous_chat(self):
        backend = AllFriendsBackend.__new__(AllFriendsBackend)
        name = ['原會話']
        old = Mock(contact='原會話')
        def snapshot():
            if name[0] != old.contact:
                raise RuntimeError('Old adapter points at another chat')
            return []
        old.snapshot.side_effect = snapshot
        backend.current, backend.tracker = old, TailTracker()
        backend.changes = SessionChanges({})
        backend._current_name = lambda: name[0]
        backend._attach = Mock(return_value=None)
        backend._scan = Mock(return_value={self.mark.key:self.mark})
        def select(mark, stop):
            name[0] = mark.name
            raise SessionRowUnavailable('Row rebuilt after click')
        backend._select_session = select
        self.assertEqual(list(backend.poll(Event())), [])
        self.assertIsNone(backend.current)
        self.assertIsNone(backend.tracker)
        self.assertEqual(list(backend.poll(Event())), [])
        old.send.assert_not_called()


if __name__ == '__main__':
    unittest.main()
