import re
import unittest
from unittest.mock import Mock

from wechat_ui import CURRENT_NAME, EDITOR, GROUP_COUNT, MESSAGE_LIST, NAVIGATION, PRIVATE_CALL, SESSION_LIST, TICKLE, VIDEO_CALL, UiTools, ensure_session_list, has_private_call_controls, selectors


class NavigationTests(unittest.TestCase):
    def setUp(self):
        self.main, self.sessions, self.toolbar = Mock(), Mock(), Mock()
        def find(**selector):
            if selector == SESSION_LIST:
                return self.sessions
            if selector == NAVIGATION:
                return self.toolbar
            raise AssertionError(f"Unexpected language-dependent selector: {selector}")
        self.main.child_window.side_effect = find

    def test_visible_session_list_does_not_click_a_language_named_button(self):
        self.sessions.exists.return_value = True
        self.sessions.is_visible.return_value = True
        self.assertIs(ensure_session_list(self.main), self.sessions)
        self.toolbar.descendants.assert_not_called()
        self.main.child_window.assert_called_once_with(**SESSION_LIST)

    def test_mixed_language_nav_button_regression(self):
        self.sessions.exists.side_effect = [False, True]
        self.sessions.is_visible.return_value = True
        self.toolbar.exists.return_value = True
        contacts, chats = Mock(), Mock()
        contacts.window_text.return_value = "通讯录"
        chats.window_text.return_value = "WeChat"
        self.toolbar.descendants.return_value = [chats, contacts]
        self.assertIs(ensure_session_list(self.main), self.sessions)
        chats.click_input.assert_called_once()
        contacts.click_input.assert_not_called()

    def test_navigation_labels_supported(self):
        for label in ["微信", "WeChat", "Weixin", "Chats"]:
            with self.subTest(label=label):
                self.sessions.exists.side_effect = [False, True]
                self.sessions.is_visible.return_value = True
                self.toolbar.exists.return_value = True
                button = Mock()
                button.window_text.return_value = label
                self.toolbar.descendants.return_value = [button]
                ensure_session_list(self.main)
                button.click_input.assert_called_once()

    def test_ambiguous_navigation_stops(self):
        self.sessions.exists.return_value = False
        self.toolbar.exists.return_value = True
        first, second = Mock(), Mock()
        first.window_text.return_value = second.window_text.return_value = "WeChat"
        self.toolbar.descendants.return_value = [first, second]
        with self.assertRaisesRegex(RuntimeError, "唯一"):
            ensure_session_list(self.main)
        first.click_input.assert_not_called()
        second.click_input.assert_not_called()

    def test_missing_toolbar_is_explicit(self):
        self.sessions.exists.return_value = False
        self.toolbar.exists.return_value = False
        with self.assertRaisesRegex(RuntimeError, "導覽列"):
            ensure_session_list(self.main)


class SelectorTests(unittest.TestCase):
    def test_chat_lists_editor_and_labels_use_ids(self):
        for selector in [SESSION_LIST, MESSAGE_LIST, EDITOR, CURRENT_NAME, GROUP_COUNT]:
            self.assertIn("auto_id", selector)
            self.assertNotIn("title", selector)

    def test_video_call_matches_all_supported_languages(self):
        buttons, *_ = selectors()
        for label in ["视频聊天", "视频通话", "視訊通話", "Video Call", "Video call", "Video Chat"]:
            self.assertIsNotNone(re.fullmatch(buttons.VideoCallButton["title_re"], label))

    def test_411513_person_chat_with_voice_button_but_no_video_is_supported(self):
        window, voice, video = Mock(), Mock(), Mock()
        window.child_window.side_effect = lambda **selector: voice if selector == PRIVATE_CALL else video
        voice.exists.return_value = voice.is_visible.return_value = True
        video.exists.return_value = False
        self.assertTrue(has_private_call_controls(window))
        voice.invoke.assert_not_called()
        video.invoke.assert_not_called()

    def test_legacy_video_only_person_chat_is_supported(self):
        window, voice, video = Mock(), Mock(), Mock()
        window.child_window.side_effect = lambda **selector: voice if selector == PRIVATE_CALL else video
        voice.exists.return_value = False
        video.exists.return_value = video.is_visible.return_value = True
        self.assertTrue(has_private_call_controls(window))

    def test_hidden_call_controls_do_not_confirm_person_chat(self):
        window = Mock()
        window.child_window.return_value.exists.return_value = True
        window.child_window.return_value.is_visible.return_value = False
        self.assertFalse(has_private_call_controls(window))

    def test_no_call_controls_does_not_confirm_person_chat(self):
        window = Mock()
        window.child_window.return_value.exists.return_value = False
        self.assertFalse(has_private_call_controls(window))

    def test_context_menu_matches_all_supported_languages(self):
        for label in ["拍一拍", "Tickle", "Nudge"]:
            self.assertIsNotNone(re.fullmatch(TICKLE["title_re"], label))

    def test_group_detector_uses_stable_id(self):
        window = Mock()
        window.child_window.return_value.exists.return_value = True
        self.assertTrue(UiTools(Mock()).is_group_chat(window))
        window.child_window.assert_called_once_with(**GROUP_COUNT)

    def test_sender_detection_closes_menu_without_invoking_it(self):
        window, item, editor = Mock(), Mock(), Mock()
        menu = window.child_window.return_value
        menu.exists.return_value = True
        self.assertFalse(UiTools(Mock()).is_my_bubble(window, item, editor))
        item.right_click_input.assert_called_once_with(coords=(40, 20))
        editor.click_input.assert_called_once()
        menu.invoke.assert_not_called()

    def test_sender_detection_closes_menu_on_error(self):
        window, item, editor = Mock(), Mock(), Mock()
        window.child_window.return_value.exists.side_effect = RuntimeError("unavailable")
        with self.assertRaises(RuntimeError):
            UiTools(Mock()).is_my_bubble(window, item, editor)
        editor.click_input.assert_called_once()


if __name__ == "__main__":
    unittest.main()
