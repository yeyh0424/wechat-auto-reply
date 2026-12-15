import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from wechat_backend import AllFriendsBackend
from wechat_ui import SESSION_LIST, SessionRowUnavailable, unique_session_row, visible_session_rows


def rectangle(top, bottom, left=0, right=300):
    return SimpleNamespace(top=top, bottom=bottom, left=left, right=right)


def row(key, top, bottom, runtime):
    item = Mock()
    item.automation_id.return_value = "session_item_" + key
    item.rectangle.return_value = rectangle(top, bottom)
    item.element_info.runtime_id = runtime
    item.window_text.return_value = key + "\n訊息預覽\n12:00"
    return item


class SessionRowsTests(unittest.TestCase):
    def setUp(self):
        self.sessions = Mock()
        self.sessions.rectangle.return_value = rectangle(10, 300)

    def test_overlapping_rebuilt_wrappers_are_one_row(self):
        old, new = row("甲", 20, 70, (1,)), row("甲", 21, 71, (2,))
        self.sessions.children.return_value = [old, new]
        groups = visible_session_rows(self.sessions)
        self.assertEqual(groups["session_item_甲"], [new])
        self.assertIs(unique_session_row(self.sessions, "session_item_甲"), new)

    def test_distinct_same_named_rows_remain_ambiguous(self):
        first, second = row("甲", 20, 70, (1,)), row("甲", 100, 150, (2,))
        self.sessions.children.return_value = [first, second]
        self.assertEqual(len(visible_session_rows(self.sessions)["session_item_甲"]), 2)
        with self.assertRaises(SessionRowUnavailable):
            unique_session_row(self.sessions, "session_item_甲")
        first.click_input.assert_not_called()
        second.click_input.assert_not_called()

    def test_invisible_and_empty_rectangles_are_excluded(self):
        hidden, empty, visible = row("甲", 400, 450, (1,)), row("乙", 50, 50, (2,)), row("丙", 20, 70, (3,))
        self.sessions.children.return_value = [hidden, empty, visible]
        self.assertEqual(list(visible_session_rows(self.sessions)), ["session_item_丙"])

    def test_page_reader_marks_ambiguity_without_raising(self):
        first, second, other = row("甲", 20, 70, (1,)), row("甲", 100, 150, (2,)), row("乙", 180, 230, (3,))
        self.sessions.children.return_value = [first, second, other]
        backend = AllFriendsBackend.__new__(AllFriendsBackend)
        backend.main = Mock()
        backend.main.child_window.return_value = self.sessions
        backend.session_selector, backend.not_care = SESSION_LIST, set()
        marks = {mark.name: mark for mark in backend._page_once()}
        self.assertTrue(marks["甲"].ambiguous)
        self.assertFalse(marks["乙"].ambiguous)


if __name__ == "__main__":
    unittest.main()
