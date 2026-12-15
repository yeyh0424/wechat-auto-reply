"""Synthetic encrypted pages/WAL only; no access to real WeChat accounts."""
import hashlib
import hmac
import os
import struct
import tempfile
import unittest
from pathlib import Path
from threading import Event
from unittest.mock import Mock

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from local_inbox import InboxEvent, memory_only_reader
from reply_core import Message
from background_backend import PopupSender
from ui_recovery import ReadCancelled
from vendor_db import reader


def encrypted_page(key, salt, plain, number):
    iv = os.urandom(16)
    start = 16 if number == 1 else 0
    encrypt = Cipher(algorithms.AES(key), modes.CBC(iv)).encryptor()
    body = encrypt.update(plain[start:4016]) + encrypt.finalize()
    data = body + iv
    mac_key = reader._pbkdf2(key, bytes(b ^ 0x3A for b in salt), 2)
    mac = hmac.new(mac_key, data + struct.pack("<I", number), hashlib.sha512).digest()
    return (salt if number == 1 else b"") + data + mac


class EncryptedReaderTests(unittest.TestCase):
    def setUp(self):
        self.key, self.salt = os.urandom(32), os.urandom(16)
        self.stop = Event()
        self.db = memory_only_reader(reader, self.stop).__new__(memory_only_reader(reader, self.stop))
        self.plain = b"SQLite format 3\0" + os.urandom(4000) + b"\0" * 80

    def test_first_page_hmac_and_decryption_roundtrip(self):
        page = encrypted_page(self.key, self.salt, self.plain, 1)
        self.assertTrue(reader._verify_enc_key(self.key, page))
        self.assertEqual(reader._decrypt_page(self.key, page, 1), self.plain)
        damaged = bytearray(page)
        damaged[40] ^= 1
        self.assertFalse(reader._verify_enc_key(self.key, bytes(damaged)))

    def wal_fixture(self, folder, frames):
        base = Path(folder) / "message_0.db"
        base.write_bytes(self.salt + b"\0" * 4080)
        wal = base.with_name(base.name + "-wal")
        generation = b"GEN12345"
        header = bytearray(32)
        header[16:24] = generation
        blob = bytes(header)
        for page_number, commit_size, plain, salt in frames:
            frame = struct.pack(">II", page_number, commit_size) + (salt or generation) + b"\0" * 8
            blob += frame + encrypted_page(self.key, self.salt, plain, page_number)
        wal.write_bytes(blob)
        target = Path(folder) / "cache.db"
        target.write_bytes(b"old" + b"\0" * 4093)
        return target, wal

    def test_only_committed_frames_are_applied(self):
        next_page = b"\x91" + os.urandom(4015) + b"\0" * 80
        with tempfile.TemporaryDirectory() as folder:
            target, wal = self.wal_fixture(folder, [(1, 1, self.plain, None), (2, 0, next_page, None)])
            self.assertEqual(self.db._merge_wal(str(target), str(wal), self.key, 0), 1)
            self.assertEqual(target.read_bytes(), self.plain)

    def test_uncommitted_wal_does_not_change_snapshot(self):
        with tempfile.TemporaryDirectory() as folder:
            target, wal = self.wal_fixture(folder, [(1, 0, self.plain, None)])
            original = target.read_bytes()
            self.assertEqual(self.db._merge_wal(str(target), str(wal), self.key, 0), 0)
            self.assertEqual(target.read_bytes(), original)

    def test_all_valid_page_types_including_overflow_pages_are_preserved(self):
        overflow = b"\x91" + os.urandom(4015) + b"\0" * 80
        with tempfile.TemporaryDirectory() as folder:
            target, wal = self.wal_fixture(folder, [(1, 0, self.plain, None), (2, 2, overflow, None)])
            self.db._merge_wal(str(target), str(wal), self.key, 0)
            self.assertEqual(target.read_bytes(), self.plain + overflow)

    def test_old_wal_generation_is_not_applied(self):
        with tempfile.TemporaryDirectory() as folder:
            target, wal = self.wal_fixture(folder, [(1, 1, self.plain, b"OLD12345")])
            original = target.read_bytes()
            self.assertEqual(self.db._merge_wal(str(target), str(wal), self.key, 0), 0)
            self.assertEqual(target.read_bytes(), original)

    def test_invalid_page_hmac_is_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            target, wal = self.wal_fixture(folder, [(1, 1, self.plain, None)])
            blob = bytearray(wal.read_bytes())
            blob[-1] ^= 1
            wal.write_bytes(blob)
            with self.assertRaisesRegex(RuntimeError, "校驗"):
                self.db._merge_wal(str(target), str(wal), self.key, 0)

    def test_stop_interrupts_wal_copy(self):
        with tempfile.TemporaryDirectory() as folder:
            target, wal = self.wal_fixture(folder, [(1, 1, self.plain, None)])
            self.stop.set()
            with self.assertRaises(ReadCancelled):
                self.db._merge_wal(str(target), str(wal), self.key, 0)

    def test_keys_are_not_saved_to_disk(self):
        self.db._keys = {"fixture": self.key}
        self.db.keys_file = "unused"
        self.db._save_keys()
        self.assertEqual(self.db._stable_key_dirs(), [])


class PopupGuardTests(unittest.TestCase):
    def setUp(self):
        self.sender = PopupSender.__new__(PopupSender)
        self.sender.backend = self.backend = Mock()
        self.sender.pid = 123
        self.chat = self.backend._attach.return_value
        self.chat.snapshot.return_value = [Message((1,), "text", "你好")]
        self.chat.is_incoming.return_value = True
        self.chat.send.return_value = True
        self.chat.editor.window_text.return_value = ""
        self.event = InboxEvent("alice", "甲", {"type": "文本", "content": "你好"})

    def test_send_revalidates_ui_and_database_then_delegates_once(self):
        validate = Mock(return_value=True)
        self.assertTrue(self.sender.send(self.event, "reply", Event(), validate))
        self.chat.send.assert_called_once()
        validate.assert_called_once_with(self.event)

    def test_changed_visible_text_is_not_sent(self):
        self.chat.snapshot.return_value = [Message((1,), "text", "較新訊息")]
        self.assertFalse(self.sender.send(self.event, "reply", Event(), Mock(return_value=True)))
        self.chat.send.assert_not_called()

    def test_manual_reply_during_popup_is_not_sent(self):
        self.assertFalse(self.sender.send(self.event, "reply", Event(), Mock(return_value=False)))
        self.chat.send.assert_not_called()

    def test_non_private_chat_is_rejected(self):
        self.backend._attach.return_value = None
        with self.assertRaises(RuntimeError):
            self.sender.send(self.event, "reply", Event(), Mock(return_value=True))

    def test_stop_with_draft_keeps_it_visible_for_manual_review(self):
        self.chat.send.return_value = False
        self.chat.editor.window_text.return_value = "reply"
        with self.assertRaisesRegex(RuntimeError, "草稿"):
            self.sender.send(self.event, "reply", Event(), Mock(return_value=True))

    def test_minimize_never_targets_reused_window_from_another_process(self):
        self.backend.win32gui.IsWindow.return_value = True
        self.backend.win32process.GetWindowThreadProcessId.return_value = (1, 456)
        self.sender.minimize()
        self.backend.win32gui.ShowWindow.assert_not_called()

    def test_minimize_uses_matching_original_process(self):
        self.backend.win32gui.IsWindow.return_value = True
        self.backend.win32process.GetWindowThreadProcessId.return_value = (1, 123)
        self.sender.minimize()
        self.backend.win32gui.ShowWindow.assert_called_once_with(self.backend.main_handle, 6)


if __name__ == "__main__":
    unittest.main()
