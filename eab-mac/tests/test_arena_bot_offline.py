"""Offline regression checks for the CN arena bot (no device needed)."""
import sys
import tempfile
import unittest
from pathlib import Path

import cv2

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.arena_bot import ArenaBot

D = ROOT / "docs" / "arena_cn"


def img(name):
    return cv2.imread(str(D / name))


class ArenaBotOfflineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bot = ArenaBot(None, base_dir=str(ROOT))
        cls.lobby = img("01_arena_lobby.png")
        cls.lobby_selected = img("02_npc_selected.png")
        cls.team = img("07_team_select.png")
        cls.popup = img("06_after_start_7s.png")
        cls.battle_manual = img("13_battle_manual_auto_off.png")
        cls.battle_auto = img("10_auto_tapped.png")
        cls.victory = img("11_victory.png")
        cls.lobby_after = img("12_lobby_after_win.png")
        cls.loading = img("08_battle_start_a.png")

    def test_lobby_detection(self):
        for im in (self.lobby, self.lobby_selected, self.lobby_after):
            self.assertTrue(self.bot._is_lobby(im))
        for im in (self.team, self.popup, self.battle_manual, self.victory, self.loading):
            self.assertFalse(self.bot._is_lobby(im))

    def test_team_and_popup_detection(self):
        self.assertTrue(self.bot._is_team_screen(self.team))
        self.assertFalse(self.bot._is_team_screen(self.popup))
        self.assertTrue(self.bot._is_popup(self.popup))
        self.assertFalse(self.bot._is_popup(self.victory))
        self.assertFalse(self.bot._is_popup(self.lobby))

    def test_battle_and_auto_toggle_detection(self):
        self.assertTrue(self.bot._is_battle(self.battle_manual))
        self.assertTrue(self.bot._is_battle(self.battle_auto))
        self.assertFalse(self.bot._is_battle(self.lobby))
        self.assertTrue(self.bot._is_auto_off(self.battle_manual))
        self.assertFalse(self.bot._is_auto_off(self.battle_auto))

    def test_victory_detection(self):
        self.assertTrue(self.bot._is_victory(self.victory))
        self.assertFalse(self.bot._is_victory(self.battle_manual))
        self.assertFalse(self.bot._is_victory(self.lobby))

    def test_challenge_button_enabled_state(self):
        self.assertTrue(self.bot._challenge_enabled(self.lobby_selected))
        self.assertFalse(self.bot._challenge_enabled(self.lobby))
        self.assertFalse(self.bot._challenge_enabled(self.lobby_after))

    def test_flag_counter_ocr(self):
        self.assertEqual(self.bot._read_flags(self.lobby), (3, 5))
        self.assertEqual(self.bot._read_flags(self.lobby_after), (2, 5))
        # 金币位数变长时顶部资源栏整体左移，票数仍在宽 OCR 区域中被识别为 0/5，
        # 不能再去读成金币数字并拼成 38/5。
        live_zero = cv2.imread(
            str(ROOT / "tests" / "fixtures" / "arena_cn_flags_zero_live.png"))
        self.assertEqual(self.bot._read_flags(live_zero), (0, 5))

    def test_home_lobby_and_arena_mode_detection(self):
        home_clean = img("23_home_lobby_clean.png")
        home_ui = img("24_home_lobby_ui.png")
        arena_select = img("25_arena_mode_select.png")
        self.assertTrue(self.bot._is_home_lobby(home_clean))
        self.assertFalse(self.bot._is_home_ui(home_clean))
        self.assertTrue(self.bot._is_home_lobby(home_ui))
        self.assertTrue(self.bot._is_home_ui(home_ui))
        self.assertTrue(self.bot._is_arena_select(arena_select))
        for im in (self.lobby, self.team, self.battle_manual, self.victory):
            self.assertFalse(self.bot._is_home_lobby(im))
            self.assertFalse(self.bot._is_arena_select(im))

    def test_cn_arena_hub_uses_npc_tab_instead_of_old_mode_cards(self):
        hub = img("27_arena_hub_jiaozhan.png")
        npc = img("28_arena_hub_npc.png")
        self.assertTrue(self.bot._is_arena_tab(hub))
        self.assertTrue(self.bot._is_arena_tab(npc))
        self.assertFalse(self.bot._is_lobby(hub))
        self.assertTrue(self.bot._is_lobby(npc))
        for im in (img("25_arena_mode_select.png"), img("24_home_lobby_ui.png"),
                   self.team, self.victory):
            self.assertFalse(self.bot._is_arena_tab(im))

    def test_cn_arena_maintenance_page_is_recognized_as_mode_select(self):
        maintenance = cv2.imread(
            str(ROOT / "tests" / "fixtures" / "arena_cn_maintenance_select.png"))
        self.assertTrue(self.bot._is_arena_select(maintenance))
        self.assertFalse(self.bot._is_lobby(maintenance))
        # 正常模式页与其他大厅/战斗画面仍按原规则判断，不靠时间猜测维护状态。
        self.assertTrue(self.bot._is_arena_select(img("25_arena_mode_select.png")))
        for im in (self.lobby, self.team, img("24_home_lobby_ui.png"), self.victory):
            self.assertFalse(self.bot._is_arena_select(im))

    def test_cn_weekly_rank_reward_popup_is_detected(self):
        reward = cv2.imread(
            str(ROOT / "tests" / "fixtures" / "arena_cn_weekly_reward.png"))
        self.assertTrue(self.bot._is_weekly_reward(reward))
        for im in (img("25_arena_mode_select.png"), img("27_arena_hub_jiaozhan.png"),
                   self.lobby, self.team, self.victory):
            self.assertFalse(self.bot._is_weekly_reward(im))

    def test_cn_monday_weekly_reward_chooses_left_diamond_and_continues_to_npc_lobby(self):
        class FakeADB:
            def __init__(self):
                self.state = "home"
                self.taps = []

            def tap(self, x, y, delay=0.0):
                self.taps.append((x, y))
                if (x, y) == ArenaBot.HOME_ARENA_BTN and self.state == "home":
                    self.state = "select"
                elif (x, y) == ArenaBot.ARENA_MODE_CARD and self.state == "select":
                    self.state = "reward"
                elif (x, y) == ArenaBot.WEEKLY_REWARD_LEFT and self.state == "reward":
                    self.state = "reward_selected"
                elif ((x, y) == ArenaBot.WEEKLY_REWARD_CLAIM
                      and self.state in ("reward_selected", "reward")):
                    self.state = "hub"
                elif (x, y) == ArenaBot.ARENA_NPC_TAB and self.state in ("hub", "npc"):
                    self.state = "npc"
                return True

        fake = FakeADB()
        bot = ArenaBot(fake, base_dir=str(ROOT))
        bot._capture = lambda: fake.state
        bot._sleep = lambda seconds: True
        bot._is_home_ui = lambda screen: screen == "home"
        bot._is_lobby = lambda screen: screen == "npc"
        bot._is_arena_tab = lambda screen: screen in ("hub", "npc")
        bot._is_arena_select = lambda screen: screen == "select"
        bot._is_weekly_reward = lambda screen: screen in ("reward", "reward_selected")
        bot._go_home_lobby = lambda timeout=26: "home"
        self.assertEqual(bot._enter_arena_from_home(), "npc")
        self.assertEqual(fake.taps, [
            (1200, 390), (460, 640),
            (560, 400), (640, 535),   # 左钻石 → 领取选择的奖励
            (1080, 226),              # 继续原任务：切 NPC 对战
        ])

    def test_cn_quick_sweep_icon_is_detected_only_when_enabled(self):
        quick = cv2.imread(
            str(ROOT / "tests" / "fixtures" / "arena_cn_quick_sweep_on.png"))
        self.assertTrue(self.bot._is_quick_sweep_on(quick))
        self.assertFalse(self.bot._is_team_screen(quick))
        normal_team = img("07_team_select.png")
        self.assertFalse(self.bot._is_quick_sweep_on(normal_team))
        self.assertTrue(self.bot._is_team_screen(normal_team))
        for im in (self.lobby, img("25_arena_mode_select.png"), self.victory):
            self.assertFalse(self.bot._is_quick_sweep_on(im))

    def test_cn_team_screen_turns_off_quick_sweep_before_clearing(self):
        class FakeADB:
            def __init__(self):
                self.state = "quick"
                self.taps = []

            def tap(self, x, y, delay=0.0):
                self.taps.append((x, y))
                if (x, y) == ArenaBot.QUICK_SWEEP_TOGGLE and self.state == "quick":
                    self.state = "team"
                return True

        fake = FakeADB()
        bot = ArenaBot(fake, base_dir=str(ROOT))
        bot._capture = lambda: fake.state
        bot._sleep = lambda seconds: True
        bot._is_quick_sweep_on = lambda screen: screen == "quick"
        bot._is_team_screen = lambda screen: screen == "team"
        self.assertEqual(bot._prepare_team_screen(2.0), "team")
        self.assertEqual(fake.taps, [(956, 664)])

    def test_cn_arena_entry_switches_from_rival_tab_to_npc_lobby(self):
        class FakeADB:
            def __init__(self, state, mode):
                self.state = state
                self.mode = mode
                self.taps = []

            def tap(self, x, y, delay=0.0):
                self.taps.append((x, y))
                if (x, y) == ArenaBot.HOME_ARENA_BTN and self.state == "home":
                    self.state = "hub" if self.mode == "new" else "select"
                elif (x, y) == ArenaBot.ARENA_MODE_CARD and self.state == "select":
                    self.state = "npc" if self.mode == "old" else "hub"
                elif (x, y) == ArenaBot.ARENA_NPC_TAB and self.state in ("hub", "select"):
                    self.state = "npc"
                return True

        for state, mode, expected_taps in (
            ("hub", "new", [(1080, 226)]),
            ("home", "new", [(1200, 390), (1080, 226)]),
            ("home", "old", [(1200, 390), (460, 640)]),
        ):
            fake = FakeADB(state, mode)
            bot = ArenaBot(fake, base_dir=str(ROOT))
            bot._capture = lambda: fake.state
            bot._sleep = lambda seconds: True
            bot._is_home_ui = lambda screen: screen == "home"
            bot._is_lobby = lambda screen: screen == "npc"
            bot._is_arena_tab = lambda screen: screen in ("hub", "npc")
            bot._is_arena_select = lambda screen: screen == "select"
            bot._go_home_lobby = lambda timeout=26: "home" if fake.state != "npc" else "npc"
            self.assertEqual(bot._enter_arena_from_home(), "npc", (state, mode))
            self.assertEqual(fake.taps, expected_taps, (state, mode))

    def test_battle_retries_auto_battle_until_it_turns_on(self):
        class FakeADB:
            def __init__(self):
                self.taps = []
                self.calls = 0
                self.auto_taps = 0
                self.auto_on = False

            def tap(self, x, y, delay=0.0):
                self.taps.append((x, y))
                if (x, y) == ArenaBot.AUTO_BTN:
                    self.auto_taps += 1
                    if self.auto_taps >= 2:  # 第一次点击被转场吞掉
                        self.auto_on = True
                return True

            def capture_frame(self):
                self.calls += 1
                if self.auto_on and self.calls >= 12:
                    return self.victory
                return self.battle_auto if self.auto_on else self.battle_manual

        with tempfile.TemporaryDirectory() as tmp:
            fake = FakeADB()
            fake.victory = img("11_victory.png")
            fake.battle_manual = img("13_battle_manual_auto_off.png")
            fake.battle_auto = img("10_auto_tapped.png")
            bot = ArenaBot(fake, base_dir=str(ROOT), daily_state_path=Path(tmp) / "daily.json")
            bot.AUTO_TAP_COOLDOWN = 0
            bot._sleep = lambda seconds: True
            result = bot._run_battle(fake.battle_manual)
            self.assertEqual(result, "victory")
            self.assertEqual(fake.auto_taps, 2)
            auto_taps = [t for t in fake.taps if t == ArenaBot.AUTO_BTN]
            self.assertEqual(len(auto_taps), 2)
            self.assertIn(ArenaBot.RESULT_CONFIRM_BTN, fake.taps)

    def test_battle_does_not_toggle_auto_off_while_spinning(self):
        phase = img("26_auto_on_phase.png")  # 自动开启但箭头恰好转到与静止模板相近的相位
        rotated = img("10_auto_tapped.png")

        class FakeADB:
            def __init__(self):
                self.taps = []
                self.calls = 0

            def tap(self, x, y, delay=0.0):
                self.taps.append((x, y))
                return True

            def capture_frame(self):
                self.calls += 1
                if self.calls >= 12:
                    return self.victory
                return phase if self.calls % 2 else rotated

        with tempfile.TemporaryDirectory() as tmp:
            fake = FakeADB()
            fake.victory = img("11_victory.png")
            bot = ArenaBot(fake, base_dir=str(ROOT), daily_state_path=Path(tmp) / "daily.json")
            bot._sleep = lambda seconds: True
            result = bot._run_battle(rotated)
            self.assertEqual(result, "victory")
            self.assertNotIn(ArenaBot.AUTO_BTN, fake.taps)

    def test_preset_position(self):
        self.assertEqual(self.bot._preset_y(1), 100)
        self.assertEqual(self.bot._preset_y(2), 166)
        self.assertEqual(self.bot._preset_y(3), 220)

    def test_buy_popup_and_friendship_selection_detection(self):
        popup_friend = img("19_buy_flags_popup.png")
        popup_skystone_only = img("22_buy_popup_already_purchased.png")
        self.assertTrue(self.bot._is_buy_popup(popup_friend))
        self.assertFalse(self.bot._is_buy_popup(self.lobby))
        self.assertTrue(self.bot._friendship_option_selected(popup_friend))
        # 今日已购买后左侧友情点选项禁用、右侧天空石选项高亮：必须判定为“不可用”
        self.assertFalse(self.bot._friendship_option_selected(popup_skystone_only))
        self.assertFalse(self.bot._friendship_option_selected(self.lobby))

    def test_daily_purchase_state_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            bot = ArenaBot(None, base_dir=str(ROOT), daily_state_path=Path(tmp) / "daily.json")
            self.assertIsNone(bot._load_last_purchase_date())
            bot._record_purchase_today()
            self.assertEqual(bot._load_last_purchase_date(), bot._today())

    def test_buy_uses_friendship_points_only_and_records_state(self):
        popup = img("19_buy_flags_popup.png")
        result = img("20_after_buy_1.png")
        lobby = self.lobby

        class FakeADB:
            def __init__(self):
                self.taps = []
                self.phase = "lobby"

            def tap(self, x, y, delay=0.0):
                self.taps.append((x, y))
                if (x, y) == ArenaBot.FLAG_PLUS_BTN:
                    self.phase = "popup"
                elif (x, y) == ArenaBot.BUY_CONFIRM_BTN:
                    self.phase = "result"
                return True

            def capture_frame(self):
                return {"lobby": lobby, "popup": popup, "result": result}[self.phase]

        with tempfile.TemporaryDirectory() as tmp:
            fake = FakeADB()
            bot = ArenaBot(fake, base_dir=str(ROOT), use_friend_flags=True,
                           daily_state_path=Path(tmp) / "daily.json")
            out = bot._buy_friend_flags(lobby)
            self.assertIsNotNone(out)
            self.assertEqual(fake.taps[0], ArenaBot.FLAG_PLUS_BTN)
            self.assertIn(ArenaBot.BUY_FRIEND_OPTION, fake.taps)
            self.assertIn(ArenaBot.BUY_CONFIRM_BTN, fake.taps)
            self.assertEqual(bot.stats["friend_flags_bought"], 1)
            self.assertEqual(bot._load_last_purchase_date(), bot._today())

    def test_disabled_friend_option_cancels_without_buying(self):
        popup_disabled = img("22_buy_popup_already_purchased.png")

        class FakeADB:
            def __init__(self):
                self.taps = []
                self.phase = "lobby"

            def tap(self, x, y, delay=0.0):
                self.taps.append((x, y))
                if (x, y) == ArenaBot.FLAG_PLUS_BTN:
                    self.phase = "popup"
                return True

            def capture_frame(self):
                return popup_disabled if self.phase == "popup" else self.lobby

        with tempfile.TemporaryDirectory() as tmp:
            fake = FakeADB()
            bot = ArenaBot(fake, base_dir=str(ROOT), use_friend_flags=True,
                           daily_state_path=Path(tmp) / "daily.json")
            out = bot._buy_friend_flags(self.lobby)
            self.assertIsNone(out)
            self.assertNotIn(ArenaBot.BUY_CONFIRM_BTN, fake.taps)
            self.assertIn(ArenaBot.BUY_CANCEL_BTN, fake.taps)
            self.assertIsNone(bot._load_last_purchase_date())

    def test_enter_battle_cancels_buy_flags_popup_without_sky_stones(self):
        class FakeADB:
            def __init__(self):
                self.taps = []

            def tap(self, x, y, delay=0.0):
                self.taps.append((x, y))
                return True

        fake = FakeADB()
        bot = ArenaBot(fake, base_dir=str(ROOT))
        bot._capture = lambda: "buy_popup"
        bot._is_buy_popup = lambda screen: screen == "buy_popup"
        bot._is_popup = lambda screen: False
        bot._is_battle = lambda screen: False
        bot._is_team_screen = lambda screen: True
        bot._sleep = lambda seconds: True
        self.assertIsNone(bot._enter_battle())
        self.assertTrue(bot._buy_popup_cancelled)
        self.assertEqual(fake.taps, [ArenaBot.BUY_CANCEL_BTN])
        self.assertNotIn(ArenaBot.BUY_CONFIRM_BTN, fake.taps)

    def test_flag_plus_button_follows_detected_ticket_position(self):
        bot = ArenaBot(None, base_dir=str(ROOT))
        bot._last_flag_token_x = 484
        self.assertEqual(bot._flag_plus_point(), (479, 22))
        bot._last_flag_token_x = None
        self.assertEqual(bot._flag_plus_point(), ArenaBot.FLAG_PLUS_BTN)


if __name__ == "__main__":
    unittest.main()
