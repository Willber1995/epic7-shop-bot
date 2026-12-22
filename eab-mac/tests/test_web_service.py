import json
import logging
import tempfile
import threading
import time
import unittest
import urllib.request
from pathlib import Path
from unittest.mock import patch

from src.web_service import EABService, WebLogHandler, create_server

REPO = Path(__file__).resolve().parent.parent


class _FakeADB:
    def __init__(self, *args, **kwargs):
        self.device_id = None
        self.disconnected = False

    def connect(self, ip, port):
        self.device_id = f"{ip}:{port}"
        return True

    def connect_device(self, device_id):
        self.device_id = device_id
        return True

    def test_connection(self):
        return True, "ok"

    def get_devices(self):
        return [{"id": "127.0.0.1:5555", "status": "device"}]

    def set_input_profile(self, profile):
        self.profile = profile

    def disconnect(self):
        self.disconnected = True
        return True


class _FakeBot:
    started = threading.Event()
    release = threading.Event()
    actions = []

    def __init__(self, *args, **kwargs):
        self.kwargs = kwargs
        self.user_action = None
        self.paused = False
        self.stats = {"battles_finished": 0, "battles_won": 0}

    def set_user_action(self, action):
        self.user_action = action
        type(self).actions.append(action)
        if action == "stop":
            type(self).release.set()
        elif action == "pause":
            self.paused = True
        elif action == "resume":
            self.paused = False

    def get_stats(self):
        return dict(self.stats)

    def run(self):
        type(self).started.set()
        type(self).release.wait(2)
        self.stats.update(battles_finished=1, battles_won=1, status="stopped")
        return dict(self.stats)


class WebServiceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.settings = root / "session-settings.json"
        self.preset = root / "exploration-presets.json"
        self.logs = root / "logs"
        self.service = EABService(settings_path=self.settings, preset_path=self.preset,
                                  logs_dir=self.logs, resource_root=REPO, setup_logging=False)
        _FakeBot.started.clear()
        _FakeBot.release.clear()
        _FakeBot.actions.clear()

    def test_config_persists_to_existing_format_and_preset(self):
        cfg = self.service.state()["config"]
        cfg["arena"]["preset_index"] = "3"
        cfg["arena"]["max_battles"] = "2"
        cfg["shop"]["refresh_count"] = "120"
        cfg["shop"]["sky_stone_budget"] = "360"
        cfg["chaos"]["heroes"]["knight"] = "shadow_rose"
        cfg["chaos"]["rank_priorities"]["knight"] = 1
        self.service.update_config("session_1", cfg)

        stored = json.loads(self.settings.read_text(encoding="utf-8"))
        self.assertEqual(stored["sessions"]["session_1"]["arena"]["preset_index"], "3")
        self.assertEqual(stored["sessions"]["session_1"]["shop"]["thresholds"]["mystic_medal"], "95")
        self.assertNotIn("heroes", stored["sessions"]["session_1"]["chaos"])
        preset = json.loads(self.preset.read_text(encoding="utf-8"))
        self.assertEqual(preset["sessions"]["session_1"]["heroes"]["knight"], "shadow_rose")
        self.assertEqual(preset["sessions"]["session_1"]["rank_priorities"]["knight"], 1)

        reloaded = EABService(settings_path=self.settings, preset_path=self.preset,
                              logs_dir=self.logs, resource_root=REPO, setup_logging=False)
        state = reloaded.state("session_1")
        self.assertEqual(state["config"]["arena"]["preset_index"], "3")
        self.assertEqual(state["config"]["chaos"]["heroes"]["knight"], "shadow_rose")
        self.assertEqual(state["config"]["chaos"]["rank_priorities"]["knight"], 1)

    def test_connect_start_pause_stop_flow(self):
        with patch("src.web_service.ADBController", _FakeADB), \
             patch("src.web_service.ArenaBot", _FakeBot):
            self.service.engine("session_1").connect()
            self.assertTrue(self.service.state("session_1")["runtime"]["connected"])
            self.service.update_config("session_1", self.service.state("session_1")["config"])
            snap = self.service.start("session_1", "arena")
            self.assertTrue(snap["running"])
            self.assertTrue(_FakeBot.started.wait(2))

            cfg = self.service.state("session_1")["config"]
            cfg["active_tab"] = "penguin"
            cfg["arena"]["max_battles"] = "9"
            returned = self.service.update_config("session_1", cfg)
            self.assertEqual(returned["active_tab"], "penguin")
            self.assertEqual(returned["arena"]["max_battles"], "0")

            self.service.action("session_1", "pause")
            self.assertTrue(self.service.engine("session_1").snapshot()["paused"])
            self.service.action("session_1", "resume")
            self.assertFalse(self.service.engine("session_1").snapshot()["paused"])
            self.service.action("session_1", "stop")
            for _ in range(100):
                if not self.service.engine("session_1").snapshot()["running"]:
                    break
                time.sleep(0.02)
            snap = self.service.engine("session_1").snapshot()
            self.assertFalse(snap["running"])
            self.assertEqual(snap["status"], "已停止")
            self.assertEqual(snap["stats"]["battles_won"], 1)
            self.assertIn("stop", _FakeBot.actions)

    def test_start_rejects_mismatched_shop_budget(self):
        with patch("src.web_service.ADBController", _FakeADB):
            self.service.engine("session_1").connect()
        cfg = self.service.state("session_1")["config"]
        cfg["shop"]["refresh_count"] = "10"
        cfg["shop"]["sky_stone_budget"] = "300"
        self.service.update_config("session_1", cfg)
        with patch("src.web_service.SecretShopBot", _FakeBot):
            with self.assertRaisesRegex(ValueError, "不一致"):
                self.service.start("session_1", "shop")

    def test_log_handler_filters_session_and_keeps_app_lines(self):
        handler = WebLogHandler()
        for session, message in (("session_1", "第一行"), ("session_2", "另一个会话"), ("App", "应用启动")):
            record = logging.LogRecord("x", logging.INFO, __file__, 1, message, (), None)
            record.session_name = session
            handler.emit(record)
        rows = handler.get("session_1", 0)
        messages = [row["message"] for row in rows]
        self.assertEqual(messages, ["第一行", "应用启动"])
        last = rows[-1]["id"]
        handler.emit(logging.LogRecord("x", logging.INFO, __file__, 1, "新日志", (), None))
        record = logging.LogRecord("x", logging.INFO, __file__, 1, "追加", (), None)
        record.session_name = "session_1"
        handler.emit(record)
        self.assertEqual([r["message"] for r in handler.get("session_1", last)], ["新日志", "追加"])

    def test_http_routes_serve_ui_and_state(self):
        server = create_server("127.0.0.1", 0, self.service)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        with urllib.request.urlopen(f"http://127.0.0.1:{port}/") as response:
            html = response.read().decode("utf-8")
        self.assertIn("--accent:#7c9cff", html)
        self.assertIn("第七史诗助手", html)

        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/state") as response:
            state = json.loads(response.read().decode("utf-8"))
        self.assertTrue(state["ok"])
        self.assertEqual(state["session"], "session_1")
        self.assertIn("arena", state["config"])

        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/config",
            data=json.dumps({"session": "session_1", "config": {**state["config"],
                            "arena": {**state["config"]["arena"], "max_battles": "4"}}}).encode(),
            headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req) as response:
            result = json.loads(response.read().decode("utf-8"))
        self.assertTrue(result["ok"])
        self.assertEqual(result["config"]["arena"]["max_battles"], "4")


if __name__ == "__main__":
    unittest.main()
