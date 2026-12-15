import tempfile
import unittest
from pathlib import Path
from threading import Event
from unittest.mock import Mock

from ui_recovery import ReadCancelled, describe_error, find_wechat_window, is_stale_element, read_with_retry, save_diagnostic


class StaleUI(Exception):
    hresult = -2147220991


class RecoveryTests(unittest.TestCase):
    def test_hresult_signed_and_unsigned(self):
        self.assertTrue(is_stale_element(StaleUI("stale")))
        self.assertTrue(is_stale_element(Exception(-2147220991, "事件無法呼叫訂閱者")))
        self.assertTrue(is_stale_element(Exception(0x80040201, "stale")))
        self.assertFalse(is_stale_element(ValueError("invalid configuration")))

    def test_wrapped_error_is_identified(self):
        try:
            try:
                raise StaleUI("old element")
            except StaleUI as exc:
                raise RuntimeError("wrapper") from exc
        except RuntimeError as exc:
            self.assertTrue(is_stale_element(exc))

    def test_stale_read_reacquires_and_succeeds(self):
        operation = Mock(side_effect=[StaleUI("old"), "fresh element"])
        refresh, report = Mock(), Mock()
        result = read_with_retry(operation, Event(), refresh, report, delay=0)
        self.assertEqual(result, "fresh element")
        self.assertEqual(operation.call_count, 2)
        refresh.assert_called_once()

    def test_retry_count_is_bounded(self):
        operation = Mock(side_effect=StaleUI("old"))
        with self.assertRaises(StaleUI):
            read_with_retry(operation, Event(), delay=0)
        self.assertEqual(operation.call_count, 3)

    def test_other_errors_are_not_retried(self):
        operation = Mock(side_effect=ValueError("invalid"))
        with self.assertRaises(ValueError):
            read_with_retry(operation, Event(), delay=0)
        operation.assert_called_once()

    def test_cancel_prevents_read(self):
        stop, operation = Event(), Mock()
        stop.set()
        with self.assertRaises(ReadCancelled):
            read_with_retry(operation, stop)
        operation.assert_not_called()

    def test_cancel_during_backoff(self):
        stop = Event()
        def failing_read():
            stop.set()
            raise StaleUI("old")
        with self.assertRaises(ReadCancelled):
            read_with_retry(failing_read, stop, delay=0)

    def test_error_has_phase_and_hresult(self):
        text = describe_error(StaleUI("old"), "讀取會話列表")
        self.assertIn("讀取會話列表", text)
        self.assertIn("0x80040201", text)

    def test_diagnostics_include_stage_and_traceback(self):
        with tempfile.TemporaryDirectory() as directory:
            filename = Path(directory) / "diagnostics.log"
            try:
                raise StaleUI("old element")
            except StaleUI as exc:
                save_diagnostic(filename, "讀取微信主視窗", exc)
            text = filename.read_text(encoding="utf-8")
            self.assertIn("stage=讀取微信主視窗", text)
            self.assertIn("Traceback", text)


class WindowResolverTests(unittest.TestCase):
    def resolve(self, windows):
        gui = Mock()
        gui.EnumWindows.side_effect = lambda callback, value: [callback(handle, value) for handle in windows]
        gui.GetWindowText.side_effect = lambda handle: windows[handle][0]
        gui.IsWindowVisible.side_effect = lambda handle: windows[handle][1]
        return find_wechat_window(gui, lambda handle: handle, lambda handle: windows[handle][2])

    def test_international_wechat_title_regression(self):
        self.assertEqual(self.resolve({201694: ("WeChat", True, "Weixin.exe")}), 201694)

    def test_all_three_titles_work(self):
        for title in ("微信", "Weixin", "WeChat"):
            with self.subTest(title=title):
                self.assertEqual(self.resolve({5: (title, True, "WeChat.exe")}), 5)

    def test_other_process_with_same_title_is_ignored(self):
        self.assertEqual(self.resolve({1: ("WeChat", True, "chrome.exe"), 2: ("WeChat", True, "Weixin.exe")}), 2)

    def test_no_window_never_passes_handle_zero_to_uia(self):
        with self.assertRaisesRegex(RuntimeError, "找不到"):
            self.resolve({})

    def test_hidden_or_multiple_windows_are_rejected(self):
        with self.assertRaises(RuntimeError):
            self.resolve({1: ("WeChat", False, "Weixin.exe")})
        with self.assertRaises(RuntimeError):
            self.resolve({1: ("WeChat", True, "Weixin.exe"), 2: ("微信", True, "Weixin.exe")})


if __name__ == "__main__":
    unittest.main()
