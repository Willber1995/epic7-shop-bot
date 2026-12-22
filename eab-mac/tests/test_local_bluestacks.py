import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from src.local_bluestacks import open_local_bluestacks

BS = (456, "/Applications/BlueStacks.app/Contents/MacOS/BlueStacks")


class LocalBluestacksTests(unittest.TestCase):
    def test_maa_running_yields_without_opening_or_touching_bluestacks(self):
        opener = Mock()
        with patch("src.local_bluestacks._processes",
                   return_value=[(123, "/Volumes/x/MAA.app/Contents/MacOS/MAA")]), \
             patch("src.local_bluestacks._open_app", opener):
            result = open_local_bluestacks(Mock(), timeout=0.1, poll=0.01)
        self.assertEqual(result["status"], "failed")
        self.assertIn("MAA", result["reason"])
        self.assertIn("退让原则", result["reason"])
        opener.assert_not_called()

    def test_process_scan_failure_yields_instead_of_launching(self):
        opener = Mock()
        with patch("src.local_bluestacks._processes", side_effect=RuntimeError("ps failed")), \
             patch("src.local_bluestacks._open_app", opener):
            result = open_local_bluestacks(Mock(), timeout=0.1, poll=0.01)
        self.assertEqual(result["status"], "failed")
        self.assertIn("退让原则", result["reason"])
        opener.assert_not_called()

    def test_running_bluestacks_with_other_foreground_app_yields(self):
        opener = Mock()
        with patch("src.local_bluestacks._processes", return_value=[BS]), \
             patch("src.local_bluestacks._open_app", opener), \
             patch("src.local_bluestacks._adb_connect", return_value=True), \
             patch("src.local_bluestacks._device_ready", return_value=True), \
             patch("src.local_bluestacks._foreground_package",
                   return_value="com.hypergryph.arknights"):
            result = open_local_bluestacks(Mock(), timeout=0.1, poll=0.01)
        self.assertEqual(result["status"], "failed")
        self.assertIn("com.hypergryph.arknights", result["reason"])
        self.assertIn("退让原则", result["reason"])
        opener.assert_not_called()

    def test_running_bluestacks_with_epic7_foreground_is_reused(self):
        opener = Mock()
        with patch("src.local_bluestacks._processes", return_value=[BS]), \
             patch("src.local_bluestacks._open_app", opener), \
             patch("src.local_bluestacks._adb_connect", return_value=True), \
             patch("src.local_bluestacks._device_ready", return_value=True), \
             patch("src.local_bluestacks._foreground_package",
                   return_value="com.zlongame.cn.epicseven"):
            result = open_local_bluestacks(Mock(), timeout=0.1, poll=0.01)
        self.assertEqual(result["status"], "completed")
        self.assertFalse(result["launched"])
        self.assertEqual(result["foreground"], "com.zlongame.cn.epicseven")
        opener.assert_not_called()

    def test_cold_launch_opens_bluestacks_and_waits_for_adb_device(self):
        state = {"opened": False, "ready_calls": 0}
        opener = Mock()

        def fake_open(app):
            state["opened"] = True
            opener(app)

        def fake_processes():
            return [BS] if state["opened"] else []

        def fake_ready(adb, serial):
            state["ready_calls"] += 1
            return state["ready_calls"] >= 2

        with patch("src.local_bluestacks._processes", side_effect=fake_processes), \
             patch("src.local_bluestacks._open_app", side_effect=fake_open), \
             patch("src.local_bluestacks._find_bluestacks_app",
                   return_value=Path("/Applications/BlueStacks.app")), \
             patch("src.local_bluestacks._adb_connect", return_value=True), \
             patch("src.local_bluestacks._device_ready", side_effect=fake_ready), \
             patch("src.local_bluestacks._foreground_package",
                   return_value="com.bluestacks.gamecenter"), \
             patch("src.local_bluestacks.time.sleep"):
            adb = Mock(device_id="127.0.0.1:5555")
            result = open_local_bluestacks(adb, timeout=0.2, poll=0.01)
        self.assertEqual(result["status"], "completed")
        self.assertTrue(result["launched"])
        self.assertEqual(result["foreground"], "com.bluestacks.gamecenter")
        opener.assert_called_once_with(Path("/Applications/BlueStacks.app"))
        self.assertEqual(state["ready_calls"], 2)

    def test_stop_during_wait_returns_stopped(self):
        with patch("src.local_bluestacks._processes", return_value=[]):
            result = open_local_bluestacks(Mock(), timeout=0.2, poll=0.01,
                                           should_stop=lambda: True)
        self.assertEqual(result["status"], "stopped")


if __name__ == "__main__":
    unittest.main()
