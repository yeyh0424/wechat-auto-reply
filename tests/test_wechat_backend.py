"""Adapter regressions using fake UI objects, with no desktop operations."""
import unittest
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

from reply_core import Message
from send_confirmation import SendUnconfirmed
from ui_recovery import AutomationPaused, WindowUnavailable
from wechat_backend import WeChatBackend


class BackendTests(unittest.TestCase):
    def setUp(self):
        self.backend = WeChatBackend.__new__(WeChatBackend)
        self.backend.contact = "測試好友"
        self.backend.dialog = Mock()
        self.backend.dialog.exists.return_value = True
        self.backend.dialog.window_text.return_value = "測試好友"
        self.backend.dialog.handle = 100
        self.backend.dialog.is_minimized.return_value = False
        self.backend.Texts = SimpleNamespace(GroupLabelText={"auto_id": "group_label"})
        self.backend.dialog.child_window.return_value.exists.return_value = False
        self.backend.win32gui = Mock()
        self.backend.win32gui.IsWindow.return_value = True
        self.backend.win32gui.IsWindowVisible.return_value = True
        self.backend.win32gui.IsIconic.return_value = False
        self.backend.win32gui.GetForegroundWindow.return_value = 100
        self.backend.win32gui.WindowFromPoint.return_value = 100
        self.backend.win32gui.GetAncestor.return_value = 100
        self.backend.Tools = Mock()
        self.backend.editor = Mock()
        self.state = {'draft':'', 'messages':[Message((1,), 'text', '你好')]}
        self.backend.editor.window_text.side_effect = lambda: self.state['draft']
        self.backend.editor.set_text.side_effect = lambda text: self.state.update(draft=text)
        self.backend.snapshot = Mock(side_effect=lambda: list(self.state['messages']))
        self.backend.editor.rectangle.return_value = SimpleNamespace(top=500)
        self.backend.chat_list = Mock()
        self.backend.chat_list.rectangle.return_value = SimpleNamespace(top=50, bottom=500)
        self.button = Mock()
        self.button.window_text.return_value = "傳送"
        self.button.is_visible.return_value = True
        self.button.is_enabled.return_value = True
        self.button.rectangle.return_value = SimpleNamespace(left=50, top=600, right=150, bottom=640)
        self.backend.dialog.rectangle.return_value = SimpleNamespace(left=0, top=0, right=300, bottom=700)
        def submit(**kwargs):
            self.state['messages'].append(Message((2,), 'text', self.state['draft']))
            self.state['draft'] = ''
        self.button.click_input.side_effect = submit
        self.backend.dialog.descendants.return_value = [self.button]

    def test_installed_sender_api_gets_three_arguments(self):
        item = Mock()
        item.rectangle.return_value = SimpleNamespace(top=100, bottom=200)
        self.backend.Tools.is_my_bubble.return_value = False
        self.assertTrue(self.backend.is_incoming(Message((1,), "text", "你好", item)))
        self.backend.Tools.is_my_bubble.assert_called_once_with(
            self.backend.dialog, item, self.backend.editor
        )

    def test_draft_is_preserved(self):
        self.state['draft'] = "未傳送的草稿"
        with self.assertRaisesRegex(RuntimeError, "草稿"):
            self.backend.send("回覆", Event())
        self.backend.editor.set_text.assert_not_called()
        self.button.invoke.assert_not_called()
        self.button.click_input.assert_not_called()

    def test_foreground_change_stops_sending(self):
        self.backend.win32gui.GetForegroundWindow.return_value = 200
        self.backend.win32gui.GetAncestor.return_value = 200
        with self.assertRaises(RuntimeError):
            self.backend.send("回覆", Event())
        self.button.invoke.assert_not_called()

    def test_duplicate_send_buttons_stop(self):
        self.backend.dialog.descendants.return_value = [self.button, self.button]
        with self.assertRaisesRegex(RuntimeError, "唯一"):
            self.backend.send("回覆", Event())
        self.backend.editor.set_text.assert_not_called()

    def test_renamed_window_stops(self):
        self.backend.dialog.window_text.return_value = "其他人"
        with self.assertRaisesRegex(RuntimeError, "名稱"):
            self.backend.send("回覆", Event())
        self.button.invoke.assert_not_called()

    def test_send_clicks_only_its_dialog_button_and_confirms_new_message(self):
        self.assertTrue(self.backend.send("回覆", Event()))
        self.backend.editor.set_text.assert_called_once_with("回覆")
        self.button.click_input.assert_called_once_with(coords=(100, 620), absolute=True)
        self.button.invoke.assert_not_called()

    def test_stop_during_input_leaves_a_draft(self):
        stop = Event()
        self.backend.editor.set_text.side_effect = lambda _: stop.set()
        self.assertFalse(self.backend.send("回覆", stop))
        self.button.invoke.assert_not_called()

    def test_stale_error_during_send_is_not_retried(self):
        self.button.click_input.side_effect = OSError(-2147220991, "stale UI")
        with self.assertRaises(OSError):
            self.backend.send("回覆", Event())
        self.button.click_input.assert_called_once()
        self.button.invoke.assert_not_called()

    def test_native_minimize_restores_before_reading(self):
        self.backend.win32gui.IsIconic.side_effect = [True, False]
        self.backend.chat_list.children.return_value = []
        self.assertEqual(WeChatBackend.snapshot(self.backend), [])
        self.backend.win32gui.ShowWindow.assert_called_once_with(100, 9)

    def test_minimize_after_input_is_fatal_and_never_retried(self):
        self.backend.editor.set_text.side_effect = lambda _: setattr(self.backend.win32gui.IsIconic, 'return_value', True)
        with self.assertRaisesRegex(RuntimeError, "草稿") as failure:
            self.backend.send("回覆", Event())
        self.assertNotIsInstance(failure.exception, AutomationPaused)
        self.backend.editor.set_text.assert_called_once()
        self.button.invoke.assert_not_called()

    def test_unavailable_after_input_is_fatal(self):
        self.backend.check_identity = Mock(side_effect=[None, WindowUnavailable("loading")])
        with self.assertRaisesRegex(RuntimeError, "草稿") as failure:
            self.backend.send("回覆", Event())
        self.assertNotIsInstance(failure.exception, AutomationPaused)
        self.button.invoke.assert_not_called()

    def test_partly_hidden_message_stops_sender_detection(self):
        item = Mock()
        item.rectangle.return_value = SimpleNamespace(top=20, bottom=200)
        with self.assertRaisesRegex(RuntimeError, "完整顯示"):
            self.backend.is_incoming(Message((1,), "text", "你好", item))
        self.backend.Tools.is_my_bubble.assert_not_called()

    def test_invoke_can_be_a_noop_and_is_never_used(self):
        self.button.invoke.side_effect = AssertionError('Invoke must never be used')
        self.assertTrue(self.backend.send('回覆', Event()))
        self.button.click_input.assert_called_once()

    def test_obscured_send_point_preserves_draft_and_does_not_click(self):
        self.backend.win32gui.WindowFromPoint.return_value = 999
        self.backend.win32gui.GetAncestor.return_value = 999
        with self.assertRaisesRegex(RuntimeError, '遮擋'):
            self.backend.send('回覆', Event())
        self.assertEqual(self.state['draft'], '回覆')
        self.button.click_input.assert_not_called()

    def test_disabled_send_button_preserves_draft(self):
        self.button.is_enabled.return_value = False
        with self.assertRaisesRegex(RuntimeError, '不可用'):
            self.backend.send('回覆', Event())
        self.assertEqual(self.state['draft'], '回覆')
        self.button.click_input.assert_not_called()

    def test_send_confirmation_failure_never_retries_click(self):
        from unittest.mock import patch
        self.button.click_input.side_effect = None  # Like the reported no-op.
        with patch('wechat_backend.confirm_sent', side_effect=SendUnconfirmed('draft remains')):
            with self.assertRaises(SendUnconfirmed):
                self.backend.send('回覆', Event())
        self.button.click_input.assert_called_once()
        self.button.invoke.assert_not_called()
        self.assertEqual(self.state['draft'], '回覆')

    def test_stop_after_click_does_not_claim_confirmation_or_retry(self):
        stop = Event()
        self.button.click_input.side_effect = lambda **kwargs: stop.set()
        self.assertFalse(self.backend.send('回覆', stop))
        self.button.click_input.assert_called_once()

    def test_chat_change_immediately_before_click_prevents_submission(self):
        def phase(name):
            if name == '點擊微信傳送按鈕':
                self.backend.dialog.window_text.return_value = '其他好友'
        self.backend.phase_callback = phase
        with self.assertRaisesRegex(RuntimeError, '名稱'):
            self.backend.send('回覆', Event())
        self.button.click_input.assert_not_called()

    def test_manual_draft_change_immediately_before_click_is_preserved(self):
        def phase(name):
            if name == '點擊微信傳送按鈕':
                self.state['draft'] = '手動修改'
        self.backend.phase_callback = phase
        with self.assertRaisesRegex(RuntimeError, '草稿'):
            self.backend.send('回覆', Event())
        self.assertEqual(self.state['draft'], '手動修改')
        self.button.click_input.assert_not_called()


if __name__ == "__main__":
    unittest.main()
