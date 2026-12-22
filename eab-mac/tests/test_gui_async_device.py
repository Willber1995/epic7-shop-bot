import threading
import time
import unittest
from unittest.mock import MagicMock, Mock, patch

from src.gui import SessionView


class _FakeADB:
    release = None
    devices = []
    disconnect_calls = 0

    def __init__(self, *args, **kwargs):
        pass

    @staticmethod
    def _is_network_device_id(device_id):
        return ":" in device_id

    def connect(self, ip, port):
        if self.release is not None:
            self.release.wait(2)
        return True

    def connect_device(self, device_id):
        return self.connect(device_id, 0)

    def test_connection(self):
        return True, "ok"

    def get_devices(self):
        if self.release is not None:
            self.release.wait(2)
        return list(self.devices)

    def disconnect(self):
        type(self).disconnect_calls += 1
        return True


class AsyncDeviceActionsTest(unittest.TestCase):
    def setUp(self):
        _FakeADB.release = threading.Event()
        _FakeADB.disconnect_calls = 0

    def _view(self):
        view = object.__new__(SessionView)
        view.name = "test"
        view.scanned_devices = {}
        view.device_combo = MagicMock()
        view.device_combo.get.return_value = ""
        view.ip_entry = Mock()
        view.ip_entry.get.return_value = "127.0.0.1"
        view.port_entry = Mock()
        view.port_entry.get.return_value = "5555"
        view.app = Mock()
        view.app.is_device_in_use.return_value = False
        view.app.is_closing = False
        view.is_running = False
        view.bot_thread = None
        view.adb_controller = None
        view._connecting = False
        view._scanning = False
        view._ui_initialized = True
        view.connect_btn = Mock()
        view.scan_btn = Mock()
        view._set_connection_status = Mock()
        view._apply_input_profile = Mock()
        view._sync_connected_controls = Mock()
        view._on_device_selected = Mock()
        view.log = Mock()
        view._done = threading.Event()
        view.root = Mock()
        view.root.after.side_effect = lambda *args, **kwargs: view._done.set()
        return view

    def test_connect_returns_immediately_and_finishes_on_tk_thread(self):
        view = self._view()
        with patch("src.gui.ADBController", _FakeADB):
            started = time.perf_counter()
            view._connect_adb()
            elapsed = time.perf_counter() - started
            self.assertLess(elapsed, 0.2)
            self.assertTrue(view._connecting)
            self.assertEqual(view.connect_btn.config.call_args.kwargs.get("state"), "disabled")
            self.assertEqual(view._set_connection_status.call_args.args[0], "● 연결 중...")

            _FakeADB.release.set()
            self.assertTrue(view._done.wait(2))
            callback = view.root.after.call_args.args[1]
            callback(*view.root.after.call_args.args[2:])

        self.assertFalse(view._connecting)
        self.assertIsInstance(view.adb_controller, _FakeADB)
        self.assertEqual(view.connect_btn.config.call_args.kwargs.get("state"), "normal")
        self.assertEqual(view._set_connection_status.call_args.args[0], "● 연결됨")
        view._sync_connected_controls.assert_called_once_with(connected=True)
        view._apply_input_profile.assert_called_once_with()

    def test_scan_returns_immediately_and_finishes_on_tk_thread(self):
        view = self._view()
        _FakeADB.devices = [{"id": "127.0.0.1:5555", "status": "device"}]
        with patch("src.gui.ADBController", _FakeADB):
            started = time.perf_counter()
            view._scan_devices()
            elapsed = time.perf_counter() - started
            self.assertLess(elapsed, 0.2)
            self.assertTrue(view._scanning)
            self.assertEqual(view.scan_btn.config.call_args.kwargs.get("state"), "disabled")

            _FakeADB.release.set()
            self.assertTrue(view._done.wait(2))
            callback = view.root.after.call_args.args[1]
            callback(*view.root.after.call_args.args[2:])

        self.assertFalse(view._scanning)
        self.assertEqual(view.scan_btn.config.call_args.kwargs.get("state"), "normal")
        self.assertIn("127.0.0.1:5555 (device)", view.scanned_devices)
        self.assertEqual(view.device_combo.__setitem__.call_args.args[0], "values")


if __name__ == "__main__":
    unittest.main()
