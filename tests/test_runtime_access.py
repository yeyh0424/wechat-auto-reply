"""No UAC dialogs or real priority changes: verify launch and readback policy."""
import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from runtime_access import (ABOVE_NORMAL_PRIORITY_CLASS, THREAD_PRIORITY_ABOVE_NORMAL,
                            ElevationError, WindowsRuntime, configure_priority,
                            ensure_administrator, priority_name)


class ElevationTests(unittest.TestCase):
    def test_admin_does_not_relaunch(self):
        runtime = Mock()
        runtime.is_admin.return_value = True
        self.assertTrue(ensure_administrator(runtime, Path('app.py')))
        runtime.launch_elevated.assert_not_called()

    def test_parent_launches_same_interpreter_and_exits_without_gui(self):
        import subprocess
        import sys
        runtime = Mock()
        runtime.is_admin.return_value = False
        with tempfile.TemporaryDirectory(prefix='wechat admin ') as directory:
            script = Path(directory) / '含空格 app.py'
            script.write_text('# test', encoding='utf-8')
            self.assertFalse(ensure_administrator(runtime, script))
            runtime.launch_elevated.assert_called_once_with(
                sys.executable, subprocess.list2cmdline([str(script.resolve()), '--elevated-child']),
                str(script.resolve().parent))

    def test_child_marker_cannot_bypass_admin_check_or_loop(self):
        runtime = Mock()
        runtime.is_admin.return_value = False
        with self.assertRaises(ElevationError):
            ensure_administrator(runtime, Path('app.py'), relaunched=True)
        runtime.launch_elevated.assert_not_called()

    def test_cancelled_uac_does_not_continue_in_normal_mode(self):
        runtime = Mock()
        runtime.is_admin.return_value = False
        runtime.launch_elevated.side_effect = ElevationError('cancelled')
        with self.assertRaises(ElevationError):
            ensure_administrator(runtime, Path(__file__))

    def test_shell_uses_runas_with_direct_executable_and_no_command_shell(self):
        runtime = WindowsRuntime.__new__(WindowsRuntime)
        runtime.shell = Mock()
        runtime.shell.ShellExecuteW.return_value = 42
        runtime.launch_elevated('C:/app/python.exe', '"C:/space app/app.py" --elevated-child', 'C:/space app')
        runtime.shell.ShellExecuteW.assert_called_once_with(
            None, 'runas', 'C:/app/python.exe', '"C:/space app/app.py" --elevated-child', 'C:/space app', 1)

    def test_shell_cancel_error_is_explained(self):
        runtime = WindowsRuntime.__new__(WindowsRuntime)
        runtime.shell = Mock()
        runtime.shell.ShellExecuteW.return_value = 5
        with patch('runtime_access.ctypes.get_last_error', return_value=1223):
            with self.assertRaisesRegex(ElevationError, '取消'):
                runtime.launch_elevated('python.exe', 'app.py', '.')

    def test_other_shell_failure_does_not_claim_success(self):
        runtime = WindowsRuntime.__new__(WindowsRuntime)
        runtime.shell = Mock()
        runtime.shell.ShellExecuteW.return_value = 2
        with patch('runtime_access.ctypes.get_last_error', return_value=2):
            with self.assertRaises(ElevationError):
                runtime.launch_elevated('python.exe', 'app.py', '.')


class PriorityTests(unittest.TestCase):
    def test_process_uses_above_normal_and_reads_it_back(self):
        runtime = Mock()
        runtime.get_process_priority.return_value = ABOVE_NORMAL_PRIORITY_CLASS
        result = configure_priority(runtime)
        self.assertEqual(result.value, ABOVE_NORMAL_PRIORITY_CLASS)
        self.assertEqual(result.warning, '')
        runtime.set_process_priority.assert_called_once_with(ABOVE_NORMAL_PRIORITY_CLASS)
        runtime.set_worker_priority.assert_not_called()

    def test_worker_uses_relative_above_normal(self):
        runtime = Mock()
        runtime.get_worker_priority.return_value = THREAD_PRIORITY_ABOVE_NORMAL
        result = configure_priority(runtime, worker=True)
        self.assertEqual(result.value, 1)
        runtime.set_worker_priority.assert_called_once_with(1)
        runtime.set_process_priority.assert_not_called()

    def test_denied_priority_reports_actual_normal_value(self):
        runtime = Mock()
        runtime.set_process_priority.side_effect = OSError('denied')
        runtime.get_process_priority.return_value = 0x20
        result = configure_priority(runtime)
        self.assertEqual(priority_name(result.value), '一般')
        self.assertIn('denied', result.warning)

    def test_successful_request_still_requires_matching_readback(self):
        runtime = Mock()
        runtime.get_process_priority.return_value = 0x20
        result = configure_priority(runtime)
        self.assertIn('未達到', result.warning)

    def test_query_failure_is_unknown_not_success(self):
        runtime = Mock()
        runtime.get_worker_priority.side_effect = OSError('query failed')
        result = configure_priority(runtime, worker=True)
        self.assertIsNone(result.value)
        self.assertEqual(priority_name(result.value, worker=True), '未確認')
        self.assertIn('query failed', result.warning)

    def test_native_setters_only_target_current_process_and_current_thread(self):
        runtime = WindowsRuntime.__new__(WindowsRuntime)
        runtime.kernel = Mock()
        runtime.kernel.GetCurrentProcess.return_value = 123
        runtime.kernel.GetCurrentThread.return_value = 456
        runtime.set_process_priority(ABOVE_NORMAL_PRIORITY_CLASS)
        runtime.set_worker_priority(THREAD_PRIORITY_ABOVE_NORMAL)
        runtime.kernel.SetPriorityClass.assert_called_once_with(123, ABOVE_NORMAL_PRIORITY_CLASS)
        runtime.kernel.SetThreadPriority.assert_called_once_with(456, THREAD_PRIORITY_ABOVE_NORMAL)
        runtime.kernel.OpenProcess.assert_not_called()
        runtime.kernel.OpenThread.assert_not_called()


class EntryPointTests(unittest.TestCase):
    def test_elevated_child_configures_priority_then_opens_gui_and_releases_mutex(self):
        import app
        runtime, kernel = Mock(), Mock()
        runtime.is_admin.return_value = True
        runtime.get_process_priority.return_value = ABOVE_NORMAL_PRIORITY_CLASS
        kernel.CreateMutexW.return_value = 123
        with patch.object(app.ctypes, 'WinDLL', return_value=kernel), patch.object(app.ctypes, 'get_last_error', return_value=0), patch.object(app, 'App') as ui:
            self.assertEqual(app.main(['--elevated-child'], runtime), 0)
            self.assertEqual(ui.call_args.kwargs['process_priority'].value, ABOVE_NORMAL_PRIORITY_CLASS)
            self.assertIs(ui.call_args.kwargs['runtime'], runtime)
            ui.return_value.mainloop.assert_called_once()
        runtime.set_process_priority.assert_called_once_with(ABOVE_NORMAL_PRIORITY_CLASS)
        runtime.launch_elevated.assert_not_called()
        kernel.CloseHandle.assert_called_once_with(123)

    def test_unelevated_parent_never_creates_app_or_applies_priority(self):
        import app
        runtime = Mock()
        runtime.is_admin.return_value = False
        with patch.object(app, 'App') as ui:
            self.assertEqual(app.main([], runtime), 0)
        ui.assert_not_called()
        runtime.set_process_priority.assert_not_called()
        runtime.launch_elevated.assert_called_once()

    def test_unprivileged_child_stops_without_gui(self):
        import app
        runtime = Mock()
        runtime.is_admin.return_value = False
        with patch.object(app, 'App') as ui, contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(app.main(['--elevated-child'], runtime), 1)
        ui.assert_not_called()
        runtime.launch_elevated.assert_not_called()


if __name__ == '__main__':
    unittest.main()
