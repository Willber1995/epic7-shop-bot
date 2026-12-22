import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

import cv2

from src.chaos.exploration import ExplorationBot
from src.chaos.observer import RecruitmentObserver

REPO = Path(__file__).resolve().parent.parent


class ExplorationCnStartTest(unittest.TestCase):
    def test_cn_deck_start_button_is_detected_without_legacy_folder_icon(self):
        observer = RecruitmentObserver(REPO)
        screen = cv2.imread(str(REPO / "tests" / "fixtures" / "chaos_cn_deck.png"))
        bounds = observer.find(screen, "start")
        self.assertIsNotNone(bounds)
        x, y, width, height = bounds
        self.assertTrue(900 <= x < 1280 and 600 <= y < 720)
        self.assertGreaterEqual(width, 250)
        self.assertGreaterEqual(height, 50)

    def test_deck_artwork_without_start_button_is_not_enough(self):
        observer = RecruitmentObserver(REPO)
        screen = cv2.imread(str(REPO / "tests" / "fixtures" / "chaos_cn_deck.png"))
        screen = screen.copy()
        screen[600:720, 900:1280] = 0  # 去掉「开始探查」按钮，只留甲板背景
        self.assertIsNone(observer.find(screen, "start"))

    def test_active_run_hub_is_recognized_as_resume_not_fresh_start(self):
        observer = RecruitmentObserver(REPO)
        idle = cv2.imread(str(REPO / "tests" / "fixtures" / "chaos_cn_deck.png"))
        active = cv2.imread(str(REPO / "tests" / "fixtures" / "chaos_cn_hub_resume.png"))
        self.assertIsNone(observer.find(idle, "resume"))
        self.assertEqual(observer.find(active, "resume"), (918, 626, 336, 72))
        # 继续按钮和开始探查共用同一套金色边框；去掉左侧“放弃”按钮后必须不再算继续。
        broken = active.copy()
        broken[600:720, 650:900] = 0
        self.assertIsNone(observer.find(broken, "resume"))

    def test_active_run_hub_taps_continue_and_takes_over_in_game_nodes(self):
        hub = cv2.imread(str(REPO / "tests" / "fixtures" / "chaos_cn_hub_resume.png"))
        from src.image_matcher import read_image
        game_map = read_image(str(REPO / "images/chaos/node_progression/raw/map_after_rest_live.png"))
        with tempfile.TemporaryDirectory() as tmp:
            facade = ExplorationBot(Mock(), REPO, tmp, max_nodes=1)
            bot = facade.nodes
            bot.observer.config.update(timeout_seconds=5, stable_frames=2, poll_seconds=0)
            frames = iter([hub, game_map])
            bot._capture = lambda: next(frames, game_map)
            taps = []
            facade.recruitment._tap = lambda bounds: taps.append(tuple(bounds))
            bot.run = Mock(return_value={"status": "completed"})
            result = facade._run_stages()
        self.assertEqual(result["status"], "completed")
        self.assertEqual(taps, [(918, 626, 336, 72)])
        self.assertIs(facade.active, bot)
        bot.run.assert_called_once_with()

    def test_theme_changed_deck_uses_research_icon_anchor(self):
        observer = RecruitmentObserver(REPO)
        active = cv2.imread(str(REPO / "tests" / "fixtures" / "chaos_cn_hub_resume_theme28.png"))
        # 主题等级升级后甲板背景变了，旧背景模板不再命中。
        self.assertIsNone(observer.find(active, "cn_start_context"))
        self.assertEqual(observer.find(active, "cn_deck_context"), (570, 322, 42, 40))
        self.assertEqual(observer.find(active, "resume"), (918, 626, 336, 72))

        idle = active.copy()
        idle[600:720, 650:900] = 0  # 去掉左侧「放弃」按钮，模拟空甲板
        self.assertIsNone(observer.find(idle, "resume"))
        self.assertEqual(observer.find(idle, "start"), (918, 626, 336, 72))

    def test_theme_changed_active_hub_resumes_without_waiting_for_theme_screen(self):
        hub = cv2.imread(str(REPO / "tests" / "fixtures" / "chaos_cn_hub_resume_theme28.png"))
        from src.image_matcher import read_image
        game_map = read_image(str(REPO / "images/chaos/node_progression/raw/map_after_rest_live.png"))
        with tempfile.TemporaryDirectory() as tmp:
            facade = ExplorationBot(Mock(), REPO, tmp, max_nodes=1)
            bot = facade.nodes
            bot.observer.config.update(timeout_seconds=5, stable_frames=2, poll_seconds=0)
            frames = iter([hub, game_map])
            bot._capture = lambda: next(frames, game_map)
            taps = []
            facade.recruitment._tap = lambda bounds: taps.append(tuple(bounds))
            bot.run = Mock(return_value={"status": "completed"})
            result = facade._run_stages()
        self.assertEqual(result["status"], "completed")
        self.assertEqual(taps, [(918, 626, 336, 72)])
        self.assertIs(facade.active, bot)
        bot.run.assert_called_once_with()

    def test_cn_unlock_popup_marker_uses_non_text_close_hint(self):
        observer = RecruitmentObserver(REPO)
        popup = cv2.imread(str(REPO / "tests" / "fixtures" / "chaos_cn_theme_unlock_popup.png"))
        clean = cv2.imread(str(REPO / "tests" / "fixtures" / "chaos_cn_theme_clean_new.png"))
        self.assertIsNone(observer.find(popup, "unlock"))
        self.assertEqual(observer.find(popup, "cn_unlock_close"), (596, 681, 24, 20))
        self.assertEqual(observer.theme.observe(popup).state, "unknown")
        self.assertIsNone(observer.find(clean, "cn_unlock_close"))
        self.assertEqual(observer.theme.observe(clean).state, "unselected")


if __name__ == "__main__":
    unittest.main()
