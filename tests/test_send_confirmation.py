import unittest
from threading import Event
from unittest.mock import Mock

from reply_core import Message, TailTracker
from send_confirmation import SendUnconfirmed, confirm_sent


def message(key, text='回覆', kind='text'):
    return Message((key,), kind, text)


class ConfirmationTests(unittest.TestCase):
    def setUp(self):
        self.before = [message(1, '原訊息')]
        self.tracker = TailTracker()
        self.tracker.update(self.before)

    def confirm(self, messages, draft, stop=None, checks=3):
        return confirm_sent(messages, draft, self.tracker, '回覆', stop or Event(), checks=checks, interval=0)

    def test_new_reply_and_empty_editor_confirm(self):
        self.assertTrue(self.confirm(lambda: self.before + [message(2)], lambda: ''))

    def test_draft_remaining_is_reported_without_false_success(self):
        with self.assertRaisesRegex(SendUnconfirmed, '仍留在輸入框'):
            self.confirm(lambda: self.before, lambda: '回覆')

    def test_empty_editor_alone_is_not_confirmation(self):
        with self.assertRaisesRegex(SendUnconfirmed, '輸入框已清空'):
            self.confirm(lambda: self.before, lambda: '')

    def test_existing_identical_reply_is_not_confirmation(self):
        self.before = [message(1)]
        self.tracker = TailTracker()
        self.tracker.update(self.before)
        with self.assertRaises(SendUnconfirmed):
            self.confirm(lambda: self.before, lambda: '')

    def test_different_new_message_is_not_confirmation(self):
        with self.assertRaises(SendUnconfirmed):
            self.confirm(lambda: self.before + [message(2, '別的訊息')], lambda: '')

    def test_rebuilt_history_with_identical_text_is_not_confirmation(self):
        with self.assertRaises(SendUnconfirmed):
            self.confirm(lambda: [message(100)], lambda: '')

    def test_reply_can_appear_before_draft_clears(self):
        read_draft = Mock(side_effect=['回覆', ''])
        self.assertTrue(self.confirm(lambda: self.before + [message(2)], read_draft))

    def test_draft_can_clear_before_message_appears(self):
        read_messages = Mock(side_effect=[self.before, self.before + [message(2)]])
        self.assertTrue(self.confirm(read_messages, lambda: ''))

    def test_reply_with_persistent_draft_is_uncertain(self):
        with self.assertRaisesRegex(SendUnconfirmed, '輸入框仍有內容'):
            self.confirm(lambda: self.before + [message(2)], lambda: '回覆')

    def test_non_text_item_with_same_caption_is_not_confirmation(self):
        with self.assertRaises(SendUnconfirmed):
            self.confirm(lambda: self.before + [message(2, kind='other')], lambda: '')

    def test_stopped_confirmation_does_not_read_or_claim_success(self):
        stop, read = Event(), Mock()
        stop.set()
        self.assertFalse(self.confirm(read, lambda: '', stop))
        read.assert_not_called()

    def test_initially_empty_history_can_confirm_first_message(self):
        self.tracker = TailTracker()
        self.tracker.update([])
        self.assertTrue(self.confirm(lambda: [message(1)], lambda: ''))


if __name__ == '__main__':
    unittest.main()
