"""Voice detection and plain-text replies; no recording, playback or ASR."""
import json
import tempfile
import unittest
from pathlib import Path
from threading import Event
from unittest.mock import Mock

from background_backend import BackgroundBackend, PopupSender
from local_inbox import InboxEvent, LocalInbox
from reply_core import AllFriendsSession, Message, PREFIX, ReplySession, Rule, Settings
from send_confirmation import SendUnconfirmed
from wechat_backend import WeChatBackend
from wechat_ui import message_kind


def voice_row(number=2, sender="alice", content='<voicemsg voicelength="3000" />'):
    return dict(local_id=number, sort_seq=number, shard="message_0", create_time=1001,
                type="语音", sender_username=sender, content=content)


class VoiceSettingsTests(unittest.TestCase):
    def test_voice_enabled_by_default(self):
        self.assertTrue(Settings().detect_voice)

    def test_existing_config_defaults_to_voice_enabled(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "config.json"
            path.write_text(json.dumps({"preview_only": False, "rules": []}), encoding="utf-8")
            settings = Settings.load(path)
            self.assertTrue(settings.detect_voice)
            self.assertFalse(settings.preview_only)

    def test_explicit_disabled_setting_roundtrips(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "config.json"
            settings = Settings(detect_voice=False)
            settings.save(path)
            self.assertEqual(Settings.load(path), settings)

    def test_only_boolean_voice_setting_is_accepted(self):
        for value in ["true", 1, None]:
            with self.subTest(value=value), self.assertRaises(ValueError):
                Settings(detect_voice=value).validate(require_contact=False)


class VoiceReplyTests(unittest.TestCase):
    def setUp(self):
        self.settings = Settings(contact="甲", preview_only=False, default_reply="已收到，稍後回覆。",
                                 rules=[Rule(["緊急", "voicemsg"], "文字關鍵字回覆")])
        self.logs, self.now, self.stop = [], 0, Event()
        self.chat = Mock()
        self.chat.is_incoming.return_value = True
        self.chat.send.return_value = True
        self.session = ReplySession(self.settings, self.logs.append, clock=lambda: self.now)
        self.voice = Message((2,), "voice", "")

    def handle(self, message=None):
        self.session.handle_message(self.chat, message or self.voice, self.stop)

    def test_incoming_voice_with_no_transcript_uses_default_reply(self):
        self.handle()
        self.chat.send.assert_called_once_with(PREFIX + self.settings.default_reply, self.stop)
        self.assertTrue(any("偵測到" in line and "語音" in line for line in self.logs))

    def test_voice_xml_and_transcription_are_not_keyword_input(self):
        self.handle(Message((2,), "voice", '<voicemsg content="緊急" />'))
        self.chat.send.assert_called_once_with(PREFIX + self.settings.default_reply, self.stop)

    def test_preview_detects_voice_without_sending(self):
        self.settings.preview_only = True
        self.handle()
        self.chat.send.assert_not_called()
        self.assertTrue(any("預覽回覆" in line for line in self.logs))

    def test_voice_can_be_disabled(self):
        self.settings.detect_voice = False
        self.handle()
        self.chat.is_incoming.assert_not_called()
        self.chat.send.assert_not_called()

    def test_own_voice_is_ignored(self):
        self.chat.is_incoming.return_value = False
        self.handle()
        self.chat.send.assert_not_called()
        self.assertEqual(self.logs, [])

    def test_blank_default_reply_detects_voice_and_skips_sending(self):
        self.settings.default_reply = "  "
        self.handle()
        self.chat.send.assert_not_called()
        self.assertIsNone(self.session.last_reply)

    def test_text_then_voice_share_one_cooldown(self):
        self.handle(Message((1,), "text", "緊急"))
        self.now = 5
        self.handle()
        self.chat.send.assert_called_once()
        self.assertTrue(any("語音" in line and "回覆間隔" in line for line in self.logs))

    def test_voice_then_text_share_one_cooldown(self):
        self.handle()
        self.now = 5
        self.handle(Message((3,), "text", "緊急"))
        self.chat.send.assert_called_once()

    def test_another_friend_voice_has_independent_cooldown(self):
        a, b = Mock(conversation_id="alice"), Mock(conversation_id="bob")
        for chat in [a, b]:
            chat.is_incoming.return_value = chat.send.return_value = True
        backend = Mock()
        backend.poll.return_value = iter([("甲", a, self.voice), ("乙", b, self.voice)])
        AllFriendsSession(self.settings, self.logs.append).step(backend, self.stop)
        a.send.assert_called_once()
        b.send.assert_called_once()

    def test_two_new_voices_after_interval_both_reply(self):
        self.handle()
        self.now = 31
        self.handle(Message((3,), "voice", ""))
        self.assertEqual(self.chat.send.call_count, 2)

    def test_unsupported_call_message_is_not_a_voice_message(self):
        self.handle(Message((4,), "other", "语音通话 已结束"))
        self.chat.send.assert_not_called()

    def test_stop_after_sender_detection_blocks_voice_reply(self):
        self.chat.is_incoming.side_effect = lambda _: (self.stop.set() or True)
        self.handle()
        self.chat.send.assert_not_called()

    def test_voice_send_failure_does_not_log_success_or_advance_cooldown(self):
        self.chat.send.side_effect = SendUnconfirmed("草稿仍在")
        with self.assertRaises(SendUnconfirmed):
            self.handle()
        self.chat.send.assert_called_once()
        self.assertIsNone(self.session.last_reply)
        self.assertFalse(any("已確認回覆" in line for line in self.logs))


class VoiceInboxTests(unittest.TestCase):
    def setUp(self):
        self.inbox = LocalInbox.__new__(LocalInbox)
        self.inbox.stop = Event()
        self.inbox.started_at = 1000
        self.inbox.names = {"alice": "甲"}
        self.inbox._users = Mock(return_value=["alice"])
        self.inbox.previous = {"alice": ("message_0", 1, 1)}
        self.inbox.db = Mock()
        self.row = voice_row()
        self.inbox.db.get_messages.side_effect = lambda *a, **k: [self.row]

    def test_database_voice_is_typed_without_exposing_raw_xml(self):
        message = InboxEvent("alice", "甲", self.row).message()
        self.assertEqual(message.kind, "voice")
        self.assertEqual(message.text, "[語音訊息]")
        self.assertNotIn("voicemsg", message.text)

    def test_call_and_unknown_types_remain_other(self):
        for kind in ["音视频通话", "视频", "语音通话", "unknown"]:
            row = dict(self.row, type=kind)
            self.assertEqual(InboxEvent("alice", "甲", row).message().kind, "other")

    def test_new_voice_is_detected_once(self):
        self.assertEqual(len(self.inbox.poll()), 1)
        self.assertEqual(self.inbox.poll(), [])

    def test_existing_voice_baseline_is_not_replied_to(self):
        self.inbox.previous["alice"] = self.inbox._identity(self.row)
        self.assertEqual(self.inbox.poll(), [])

    def test_own_voice_is_not_yielded(self):
        self.row = voice_row(sender="self")
        self.assertEqual(self.inbox.poll(), [])

    def test_same_payload_different_voice_id_is_new(self):
        self.inbox.poll()
        self.row = voice_row(3)
        self.assertEqual(len(self.inbox.poll()), 1)

    def test_voice_metadata_update_is_not_a_second_message(self):
        event = self.inbox.poll()[0]
        self.row = dict(self.row, content='<voicemsg voicelength="3000" status="downloaded" />')
        self.assertTrue(self.inbox.still_current(event))
        self.assertEqual(self.inbox.poll(), [])

    def test_new_message_or_changed_sender_invalidates_pending_voice(self):
        event = self.inbox.poll()[0]
        self.row = voice_row(3)
        self.assertFalse(self.inbox.still_current(event))
        self.row = voice_row(sender="self")
        self.assertFalse(self.inbox.still_current(event))

    def test_changed_type_is_not_accepted_as_same_voice(self):
        event = self.inbox.poll()[0]
        self.row = dict(self.row, type="文本")
        self.assertFalse(self.inbox.still_current(event))


class VoicePopupTests(unittest.TestCase):
    def setUp(self):
        self.sender = PopupSender.__new__(PopupSender)
        self.sender.backend = self.backend = Mock()
        self.chat = self.backend._attach.return_value
        self.chat.snapshot.return_value = [Message((1,), "voice", '语音3"秒')]
        self.chat.is_incoming.return_value = True
        self.chat.send.return_value = True
        self.chat.editor.window_text.return_value = ""
        self.event = InboxEvent("alice", "甲", voice_row())
        self.validate = Mock(return_value=True)

    def test_voice_label_and_database_xml_need_not_match(self):
        self.assertTrue(self.sender.send(self.event, "reply", Event(), self.validate))
        self.chat.send.assert_called_once()
        self.validate.assert_called_once_with(self.event)

    def test_new_visible_text_or_image_suppresses_pending_voice(self):
        for kind in ["text", "other"]:
            with self.subTest(kind=kind):
                self.chat.snapshot.return_value = [Message((2,), kind, "new")]
                self.assertFalse(self.sender.send(self.event, "reply", Event(), self.validate))
        self.chat.send.assert_not_called()

    def test_database_change_after_popup_blocks_sending(self):
        self.validate.return_value = False
        self.assertFalse(self.sender.send(self.event, "reply", Event(), self.validate))
        self.chat.send.assert_not_called()

    def test_visible_own_voice_blocks_sending(self):
        self.chat.is_incoming.return_value = False
        self.assertFalse(self.sender.send(self.event, "reply", Event(), self.validate))
        self.chat.send.assert_not_called()

    def test_preview_and_disabled_voice_never_create_popup_sender(self):
        for preview, enabled, default in [(True, True, "收到"), (False, False, "收到"), (False, True, "")]:
            with self.subTest(preview=preview, enabled=enabled, default=default):
                inbox, factory, stop = Mock(), Mock(), Event()
                inbox.poll.return_value = [self.event]
                backend = BackgroundBackend(stop, inbox_factory=Mock(return_value=inbox),
                                            sender_factory=factory, minimizer=Mock())
                AllFriendsSession(Settings(preview_only=preview, detect_voice=enabled, default_reply=default),
                                  lambda _: None).step(backend, stop)
                factory.assert_not_called()


class VoiceControlTests(unittest.TestCase):
    def test_accessible_voice_names_are_recognized(self):
        for text in ['语音3"秒', '語音12"秒 已轉文字', 'Audio3"sec', '[语音]', '[Voice] 3 sec', 'Voice 3 seconds']:
            with self.subTest(text=text):
                self.assertEqual(message_kind("mmui::ChatBubbleItemView", text), "voice")

    def test_text_mentions_of_voice_remain_text(self):
        self.assertEqual(message_kind("mmui::ChatTextItemView", '[语音]'), "text")

    def test_calls_images_and_foreign_controls_are_not_voice(self):
        for cls, text in [("mmui::ChatBubbleItemView", "语音通话 3秒"),
                          ("mmui::ChatBubbleItemView", "語音 通話 3秒"),
                          ("mmui::ChatBubbleItemView", "Voice Call 3 sec"),
                          ("mmui::ChatBubbleItemView", "Audio123.wav"),
                          ("mmui::ChatBubbleItemView", "Voice report.pdf"),
                          ("mmui::ChatBubbleReferItemView", "Image"),
                          ("Button", '语音3"秒')]:
            with self.subTest(cls=cls, text=text):
                self.assertEqual(message_kind(cls, text), "other")

    def test_snapshot_preserves_voice_control_without_playback(self):
        backend = WeChatBackend.__new__(WeChatBackend)
        backend.check_identity = Mock()
        backend.chat_list = Mock()
        item = Mock()
        item.class_name.return_value = "mmui::ChatBubbleItemView"
        item.window_text.return_value = '語音3"秒'
        item.element_info.runtime_id = [1, 2]
        backend.chat_list.children.return_value = [item]
        messages = backend.snapshot()
        self.assertEqual(messages[0].kind, "voice")
        self.assertIs(messages[0].native, item)
        item.click_input.assert_not_called()
        item.invoke.assert_not_called()


if __name__ == "__main__":
    unittest.main()
