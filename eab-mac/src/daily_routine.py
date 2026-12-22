"""按任务顺序执行 EAB 现有功能：唤醒 → 现有 bot → 返回大厅 → 下一个任务。"""
from __future__ import annotations

import copy
import logging
import threading
import time
from pathlib import Path
from typing import Callable, Optional

from .game_launcher import GameLauncher, GAME_PACKAGES, TASK_LABELS
from .local_bluestacks import open_local_bluestacks

logger = logging.getLogger(__name__)

# 默认顺序；用户可在每日任务的 daily.order 中自定义。
TASK_ORDER = ("bluestacks", "wake", "shop", "penguin", "chaos", "arena", "event")
TASK_DESCRIPTIONS = {
    "bluestacks": "先让路检查 MAA 等占用；空闲才打开本机 BlueStacks 并等待 ADB 就绪，被占用则报错退出",
    "wake": "从模拟器启动游戏，处理登录公告，确认主大厅可用",
    "shop": "前往秘密商店，按本页设置刷新并购买",
    "penguin": "前往精灵之森 → 成长祭坛，按周期购买企鹅",
    "chaos": "前往次元探查，按目标次数自动探索",
    "arena": "进入竞技场，按编队预设清票",
    "event": "打开阿蒂娜的铁匠之路，持续挂机直到手动停止",
}
# 不会自行结束的任务：适合放在队列末尾，调用方停止后才继续。
CONTINUOUS_TASKS = ("event",)


def normalize_order(order=None) -> list[str]:
    """清洗自定义顺序：去重、忽略未知项，并把遗漏的任务按默认顺序补到末尾。"""
    result = []
    for task_id in order or ():
        if task_id in TASK_LABELS and task_id not in result:
            result.append(task_id)
    if "bluestacks" not in result:
        # 新加的「打开本机 BlueStacks」必须排在启动游戏之前。
        result.insert(0, "bluestacks")
    result.extend(task_id for task_id in TASK_ORDER
                  if task_id not in result and task_id != "bluestacks")
    return result


def enabled_tasks(config: dict) -> list[str]:
    """按 daily.order 的顺序返回已启用的任务 id；未配置时使用默认顺序。"""
    daily = (config or {}).get("daily") or {}
    flags = daily.get("tasks") or {}
    return [task_id for task_id in normalize_order(daily.get("order"))
            if bool(flags.get(task_id))]


class DailyRoutine:
    """串行任务队列；同时充当 SessionEngine 的当前控制句柄。"""

    CRASH_POLL_SECONDS = 1.5
    CRASH_MISSES = 3
    RECOVERY_RETRY_SECONDS = 5.0

    def __init__(self, adb, resource_root, config: dict,
                 build_bot: Callable[[str], tuple], *,
                 tasks: Optional[list[str]] = None,
                 launcher: Optional[GameLauncher] = None,
                 launcher_factory: Optional[Callable[[], GameLauncher]] = None,
                 on_adb_ready: Optional[Callable[[object], None]] = None,
                 runtime_dir=None):
        self.adb = adb
        self._on_adb_ready = on_adb_ready
        self.resource_root = Path(resource_root)
        self.config = copy.deepcopy(config or {})
        self.build_bot = build_bot
        chosen = list(dict.fromkeys(tasks)) if tasks is not None else enabled_tasks(self.config)
        unknown = [task_id for task_id in chosen if task_id not in TASK_ORDER]
        if unknown:
            raise ValueError("未知每日任务: " + ", ".join(unknown))
        self.tasks = [
            {"id": task_id, "label": TASK_LABELS[task_id],
             "description": TASK_DESCRIPTIONS[task_id], "status": "pending",
             "detail": "", "duration": 0.0, "stats": {}}
            for task_id in chosen
        ]
        self._action: Optional[str] = None
        self._child = None
        self._status = "running"
        self._current: Optional[str] = None
        self._started = 0.0
        self._finished = 0.0
        self.restarts = 0
        self._game_lost = threading.Event()
        self._recovering = False
        self._watchdog_stop = threading.Event()
        self._watchdog = None
        self._crash_poll = self.CRASH_POLL_SECONDS
        self._crash_misses = self.CRASH_MISSES
        self._recovery_retry = self.RECOVERY_RETRY_SECONDS
        if launcher is not None:
            self._launcher = launcher
        elif launcher_factory is not None:
            self._launcher = launcher_factory()
        else:
            daily_cfg = self.config.get("daily") or {}
            self._launcher = GameLauncher(
                adb, self.resource_root, package=str(daily_cfg.get("package") or ""),
                runtime_dir=runtime_dir,
            )

    # ---------------------------------------------------------------- control
    def set_user_action(self, action: str) -> None:
        self._action = None if action == "resume" else action
        child = self._child
        if child is not None:
            try:
                child.set_user_action(action)
            except Exception as exc:
                logger.warning("向当前任务传递操作失败: %s", exc)

    @property
    def paused(self) -> bool:
        return self._action == "pause" or bool(getattr(self._child, "paused", False))

    @property
    def can_bootstrap_adb(self) -> bool:
        """首个任务是 BlueStacks 时，允许尚未连接 ADB 就启动每日队列。"""
        return bool(self.tasks and self.tasks[0]["id"] == "bluestacks")

    def _wait_if_paused(self) -> bool:
        while self._action == "pause":
            time.sleep(0.1)
        return self._action != "stop"

    def _set_child(self, child) -> None:
        self._child = child
        if child is not None and self._action == "pause":
            child.set_user_action("pause")

    def _sync_launcher(self) -> None:
        self._launcher.set_user_action("resume" if self._action is None else self._action)

    def get_stats(self) -> dict:
        done = sum(1 for task in self.tasks if task["status"] == "done")
        elapsed = (self._finished or time.monotonic()) - self._started if self._started else 0.0
        return {
            "status": self._status,
            "current": self._current,
            "done": done,
            "total": len(self.tasks),
            "elapsed_time": round(max(0.0, elapsed), 1),
            "tasks": copy.deepcopy(self.tasks),
            "restarts": self.restarts,
        }

    # ------------------------------------------------------------------ running
    def _run_one(self, task_id: str):
        self._sync_launcher()
        if task_id == "bluestacks":
            result = open_local_bluestacks(self.adb, should_stop=lambda: self._action == "stop")
            if (isinstance(result, dict)
                    and str(result.get("status") or "").lower() == "completed"
                    and self._on_adb_ready is not None):
                try:
                    self._on_adb_ready(self.adb)
                except Exception as exc:
                    logger.exception("ADB 自动连接确认失败")
                    return {"status": "failed", "reason": f"ADB 自动连接确认失败: {exc}"}
            return result
        if task_id == "wake":
            self._set_child(self._launcher)
            try:
                return self._launcher.run()
            finally:
                self._set_child(None)

        if not self._launcher.navigate(task_id):
            if self._action == "stop":
                return {"status": "stopped", "reason": "用户停止"}
            return {"status": "failed", "reason": "前往起始画面的导航失败"}

        bot, call = self.build_bot(task_id)
        if bot is None:
            raise ValueError(f"无法创建任务: {task_id}")
        self._set_child(bot)
        try:
            return call() or {}
        finally:
            self._set_child(None)

    def _is_continuous(self, task_id: str) -> bool:
        if task_id in CONTINUOUS_TASKS:
            return True
        return task_id == "shop" and bool((self.config.get("shop") or {}).get("natural_refresh"))

    # ------------------------------------------------------- crash supervision
    def _is_game_package(self, package: str) -> bool:
        expected = str(getattr(self._launcher, "package", "") or "").strip()
        if expected:
            return package == expected
        return (package in GAME_PACKAGES or "epicseven" in package.lower()
                or "epic7" in package.lower())

    def _game_foreground(self) -> bool:
        checker = getattr(self.adb, "foreground_package", None)
        if not callable(checker):
            return True
        try:
            package = checker()
        except Exception as exc:
            logger.debug("查询游戏前台状态失败: %s", exc)
            return True
        # Unknown output must not cause a spurious relaunch.
        if not package:
            return True
        return self._is_game_package(package)

    def _start_watchdog(self) -> None:
        if not callable(getattr(self.adb, "foreground_package", None)):
            return

        def watch():
            misses = 0
            while not self._watchdog_stop.wait(self._crash_poll):
                if self._recovering or self._game_lost.is_set():
                    misses = 0
                    continue
                if self._action in ("stop", "pause") or self._current in ("wake", "bluestacks"):
                    misses = 0
                    continue
                if self._game_foreground():
                    misses = 0
                    continue
                misses += 1
                if misses < self._crash_misses:
                    continue
                misses = 0
                logger.warning("检测到游戏不在前台（疑似闪退），停止当前任务并准备重启")
                self._game_lost.set()
                for child in (self._child, self._launcher):
                    if child is None:
                        continue
                    try:
                        child.set_user_action("stop")
                    except Exception as exc:
                        logger.debug("传递闪退停止信号失败: %s", exc)

        self._watchdog = threading.Thread(
            target=watch, name="daily-game-watchdog", daemon=True)
        self._watchdog.start()

    def _stop_watchdog(self) -> None:
        self._watchdog_stop.set()
        thread = self._watchdog
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=2.0)
        self._watchdog = None

    def _recover_game(self) -> bool:
        """Relaunch the game and enter the lobby; returns False only on user stop."""
        logger.warning("游戏已闪退或不在前台，重新启动游戏并准备接续每日队列")
        self._recovering = True
        self._game_lost.clear()
        try:
            while self._action != "stop":
                self._sync_launcher()
                self._set_child(self._launcher)
                try:
                    result = self._launcher.run() or {}
                except Exception as exc:
                    logger.exception("重新启动游戏失败")
                    result = {"status": "failed", "reason": str(exc)}
                finally:
                    self._set_child(None)
                if self._action == "stop":
                    return False
                if result.get("status") == "completed":
                    self.restarts += 1
                    logger.info("游戏已重新启动并回到主大厅（第 %d 次接续），继续未完成的每日任务",
                                self.restarts)
                    return True
                logger.warning("重新启动游戏未成功: %s；%s 秒后重试",
                               result.get("reason") or result.get("status"),
                               self._recovery_retry)
                deadline = time.monotonic() + self._recovery_retry
                while time.monotonic() < deadline:
                    if not self._wait_if_paused():
                        return False
                    time.sleep(0.1)
            return False
        finally:
            self._recovering = False
            self._game_lost.clear()

    @staticmethod
    def _compact_stats(result) -> dict:
        if not isinstance(result, dict):
            return {}
        compact = {}
        for key, value in result.items():
            if key in ("status", "reason") or isinstance(value, (str, int, float, bool)) or value is None:
                compact[key] = value
        return compact

    def run(self) -> dict:
        self._started = time.monotonic()
        self._status = "running"
        self._watchdog_stop.clear()
        self._game_lost.clear()
        if not self.tasks:
            self._status = "failed"
            self._finished = time.monotonic()
            logger.error("每日任务未勾选任何任务")
            return self.get_stats()
        logger.info("每日任务开始，共 %d 项: %s", len(self.tasks),
                    " → ".join(task["label"] for task in self.tasks))
        self._start_watchdog()
        try:
            index = 0
            while index < len(self.tasks):
                item = self.tasks[index]
                task_id = item["id"]
                if self._action == "stop" or not self._wait_if_paused():
                    self._stop_remaining(index, "用户停止")
                    self._status = "stopped"
                    break
                self._current = task_id
                item["status"] = "running"
                task_started = time.monotonic()
                logger.info("[每日任务 %d/%d] 开始: %s", index + 1, len(self.tasks), item["label"])
                try:
                    result = self._run_one(task_id)
                except Exception as exc:
                    logger.exception("每日任务执行出错: %s", item["label"])
                    result = {"status": "failed", "reason": str(exc)}
                if not isinstance(result, dict):
                    result = {}
                item["duration"] = round(time.monotonic() - task_started, 1)
                item["stats"] = self._compact_stats(result)
                status = str(result.get("status") or "completed").lower()
                reason = str(result.get("reason") or "")
                if self._action == "stop":
                    item["status"] = "stopped"
                    item["detail"] = reason or "用户停止"
                    self._stop_remaining(index + 1, "前序任务已停止")
                    self._status = "stopped"
                    logger.info("[每日任务 %d/%d] 已停止: %s", index + 1, len(self.tasks), item["label"])
                    break
                crashed = self._game_lost.is_set()
                if (not crashed and task_id != "bluestacks"
                        and status in ("failed", "error", "stopped")):
                    crashed = not self._game_foreground()
                if crashed:
                    logger.warning("游戏闪退/离开前台（%s），重启游戏后重试当前任务: %s",
                                   reason or "游戏不在前台", item["label"])
                    item["status"] = "pending"
                    item["detail"] = "游戏闪退，重启后重试本任务"
                    if not self._recover_game():
                        item["status"] = "stopped"
                        item["detail"] = "用户停止"
                        self._stop_remaining(index + 1, "用户停止")
                        self._status = "stopped"
                        break
                    continue
                if status == "stopped":
                    item["status"] = "stopped"
                    item["detail"] = reason or "用户停止"
                    self._stop_remaining(index + 1, "前序任务已停止")
                    self._status = "stopped"
                    logger.info("[每日任务 %d/%d] 已停止: %s", index + 1, len(self.tasks), item["label"])
                    break
                if status in ("failed", "error"):
                    item["status"] = "failed"
                    item["detail"] = reason or "运行失败"
                    self._stop_remaining(index + 1, "前序任务失败")
                    self._status = "failed"
                    logger.error("[每日任务 %d/%d] 失败: %s (%s)", index + 1, len(self.tasks),
                                 item["label"], item["detail"])
                    break
                item["status"] = "done"
                item["detail"] = reason
                logger.info("[每日任务 %d/%d] 完成: %s", index + 1, len(self.tasks), item["label"])
                remaining = self.tasks[index + 1:]
                if self._is_continuous(task_id):
                    if remaining:
                        for rest in remaining:
                            rest["status"] = "skipped"
                            rest["detail"] = "前序为长驻任务"
                        logger.info("%s 为长驻任务，后续任务不自动执行", item["label"])
                    self._status = "completed"
                    break
                if task_id == "bluestacks":
                    # 游戏还没启动，不需要也不能返回主大厅。
                    index += 1
                    continue
                self._sync_launcher()
                if not self._launcher.go_home():
                    if self._action == "stop":
                        self._stop_remaining(index + 1, "用户停止")
                        self._status = "stopped"
                    elif self._game_lost.is_set() or not self._game_foreground():
                        logger.warning("任务完成后返回大厅时游戏闪退，重启游戏后继续后续任务")
                        if not self._recover_game():
                            self._stop_remaining(index + 1, "用户停止")
                            self._status = "stopped"
                            break
                        index += 1
                        continue
                    else:
                        self._stop_remaining(index + 1, "无法返回主大厅")
                        self._status = "failed"
                        logger.error("任务完成但无法返回主大厅，后续任务已跳过")
                    break
                index += 1
            else:
                self._status = "completed"
        finally:
            self._current = None
            self._stop_watchdog()
            self._finished = time.monotonic()
        if self._status == "completed":
            logger.info("每日任务全部完成")
        else:
            logger.info("每日任务结束: %s", self._status)
        return self.get_stats()

    def _stop_remaining(self, start: int, detail: str) -> None:
        for rest in self.tasks[start:]:
            if rest["status"] in ("pending", "running"):
                rest["status"] = "skipped"
                rest["detail"] = detail
