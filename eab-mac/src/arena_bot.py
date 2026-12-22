"""竞技场 NPC 清票自动化（国服简体中文客户端）。

流程：主大厅 → 竞技场 → NPC 对战页 → 选择一个可挑战的 NPC → 挑战 → 选择第 1 个
编队预设（默认“好感”，按位置选择，名字可改）→ 战斗开始 → 若出现“未配戴装备的
英雄”弹窗则确认 → 进入战斗后确认右上角 A 自动战斗已开启（未开启/点空则重试）→
胜利后确认 → 回到竞技场大厅 → 读取左上角剩余票数，循环直到票为 0 → 返回主大厅。

画面坐标基于 1280×720 逻辑分辨率；模板位于 images/arena/。
"""
from __future__ import annotations

import json
import logging
import re
import sys
import time
from datetime import date
from pathlib import Path
from typing import Dict, Optional, Tuple

import cv2
import numpy as np

logger = logging.getLogger(__name__)


def get_resource_root() -> Path:
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
    return Path(__file__).resolve().parent.parent


class ArenaBot:
    """清空竞技场票：只打 NPC、按位置选第 1 个配队、自动战斗。"""

    LOGICAL_W, LOGICAL_H = 1280, 720
    ASSET_DIR = "images/arena"

    # 大厅 NPC 对战页
    NPC_ROWS = (225, 355, 480)
    NPC_SELECT_X = 470
    CHALLENGE_BTN = (640, 662)
    CHALLENGE_ROI = (525, 636, 758, 688)  # x1,y1,x2,y2
    # 顶部资源栏整体右对齐，金币/钻石位数变化会把票数图标挤到不同横坐标；
    # 用足以覆盖两种布局的宽区域，再从 OCR 文本里找 “N/5” 票数片段。
    FLAG_OCR_ROI = (380, 0, 720, 65)

    # 购买旗帜弹窗（友情点 100 → 5 张，每日一次；右侧是 30 天空石 → 5 张）
    FLAG_PLUS_BTN = (533, 28)
    BUY_FRIEND_OPTION = (510, 360)
    BUY_CONFIRM_BTN = (749, 548)
    BUY_CANCEL_BTN = (532, 548)
    FRIEND_OPTION_ROI = (380, 300, 625, 452)
    SKYSTONE_OPTION_ROI = (650, 300, 905, 452)

    # 编队页
    TEAM_START_BTN = (850, 662)
    POPUP_CONFIRM_BTN = (640, 553)
    PRESET_X = 90
    PRESET2_Y = 166
    PRESET_FIRST_Y = 100
    PRESET_N_TOP_Y = 220
    PRESET_N_STEP = 52

    # 主大厅 / 竞技场入口
    HOME_REVEAL_BTN = (640, 360)   # 主大厅闲置后 UI 会淡出，轻点空白处显示菜单
    HOME_ARENA_BTN = (1200, 390)   # 主大厅右侧「竞技场」
    ARENA_MODE_CARD = (460, 640)   # 竞技场模式选择页中间的「竞技场」卡片
    ARENA_NPC_TAB = (1080, 226)    # 竞技场页面右侧「NPC对战」分页
    WEEKLY_REWARD_LEFT = (560, 400)    # 每周排名选择奖励：左侧钻石
    WEEKLY_REWARD_CLAIM = (640, 535)   # 「领取选择的奖励」
    QUICK_SWEEP_TOGGLE = (956, 664)    # 编队页右下角闪电：快速扫荡/快速对战开关

    # 战斗页
    AUTO_BTN = (1125, 30)
    RESULT_CONFIRM_BTN = (1168, 657)
    BACK_BTN = (40, 30)
    ARENA_CARD = (450, 610)

    LOBBY_THRESHOLD = 0.80
    HOME_LOBBY_THRESHOLD = 0.75
    HOME_UI_THRESHOLD = 0.80
    ARENA_SELECT_THRESHOLD = 0.85
    ARENA_NPC_TAB_THRESHOLD = 0.85
    WEEKLY_REWARD_THRESHOLD = 0.85
    QUICK_SWEEP_THRESHOLD = 0.85
    AUTO_OFF_CONFIRM_FRAMES = 3     # 连续 3 帧都识别为“A 未开启”才点击，避免误关已开启的自动战斗
    AUTO_TAP_COOLDOWN = 1.2
    VICTORY_THRESHOLD = 0.80
    TEAM_SCREEN_THRESHOLD = 0.85
    POPUP_THRESHOLD = 0.90
    BATTLE_MARK_THRESHOLD = 0.75
    AUTO_OFF_THRESHOLD = 0.80
    CHALLENGE_GREEN_FRACTION = 0.08
    BUY_POPUP_THRESHOLD = 0.85
    FRIEND_OPTION_YELLOW_FRACTION = 0.015

    def __init__(self, adb_controller, preset_index: int = 1, max_battles: int = 0,
                 debug_mode: bool = False, runtime_dir=None, base_dir: Optional[str] = None,
                 use_friend_flags: bool = False, daily_state_path=None):
        self.adb = adb_controller
        self.preset_index = max(1, int(preset_index))
        self.max_battles = max(0, int(max_battles))  # 0 = 直到票清空
        self.use_friend_flags = bool(use_friend_flags)
        self.debug_mode = debug_mode
        self.resource_dir = Path(base_dir) if base_dir else get_resource_root()
        self.runtime_dir = Path(runtime_dir) if runtime_dir else get_resource_root() / "logs"
        self.runtime_dir.mkdir(parents=True, exist_ok=True)
        self.daily_state_path = (Path(daily_state_path) if daily_state_path
                                 else self.runtime_dir / "arena_daily_flags.json")

        self.user_action = None
        self.paused = False
        self._templates: Dict[str, np.ndarray] = {}
        self._ocr = None
        self._last_flag_token_x: Optional[int] = None
        self._buy_popup_cancelled = False
        self.stats = {
            "battles_started": 0,
            "battles_won": 0,
            "battles_finished": 0,
            "remaining_flags": None,
            "max_flags": None,
            "friend_flags_bought": 0,
            "start_time": None,
            "end_time": None,
            "elapsed_time": 0,
            "status": "running",
            "reason": "",
        }
        self.last_screen: Optional[np.ndarray] = None

    # ------------------------------------------------------------------ helpers
    def _template(self, name: str) -> Optional[np.ndarray]:
        if name not in self._templates:
            path = self.resource_dir / self.ASSET_DIR / name
            try:
                data = np.fromfile(str(path), dtype=np.uint8)
                self._templates[name] = cv2.imdecode(data, cv2.IMREAD_UNCHANGED)
            except Exception as exc:
                logger.error("加载竞技场模板失败 %s: %s", name, exc)
                self._templates[name] = None
        return self._templates[name]

    def _match(self, screen: np.ndarray, name: str, shape_only: bool = False) -> float:
        template = self._template(name)
        if template is None or screen is None:
            return 0.0
        try:
            if shape_only:
                gray = cv2.cvtColor(screen[:, :, :3], cv2.COLOR_BGR2GRAY)
                ref = cv2.cvtColor(template[:, :, :3], cv2.COLOR_BGR2GRAY)
                mask = template[:, :, 3] if template.shape[2] == 4 else None
                scores = cv2.matchTemplate(gray, ref, cv2.TM_CCOEFF_NORMED, mask=mask)
            elif template.shape[2] == 4:
                scores = cv2.matchTemplate(screen[:, :, :3], template[:, :, :3], cv2.TM_CCOEFF_NORMED,
                                           mask=template[:, :, 3])
            else:
                scores = cv2.matchTemplate(screen[:, :, :3], template[:, :, :3], cv2.TM_CCOEFF_NORMED)
            scores = np.nan_to_num(scores, nan=-1.0, posinf=-1.0, neginf=-1.0)
            return float(scores.max())
        except Exception as exc:
            logger.debug("模板匹配异常 %s: %s", name, exc)
            return 0.0

    def _is_lobby(self, screen: np.ndarray) -> bool:
        return self._match(screen, "lobby_header.png") >= self.LOBBY_THRESHOLD

    def _is_home_lobby(self, screen: np.ndarray) -> bool:
        """主大厅背景或稳定菜单图标；兼容已经更换的大厅主题。"""
        return (self._match(screen, "home_lobby_bg.png") >= self.HOME_LOBBY_THRESHOLD
                or self._match(screen, "home_lobby_bg_alt.png") >= 0.85
                or self._match(screen, "home_lobby_ui.png") >= self.HOME_UI_THRESHOLD)

    def _is_home_ui(self, screen: np.ndarray) -> bool:
        """主大厅右侧/左侧菜单图标可见（UI 没淡出）。"""
        return self._match(screen, "home_lobby_ui.png") >= self.HOME_UI_THRESHOLD

    def _is_arena_select(self, screen: np.ndarray) -> bool:
        """竞技场模式选择页（征召/竞技场/世界竞技场/锦标赛四张卡片）。"""
        # 周日结算维护时「竞技场」卡片上的段位徽章会换成“每周结算进行中”，
        # 入口仍是同一张模式卡片；两种标志任一命中都算已进入模式选择页。
        return (self._match(screen, "arena_select_mark.png") >= self.ARENA_SELECT_THRESHOLD
                or self._match(screen, "arena_maintenance_mark.png") >= self.ARENA_SELECT_THRESHOLD)

    def _is_weekly_reward(self, screen: np.ndarray) -> bool:
        """每周一竞技场首次进入时的「每周排名选择奖励」弹窗。"""
        return self._match(screen, "arena_weekly_reward_mark.png") >= self.WEEKLY_REWARD_THRESHOLD

    def _is_quick_sweep_on(self, screen: np.ndarray) -> bool:
        """编队页右下角闪电图标高亮（快速扫荡/快速对战开启）。"""
        return self._match(screen, "arena_quick_sweep_on.png") >= self.QUICK_SWEEP_THRESHOLD

    def _is_arena_tab(self, screen: np.ndarray) -> bool:
        """国服新版竞技场页面（右侧有「交战对手 / NPC对战」分页图标）。"""
        return self._match(screen, "npc_tab_icon.png") >= self.ARENA_NPC_TAB_THRESHOLD

    def _is_team_screen(self, screen: np.ndarray) -> bool:
        return self._match(screen, "team_start_btn.png") >= self.TEAM_SCREEN_THRESHOLD

    def _is_popup(self, screen: np.ndarray) -> bool:
        return self._match(screen, "popup_confirm_btn.png") >= self.POPUP_THRESHOLD

    def _is_battle(self, screen: np.ndarray) -> bool:
        return self._match(screen, "battle_ui_mark.png", shape_only=True) >= self.BATTLE_MARK_THRESHOLD

    def _is_auto_off(self, screen: np.ndarray) -> bool:
        return self._match(screen, "battle_auto_a.png", shape_only=True) >= self.AUTO_OFF_THRESHOLD

    def _is_victory(self, screen: np.ndarray) -> bool:
        return self._match(screen, "victory.png") >= self.VICTORY_THRESHOLD

    def _challenge_enabled(self, screen: np.ndarray) -> bool:
        x1, y1, x2, y2 = self.CHALLENGE_ROI
        roi = screen[y1:y2, x1:x2]
        if roi.size == 0:
            return False
        hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
        mask = ((hsv[:, :, 0] > 35) & (hsv[:, :, 0] < 85) & (hsv[:, :, 1] > 80) & (hsv[:, :, 2] > 80))
        return float(mask.mean()) >= self.CHALLENGE_GREEN_FRACTION

    # ------------------------------------------------------------------ capture
    def _capture(self) -> Optional[np.ndarray]:
        try:
            frame = self.adb.capture_frame()
        except Exception as exc:
            logger.warning("抓屏失败: %s", exc)
            return None
        if frame is None or getattr(frame, "size", 0) == 0:
            return None
        if frame.shape[1] != self.LOGICAL_W or frame.shape[0] != self.LOGICAL_H:
            frame = cv2.resize(frame, (self.LOGICAL_W, self.LOGICAL_H), interpolation=cv2.INTER_AREA)
        self.last_screen = frame
        return frame

    def _save_failure(self, tag: str) -> None:
        if self.last_screen is None:
            return
        try:
            path = self.runtime_dir / f"arena_fail_{tag}.png"
            ok, buf = cv2.imencode(".png", self.last_screen)
            if ok:
                path.write_bytes(buf.tobytes())
                logger.info("失败画面已保存: %s", path)
        except Exception:
            pass

    def _tap(self, x: int, y: int, label: str = "", delay: float = 0.35) -> bool:
        if self.user_action == "stop":
            return False
        if label:
            logger.info("点击 %s (%d, %d)", label, x, y)
        try:
            result = self.adb.tap(int(x), int(y), delay=delay)
        except Exception as exc:
            logger.warning("点击失败 (%d,%d): %s", x, y, exc)
            return False
        return result is not False

    # ------------------------------------------------------------------ OCR
    def _read_flags(self, screen: Optional[np.ndarray]) -> Optional[Tuple[int, int]]:
        """OCR 大厅左上角 “N/5” 票数；失败返回 None。"""
        if screen is None:
            return None
        self._last_flag_token_x = None
        try:
            if self._ocr is None:
                from rapidocr_onnxruntime import RapidOCR
                self._ocr = RapidOCR(intra_op_num_threads=2, inter_op_num_threads=2)
            x1, y1, x2, y2 = self.FLAG_OCR_ROI
            crop = screen[y1:y2, x1:x2]
            crop = cv2.resize(crop, None, fx=4, fy=4, interpolation=cv2.INTER_CUBIC)
            rows, _ = self._ocr(crop)
            entries = []
            for row in rows or []:
                text = str(row[1]).replace(" ", "")
                try:
                    box = row[0]
                    left = min(float(point[0]) for point in box)
                    entries.append((left, text))
                except Exception:
                    entries.append((float("inf"), text))
            for left, text in sorted(entries, key=lambda item: item[0]):
                m = re.search(r"(\d+)\s*/\s*(\d+)", text)
                if not m:
                    continue
                try:
                    self._last_flag_token_x = int(round(x1 + left / 4.0))
                except Exception:
                    pass
                return int(m.group(1)), int(m.group(2))
            # 某些分辨率下 OCR 会把“0”和“/5”拆成相邻两块，再按横坐标拼一次。
            joined = "".join(text for _, text in sorted(entries, key=lambda item: item[0]))
            m = re.search(r"(\d+)\s*/\s*(\d+)", joined)
            if m:
                return int(m.group(1)), int(m.group(2))
        except Exception as exc:
            logger.debug("读取票数失败: %s", exc)
        return None

    # ------------------------------------------------------------------ control
    def _wait_if_paused(self) -> bool:
        while self.paused:
            if self.user_action == "stop":
                return False
            time.sleep(0.1)
        return self.user_action != "stop"

    def _sleep(self, seconds: float) -> bool:
        end = time.time() + seconds
        while time.time() < end:
            if self.user_action == "stop":
                return False
            if self.paused:
                if not self._wait_if_paused():
                    return False
            time.sleep(min(0.1, max(0.0, end - time.time())))
        return self.user_action != "stop"

    def set_user_action(self, action: str):
        if action == "pause":
            self.paused = True
            logger.info("收到暂停请求，竞技场清票将在当前等待点暂停")
        elif action == "resume":
            self.paused = False
            self.user_action = None
            logger.info("已恢复竞技场清票")
        elif action == "stop":
            self.user_action = "stop"
            self.paused = False
            logger.info("收到停止请求，竞技场清票将在当前步骤后停止")

    def get_stats(self) -> Dict:
        return dict(self.stats)

    def _finish(self, status: str, reason: str = "") -> Dict:
        self.stats["status"] = status
        self.stats["reason"] = reason
        if self.stats.get("start_time") and not self.stats.get("end_time"):
            self.stats["end_time"] = time.time()
            self.stats["elapsed_time"] = int(self.stats["end_time"] - self.stats["start_time"])
        return dict(self.stats)

    # ------------------------------------------------------------------ steps
    def _wait_for(self, predicate, timeout: float, interval: float = 0.4):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if not self._sleep(interval):
                return None
            screen = self._capture()
            if screen is not None and predicate(screen):
                return screen
        return None

    def _go_home_lobby(self, timeout: float = 26.0) -> Optional[np.ndarray]:
        """从任意菜单返回主大厅；主大厅闲置后 UI 会淡出，需要轻点空白处显示菜单。"""
        deadline = time.time() + timeout
        reveal_after = 0.0
        backs = 0
        while time.time() < deadline:
            if not self._sleep(0.35):
                return None
            screen = self._capture()
            if screen is None:
                continue
            if self._is_home_lobby(screen):
                if self._is_home_ui(screen):
                    return screen
                now = time.time()
                if now >= reveal_after:
                    logger.info("主大厅菜单已隐藏，点击空白处显示")
                    if not self._tap(*self.HOME_REVEAL_BTN, "主大厅空白处", delay=0.8):
                        return None
                    reveal_after = time.time() + 1.5
                continue
            if backs >= 5:
                break
            backs += 1
            logger.info("返回主大厅（点击左上角返回，第 %d 次）", backs)
            if not self._tap(*self.BACK_BTN, "返回", delay=1.0):
                return None
        return None

    def _enter_arena_from_home(self) -> Optional[np.ndarray]:
        """主大厅 → 右侧竞技场入口 → （旧版模式卡片 / 新版右侧分页）→ NPC 对战大厅。

        国服新版进入竞技场后默认停在「交战对手」页，必须再点右侧「NPC对战」。
        """
        current = self._capture()
        if current is not None and not self._is_lobby(current) and self._is_arena_tab(current):
            logger.info("当前已在竞技场页面，切换到右侧「NPC对战」")
            lobby = self._open_arena_npc_lobby()
            if lobby is not None:
                logger.info("已进入竞技场 NPC 对战页")
                return lobby
        home = self._go_home_lobby()
        if home is None:
            logger.warning("未找到主大厅画面")
            self._save_failure("home_lobby_not_found")
            return None
        logger.info("正在从主大厅进入竞技场")
        for attempt in range(1, 4):
            if self.user_action == "stop":
                return None
            if not self._is_home_ui(home):
                home = self._go_home_lobby(8)
                if home is None:
                    return None
            self._tap(*self.HOME_ARENA_BTN, "主大厅「竞技场」", delay=0.9)
            landed = self._wait_arena_entry_page(8.0)
            if landed is None:
                logger.info("未进入竞技场页面，重试（第 %d 次）", attempt)
                home = self._go_home_lobby(8)
                if home is None:
                    return None
                continue
            if self._is_arena_select(landed):
                # 旧版模式选择页：点「竞技场」卡片后再等 NPC 对战大厅。
                self._tap(*self.ARENA_MODE_CARD, "「竞技场」模式", delay=1.0)
                landed = self._wait_arena_entry_page(10.0)
            if landed is not None and not self._is_lobby(landed) and self._is_arena_tab(landed):
                # 新版直接落在「交战对手」页：切到「NPC对战」。
                landed = self._open_arena_npc_lobby()
            if landed is not None and self._is_lobby(landed):
                logger.info("已进入竞技场 NPC 对战页")
                return landed
            logger.info("未进入竞技场 NPC 对战页，重试（第 %d 次）", attempt)
            home = self._go_home_lobby(10)
            if home is None:
                return None
        self._save_failure("arena_entry_failed")
        return None

    def _wait_arena_entry_page(self, timeout: float) -> Optional[np.ndarray]:
        """等待进入竞技场页面；遇到每周排名选择奖励弹窗时选左侧钻石并领取。"""
        deadline = time.time() + timeout
        reward_claims = 0
        while time.time() < deadline:
            if not self._sleep(0.4):
                return None
            screen = self._capture()
            if screen is None:
                continue
            if self._is_weekly_reward(screen):
                if reward_claims >= 1:
                    return None
                reward_claims += 1
                logger.info("检测到每周排名选择奖励弹窗，选择左侧钻石并领取")
                if not self._tap(*self.WEEKLY_REWARD_LEFT, "左侧钻石奖励", delay=1.0):
                    return None
                if not self._tap(*self.WEEKLY_REWARD_CLAIM, "领取选择的奖励", delay=1.5):
                    return None
                gone_deadline = time.time() + 8.0
                while time.time() < gone_deadline:
                    if not self._sleep(0.4):
                        return None
                    screen = self._capture()
                    if screen is not None and not self._is_weekly_reward(screen):
                        break
                else:
                    return None
                deadline = time.time() + timeout
                continue
            if self._is_arena_select(screen) or self._is_arena_tab(screen) or self._is_lobby(screen):
                return screen
        return None

    def _open_arena_npc_lobby(self) -> Optional[np.ndarray]:
        self._tap(*self.ARENA_NPC_TAB, "右侧「NPC对战」", delay=1.0)
        return self._wait_for(self._is_lobby, 7.0)

    def _prepare_team_screen(self, timeout: float = 10.0) -> Optional[np.ndarray]:
        """等编队页出现；若右下角闪电（快速扫荡/快速对战）开启则先关掉。"""
        screen = self._wait_for(
            lambda s: self._is_team_screen(s) or self._is_quick_sweep_on(s), timeout)
        if screen is None:
            return None
        if self._is_quick_sweep_on(screen):
            logger.info("检测到编队页右下角闪电：快速扫荡已开启，点击关闭")
            if not self._tap(*self.QUICK_SWEEP_TOGGLE, "右下角闪电（关闭快速扫荡）", delay=1.0):
                return None
            screen = self._wait_for(self._is_team_screen, 6.0)
            if screen is None:
                logger.warning("关闭快速扫荡后未确认回到「战斗开始」编队界面")
                return None
            logger.info("已关闭快速扫荡，恢复普通战斗")
        return screen

    def _finish_and_return_home(self, status: str, reason: str) -> Dict:
        logger.info("竞技场任务结束，返回主大厅")
        if self._go_home_lobby(20) is None:
            logger.warning("未能确认回到主大厅")
            self._save_failure("home_lobby_not_returned")
            reason = (reason + "；但未能返回主大厅") if reason else "未能返回主大厅"
        return self._finish(status, reason)

    def _preset_y(self, index: int) -> int:
        if index <= 1:
            return self.PRESET_FIRST_Y
        if index == 2:
            return self.PRESET2_Y
        return self.PRESET_N_TOP_Y + self.PRESET_N_STEP * (index - 3)

    def _scroll_preset_list_to_top(self) -> None:
        """把左侧编队预设列表滑回顶部，保证按位置点击时坐标稳定。"""
        for _ in range(2):
            if self.user_action == "stop":
                return
            try:
                self.adb.swipe(90, 260, 90, 660, duration=260, delay=0.25)
            except Exception as exc:
                logger.debug("滚动编队列表失败: %s", exc)
                return
            time.sleep(0.25)

    def _enter_battle(self) -> Optional[np.ndarray]:
        """在编队页选择预设、开战并处理未穿戴装备弹窗，返回进入战斗后的画面。"""
        if self._cancel_buy_popup_if_any(self._capture()):
            return None
        # 列表可能停留在上一次选择的位置（名字也可能被改），先滑回顶部再按位置点。
        self._scroll_preset_list_to_top()
        if not self._sleep(0.6):
            return None
        preset_y = self._preset_y(self.preset_index)
        logger.info("选择编队预设第 %d 位（按位置点击）", self.preset_index)
        if not self._tap(self.PRESET_X, preset_y, "编队预设", delay=0.8):
            return None
        # 等队伍切换动画结束，否则紧接着的“战斗开始”点击可能被吞掉。
        if not self._sleep(1.3):
            return None
        if not self._tap(*self.TEAM_START_BTN, "战斗开始", delay=0.8):
            return None
        deadline = time.time() + 18
        popup_taps = 0
        start_taps = 1
        last_start_tap = time.time()
        while time.time() < deadline:
            if not self._sleep(0.35):
                return None
            screen = self._capture()
            if screen is None:
                continue
            if self._cancel_buy_popup_if_any(screen):
                return None
            if self._is_popup(screen):
                if popup_taps >= 2:
                    logger.warning("未配戴装备弹窗反复出现，停止重试")
                    return None
                popup_taps += 1
                logger.info("检测到「未配戴装备的英雄」弹窗，点击确认")
                if not self._tap(*self.POPUP_CONFIRM_BTN, "弹窗确认", delay=0.9):
                    return None
                continue
            if self._is_battle(screen) and not self._is_victory(screen):
                return screen
            if (self._is_team_screen(screen) and start_taps < 3
                    and time.time() - last_start_tap >= 2.5):
                start_taps += 1
                logger.info("仍在编队页面，再次点击战斗开始（第 %d 次）", start_taps)
                self._tap(*self.TEAM_START_BTN, "战斗开始", delay=0.8)
                last_start_tap = time.time()
        logger.warning("点击战斗开始后未进入战斗画面")
        self._save_failure("battle_not_started")
        return None

    def _run_battle(self, screen: np.ndarray) -> Optional[str]:
        """执行一场战斗，返回 victory/stopped/timeout/unknown。

        自动战斗开启时右上角 A 图标的双箭头会旋转；未开启时是静止的。只在连续
        AUTO_OFF_CONFIRM_FRAMES 帧都识别为静止/未开启时才点击，点了没点上或点击
        被转场吞掉会在冷却后继续重试；已开启时不会误点把自动战斗关掉。
        """
        self.stats["battles_started"] += 1
        started_at = time.time()
        deadline = started_at + 240
        last_log = time.time()
        off_streak = 0
        auto_taps = 0
        last_auto_tap = 0.0
        while time.time() < deadline:
            if not self._sleep(0.35):
                return "stopped"
            screen = self._capture()
            if screen is None:
                continue
            if self._is_victory(screen):
                logger.info("战斗胜利")
                self.stats["battles_won"] += 1
                self.stats["battles_finished"] += 1
                self._tap(*self.RESULT_CONFIRM_BTN, "胜利确认", delay=0.8)
                return "victory"
            if self._is_battle(screen):
                if self._is_auto_off(screen):
                    off_streak += 1
                else:
                    off_streak = 0
                now = time.time()
                if (off_streak >= self.AUTO_OFF_CONFIRM_FRAMES
                        and now - last_auto_tap >= self.AUTO_TAP_COOLDOWN):
                    auto_taps += 1
                    logger.info("检测到自动战斗未开启，点击右上角 A（第 %d 次）", auto_taps)
                    if not self._tap(*self.AUTO_BTN, "自动战斗 A", delay=0.4):
                        return "stopped"
                    off_streak = 0
                    last_auto_tap = time.time()
            else:
                off_streak = 0
            if time.time() - last_log >= 15:
                logger.info("战斗中…（已等待 %d 秒）", int(time.time() - started_at))
                last_log = time.time()
        logger.warning("战斗超时（240 秒）")
        self._save_failure("battle_timeout")
        return "timeout"

    def _return_to_lobby(self) -> Optional[np.ndarray]:
        deadline = time.time() + 15
        extra_taps = 0
        while time.time() < deadline:
            if not self._sleep(0.5):
                return None
            screen = self._capture()
            if screen is None:
                continue
            if self._is_lobby(screen):
                # 给结算数据同步留一点时间，避免立刻 OCR 读到旧的票数
                self._sleep(1.0)
                settled = self._capture()
                return settled if settled is not None else screen
            if extra_taps < 2 and time.time() > deadline - 10:
                extra_taps += 1
                self._tap(*self.RESULT_CONFIRM_BTN, "确认", delay=0.5)
        self._save_failure("lobby_not_returned")
        return None

    # ------------------------------------------------------------------ 每日友情点购票
    def _today(self) -> str:
        return date.today().isoformat()

    def _load_last_purchase_date(self) -> Optional[str]:
        try:
            if self.daily_state_path.is_file():
                data = json.loads(self.daily_state_path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    value = data.get("last_purchase_date")
                    return value if isinstance(value, str) else None
        except Exception as exc:
            logger.warning("读取每日购票记录失败: %s", exc)
        return None

    def _record_purchase_today(self) -> None:
        try:
            self.daily_state_path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "last_purchase_date": self._today(),
                "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            }
            tmp = self.daily_state_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(self.daily_state_path)
        except Exception as exc:
            logger.warning("写入每日购票记录失败: %s", exc)

    def _is_buy_popup(self, screen: np.ndarray) -> bool:
        return self._match(screen, "buy_popup_title.png") >= self.BUY_POPUP_THRESHOLD

    def _cancel_buy_popup_if_any(self, screen: Optional[np.ndarray]) -> bool:
        """0 票仍进入战斗时会弹「购买旗帜」；取消而非消耗天空石，并标记清票结束。"""
        if screen is None or not self._is_buy_popup(screen):
            return False
        logger.warning("检测到「购买旗帜」弹窗：取消购买（不消耗天空石），结束清票")
        self._tap(*self.BUY_CANCEL_BTN, "取消购买", delay=0.8)
        self._buy_popup_cancelled = True
        return True

    @staticmethod
    def _yellow_fraction(hsv: np.ndarray, roi: Tuple[int, int, int, int]) -> float:
        x1, y1, x2, y2 = roi
        region = hsv[y1:y2, x1:x2]
        if region.size == 0:
            return 0.0
        mask = ((region[:, :, 0] >= 15) & (region[:, :, 0] <= 40)
                & (region[:, :, 1] > 100) & (region[:, :, 2] > 140))
        return float(mask.mean())

    def _friendship_option_selected(self, screen: Optional[np.ndarray]) -> bool:
        """弹窗里黄色高亮框在左侧“友情点”选项上才算选中，避免误用天空石。"""
        if screen is None:
            return False
        hsv = cv2.cvtColor(screen, cv2.COLOR_BGR2HSV)
        left = self._yellow_fraction(hsv, self.FRIEND_OPTION_ROI)
        right = self._yellow_fraction(hsv, self.SKYSTONE_OPTION_ROI)
        logger.debug("购票弹窗高亮：友情点 %.4f / 天空石 %.4f", left, right)
        return left >= self.FRIEND_OPTION_YELLOW_FRACTION and left > right

    def _buy_friend_flags(self, screen: np.ndarray) -> Optional[np.ndarray]:
        """在 0/5 时打开购票弹窗，只用友情点买 5 张票。返回购买后的画面或 None。"""
        logger.info("票数为 0，打开购票弹窗（使用友情点 100 → 5 张，每日一次）")
        if self._is_buy_popup(screen):
            popup = screen
        else:
            if not self._tap(*self._flag_plus_point(), "票数 + 号", delay=1.0):
                return None
            popup = self._wait_for(self._is_buy_popup, 6)
            if popup is None:
                logger.warning("未打开购买旗帜弹窗")
                self._save_failure("buy_popup_not_opened")
                return None
        # 点左侧友情点选项，并确认黄色高亮确实在左侧；若不是则取消，绝不购买天空石选项。
        self._tap(*self.BUY_FRIEND_OPTION, "友情点购票选项", delay=0.5)
        screen = self._capture()
        if not self._friendship_option_selected(screen):
            logger.warning("友情点购票选项不可用或未被选中（可能今日已购买过）；取消购买，避免误用天空石")
            self._save_failure("friend_option_unavailable")
            self._tap(*self.BUY_CANCEL_BTN, "取消购买", delay=0.5)
            return None
        if not self._tap(*self.BUY_CONFIRM_BTN, "购买", delay=1.2):
            return None
        deadline = time.time() + 15
        while time.time() < deadline:
            if not self._sleep(0.8):
                return None
            screen = self._capture()
            if screen is None:
                continue
            if self._is_buy_popup(screen):
                continue
            flags = self._read_flags(screen)
            if flags is not None and flags[0] > 0:
                self.stats["friend_flags_bought"] = 1
                self.stats["remaining_flags"], self.stats["max_flags"] = flags
                self._record_purchase_today()
                logger.info("友情点购买成功，当前票数：%d/%d", flags[0], flags[1])
                return screen
        logger.warning("点击购买后 15 秒内未确认票数增加")
        self._save_failure("buy_friend_flags_failed")
        return None

    def _flag_plus_point(self) -> Tuple[int, int]:
        """“+”号跟随票数图标位置（顶部资源栏会随金币位数左右偏移）。"""
        x = self._last_flag_token_x
        if x is None:
            return self.FLAG_PLUS_BTN
        return (int(x - 5), 22)

    def _select_available_npc(self) -> Optional[np.ndarray]:
        for index, y in enumerate(self.NPC_ROWS, start=1):
            # 点 NPC 名称区域选择该行；点中间的头像会打开英雄详情而不是选中对手。
            if not self._tap(self.NPC_SELECT_X, y, f"NPC 第 {index} 行", delay=0.55):
                return None
            screen = self._capture()
            if screen is not None and self._challenge_enabled(screen):
                logger.info("NPC 第 %d 行可挑战", index)
                return screen
            logger.info("NPC 第 %d 行不可挑战，尝试下一行", index)
        return None

    def _try_refresh_npc_list(self) -> Optional[np.ndarray]:
        """三个 NPC 都打完后重新进入竞技场，看列表是否刷新。"""
        logger.info("三个 NPC 均不可挑战，尝试退出并重新进入竞技场刷新列表")
        self._tap(*self.BACK_BTN, "返回", delay=1.5)
        self._tap(*self.ARENA_CARD, "竞技场", delay=2.5)
        screen = self._capture()
        if screen is not None and self._is_lobby(screen):
            return screen
        return None

    def run(self) -> Dict:
        self.stats["start_time"] = time.time()
        logger.info("竞技场清票开始：只打 NPC，配队按位置选第 %d 位", self.preset_index)

        screen = self._capture()
        if screen is None:
            return self._finish("failed", "无法抓取游戏画面，请确认 ADB 连接")
        if not self._is_lobby(screen):
            logger.info("当前不在竞技场 NPC 对战页，自动从主大厅进入竞技场")
            screen = self._enter_arena_from_home()
            if screen is None:
                if self.user_action == "stop":
                    return self._finish("stopped", "用户停止")
                return self._finish("failed", "无法从主大厅进入竞技场 NPC 对战页")

        flags = self._read_flags(screen)
        if flags is not None:
            self.stats["remaining_flags"], self.stats["max_flags"] = flags
            logger.info("当前竞技场票数：%d/%d", flags[0], flags[1])

        while True:
            if not self._wait_if_paused():
                return self._finish("stopped", "用户停止")
            if self.max_battles and self.stats["battles_finished"] >= self.max_battles:
                return self._finish_and_return_home(
                    "limit", f"已达到设定的最大战斗场数 {self.max_battles}")

            screen = self._capture()
            if screen is None:
                return self._finish("failed", "抓屏失败")
            if not self._is_lobby(screen):
                screen = self._wait_for(self._is_lobby, 5)
                if screen is None:
                    self._save_failure("lost_lobby")
                    return self._finish("failed", "等待竞技场大厅画面超时")

            # 票数为 0 时：勾选了每日友情点购票且今天还没买过，就先买 5 张再继续。
            flags_now = self._read_flags(screen)
            if flags_now is not None:
                self.stats["remaining_flags"], self.stats["max_flags"] = flags_now
                if flags_now[0] <= 0:
                    if not self.use_friend_flags:
                        return self._finish_and_return_home("cleared", "竞技场票已为 0")
                    today = self._today()
                    if self._load_last_purchase_date() == today:
                        logger.info("票数为 0；今日（%s）已购买过旗帜，不再重复购买", today)
                        return self._finish_and_return_home("cleared", "竞技场票已为 0（今日已购买过）")
                    bought_screen = self._buy_friend_flags(screen)
                    if bought_screen is None:
                        if self.user_action == "stop":
                            return self._finish("stopped", "用户停止")
                        return self._finish("failed", "票数为 0，友情点购买旗帜失败（可能今日已购买或友情点不足）")
                    flags_now = self._read_flags(bought_screen)
                    if flags_now is None or flags_now[0] <= 0:
                        self._save_failure("buy_flags_not_reflected")
                        return self._finish("failed", "购买旗帜后票数未增加")
                    self.stats["remaining_flags"], self.stats["max_flags"] = flags_now
                    logger.info("使用友情点购买 5 张票后继续清票，当前票数：%d/%d", flags_now[0], flags_now[1])

            selected = self._select_available_npc()
            if selected is None:
                refreshed = self._try_refresh_npc_list()
                if refreshed is not None:
                    selected = self._select_available_npc()
                if selected is None:
                    flags = self._read_flags(self._capture())
                    if flags is not None and flags[0] <= 0:
                        return self._finish_and_return_home("cleared", "竞技场票已清空")
                    if flags is not None:
                        self.stats["remaining_flags"], self.stats["max_flags"] = flags
                    self._save_failure("no_available_npc")
                    return self._finish("failed", "没有可挑战的 NPC，但票数仍大于 0")

            if not self._tap(*self.CHALLENGE_BTN, "挑战", delay=0.6):
                return self._finish("stopped", "用户停止")

            self._buy_popup_cancelled = False
            team_screen = self._prepare_team_screen(10)
            if team_screen is None:
                self._save_failure("team_screen_timeout")
                return self._finish("failed", "未进入编队页面（或快速扫荡关闭失败）")
            if self._cancel_buy_popup_if_any(team_screen):
                return self._finish_and_return_home(
                    "cleared", "票数为 0，检测到购买旗帜弹窗，已取消购买")
            battle_screen = self._enter_battle()
            if battle_screen is None:
                if self.user_action == "stop":
                    return self._finish("stopped", "用户停止")
                if self._buy_popup_cancelled:
                    return self._finish_and_return_home(
                        "cleared", "票数为 0，检测到购买旗帜弹窗，已取消购买")
                return self._finish("failed", "未能进入战斗（编队/弹窗处理失败）")

            result = self._run_battle(battle_screen)
            if result == "stopped":
                return self._finish("stopped", "用户停止")
            if result == "timeout":
                return self._finish("failed", "战斗超时未结束")
            if result != "victory":
                return self._finish("failed", "战斗结果异常")

            lobby = self._return_to_lobby()
            if lobby is None:
                if self.user_action == "stop":
                    return self._finish("stopped", "用户停止")
                return self._finish("failed", "战斗后未返回竞技场大厅")

            previous = self.stats.get("remaining_flags")
            flags = self._read_flags(lobby)
            # 票数可能比结算画面晚一拍更新：若与战斗前相同，稍等后重读两次
            for _ in range(2):
                if flags is None or previous is None or flags[0] != previous:
                    break
                if not self._sleep(1.5):
                    return self._finish("stopped", "用户停止")
                screen = self._capture()
                if screen is not None:
                    flags = self._read_flags(screen)
            if flags is not None:
                self.stats["remaining_flags"], self.stats["max_flags"] = flags
                logger.info("战斗结束，当前竞技场票数：%d/%d", flags[0], flags[1])
                if flags[0] <= 0:
                    logger.info("竞技场票已清空（回到循环顶部决定是否每日购票）")
            else:
                logger.warning("票数识别失败，继续按 NPC 可挑战状态循环")
