"""EAB 网页服务：复用原有 bot，仅以 HTTP + 单页 HTML 替代 Tk 界面。"""
from __future__ import annotations

import argparse
import copy
import json
import logging
import os
import tempfile
import threading
import time
import uuid
from collections import defaultdict, deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from .adb_controller import ADBController
from .arena_bot import ArenaBot
from .chaos.exploration import ExplorationBot
from .chaos.observer import RecruitmentObserver
from .chaos.ui_values import DEFAULT_PRIORITIES
from .daily_routine import DailyRoutine, TASK_LABELS, TASK_ORDER, normalize_order
from .event.events.minigame import MinigameEventBot, MinigameEventConfig, load_event_config
from .gui import log_session, SessionContextFilter
from .log_i18n import translate_log_text
from .penguin_bot import PenguinBot
from .remote_script import RemoteScriptUpdater
from .secret_shop_bot import SecretShopBot
from .session_settings import (
    get_session_settings_path,
    load_session_settings_store,
    update_session_settings,
)

logger = logging.getLogger(__name__)
SESSIONS = ("session_1", "session_2")
SESSION_NAMES = {"session_1": "会话 1", "session_2": "会话 2"}
TAB_IDS = ("daily", "shop", "penguin", "chaos", "event", "arena")
SKY_STONES_PER_REFRESH = 3
DEFAULT_IP = "127.0.0.1"
DEFAULT_PORT = 8786
CLASS_NAMES = {"knight": "骑士", "warrior": "战士", "soul_weaver": "灵魂使者", "thief": "潜行者"}
ELEMENT_NAMES = {"dark": "暗", "light": "光", "forest": "自然", "fire": "火焰", "ice": "冰"}


def default_config() -> dict:
    return {
        "active_tab": "daily",
        "daily": {
            "package": "",
            "order": list(TASK_ORDER),
            "tasks": {"bluestacks": True, "wake": True, "shop": False, "penguin": False,
                      "chaos": False, "arena": False, "event": False},
        },
        "connection": {
            "backend_type": "adb", "ip": DEFAULT_IP, "port": "5555",
            "device_id": "", "debug_mode": False, "mumu_mode": False,
        },
        "shop": {
            "refresh_count": "100", "sky_stone_budget": "300", "natural_refresh": False,
            "buy_count": "3", "friendship_point": False, "play_sound": True,
            "selected_macro_id": "secret_shop",
            "thresholds": {
                "mystic_medal": "95", "covenant_bookmark": "95", "friendship_point": "95",
                "purchase_button": "92", "buy_button": "92", "refresh_button": "92",
            },
        },
        "penguin": {"cycle_count": "10", "play_sound": True},
        "chaos": {
            "target_clears": "1", "event_mode": "random", "save_unknown": False,
            "buy_future_investment": True, "play_sound": True,
            "cost_fallback": True,
            "heroes": {"knight": "ras", "warrior": "wukong", "soul_weaver": "destina", "thief": "savior_adin"},
            "rank_priorities": {"warrior": 1, "thief": 2, "knight": 3, "soul_weaver": None},
        },
        "event": {
            "bag_interval": "5", "auto_fever": True, "auto_upgrade": True,
            "upgrade_retry_sell_count": "3", "auto_challenge": True,
            "challenge_retry_upgrade_count": "1", "play_sound": True,
        },
        "arena": {
            "preset_index": "1", "max_battles": "0", "friend_flags": True, "play_sound": True,
        },
    }


def deep_merge(base: dict, extra: dict) -> dict:
    for key, value in (extra or {}).items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            deep_merge(base[key], value)
        else:
            base[key] = copy.deepcopy(value)
    return base


def atomic_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(data, stream, ensure_ascii=False, indent=2)
        os.replace(temporary, path)
    finally:
        if Path(temporary).exists():
            Path(temporary).unlink(missing_ok=True)


def as_int(value, label: str, minimum: int | None = None) -> int:
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError):
        raise ValueError(f"{label}必须是整数") from None
    if minimum is not None and number < minimum:
        raise ValueError(f"{label}不能小于 {minimum}")
    return number


def as_float(value, label: str) -> float:
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        raise ValueError(f"{label}必须是数字") from None


def json_safe(value):
    if isinstance(value, dict):
        return {str(k): json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_safe(v) for v in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


class WebLogHandler(logging.Handler):
    """收集每个会话的日志，供网页按游标拉取。"""

    def __init__(self, limit: int = 3000):
        super().__init__()
        self._lock = threading.Lock()
        self._entries = defaultdict(lambda: deque(maxlen=limit))
        self._next_id = 1

    def emit(self, record):
        try:
            session = getattr(record, "session_name", "App")
            level = record.levelname
            entry = {
                "id": 0,
                "time": time.strftime("%H:%M:%S", time.localtime(record.created)),
                "level": level,
                "session": session,
                "message": translate_log_text(record.getMessage()),
            }
            with self._lock:
                entry["id"] = self._next_id
                self._next_id += 1
                self._entries[session].append(entry)
        except Exception:
            self.handleError(record)

    def get(self, session: str, after: int = 0, limit: int = 1000) -> list[dict]:
        with self._lock:
            rows = list(self._entries[session])
            if session != "App":
                rows += list(self._entries["App"])
            rows.sort(key=lambda row: row["id"])
            if after <= 0:
                return rows[-500:]
            return [row for row in rows if row["id"] > after][-limit:]

    def clear(self):
        with self._lock:
            self._entries.clear()


class SessionEngine:
    def __init__(self, session_id, settings_path, preset_path, logs_dir, resource_root, log_handler):
        self.session_id = session_id
        self.settings_path = Path(settings_path)
        self.preset_path = Path(preset_path)
        self.logs_dir = Path(logs_dir)
        self.resource_root = Path(resource_root)
        self.runtime_dir = self.logs_dir / session_id
        self.log_handler = log_handler
        self._lock = threading.RLock()
        self.config = default_config()
        self.adb = None
        self.device_id = None
        self.bot = None
        self.thread = None
        self.running = False
        self.mode = None
        self.status = "待机"
        self.last_stats = {}
        self.last_routine = None
        self.daily = None
        self.was_stopped = False
        self._load()
        try:
            self.remote_config, _ = RemoteScriptUpdater().load_bundled()
        except Exception:
            self.remote_config = {}

    # ---------------------------------------------------------------- config
    def _load(self):
        store = load_session_settings_store(self.settings_path)
        saved = (store.get("sessions") or {}).get(self.session_id)
        if isinstance(saved, dict):
            deep_merge(self.config, saved)
        if self.config.get("active_tab") not in TAB_IDS:
            self.config["active_tab"] = "daily"
        if not isinstance(self.config.get("daily"), dict):
            self.config["daily"] = {}
        self.config["daily"]["order"] = normalize_order(
            self.config["daily"].get("order"))
        try:
            presets = json.loads(self.preset_path.read_text(encoding="utf-8"))
            saved_preset = (presets.get("sessions") or {}).get(self.session_id)
            if isinstance(saved_preset, dict):
                chaos = self.config["chaos"]
                if isinstance(saved_preset.get("heroes"), dict):
                    chaos["heroes"].update(saved_preset["heroes"])
                if isinstance(saved_preset.get("rank_priorities"), dict):
                    chaos["rank_priorities"].update(saved_preset["rank_priorities"])
                if isinstance(saved_preset.get("auto_fallback"), bool):
                    chaos["cost_fallback"] = saved_preset["auto_fallback"]
        except (OSError, ValueError):
            pass

    def update_config(self, config: dict):
        if not isinstance(config, dict):
            raise ValueError("配置格式不正确")
        with self._lock:
            if self.running:
                # Only tab selection may change while a bot is running; keep
                # the live configuration frozen until the worker exits.
                tab = config.get("active_tab")
                if tab in TAB_IDS and tab != self.config.get("active_tab"):
                    self.config["active_tab"] = tab
                    self._save()
                return copy.deepcopy(self.config)
            merged = default_config()
            deep_merge(merged, config)
            if merged.get("active_tab") not in TAB_IDS:
                merged["active_tab"] = self.config.get("active_tab", "arena")
            if not isinstance(merged.get("daily"), dict):
                merged["daily"] = {}
            merged["daily"]["order"] = normalize_order(merged["daily"].get("order"))
            merged["connection"]["backend_type"] = "adb"
            self.config = merged
            self._save()
        return copy.deepcopy(self.config)

    def _save(self):
        cfg = self.config
        payload = {
            "active_tab": cfg.get("active_tab", "arena"),
            "daily": copy.deepcopy(cfg.get("daily", {})),
            "connection": copy.deepcopy(cfg.get("connection", {})),
            "shop": copy.deepcopy(cfg.get("shop", {})),
            "penguin": copy.deepcopy(cfg.get("penguin", {})),
            "chaos": {k: copy.deepcopy(v) for k, v in cfg.get("chaos", {}).items() if k != "heroes" and k != "rank_priorities"},
            "event": copy.deepcopy(cfg.get("event", {})),
            "arena": copy.deepcopy(cfg.get("arena", {})),
        }
        payload["chaos"].pop("cost_fallback", None)
        update_session_settings(self.settings_path, self.session_id, payload)
        try:
            presets = json.loads(self.preset_path.read_text(encoding="utf-8"))
            if not isinstance(presets, dict) or not isinstance(presets.get("sessions"), dict):
                presets = {"sessions": {}}
        except (OSError, ValueError):
            presets = {"sessions": {}}
        chaos = cfg.get("chaos", {})
        presets["sessions"][self.session_id] = {
            "heroes": copy.deepcopy(chaos.get("heroes", {})),
            "rank_priorities": copy.deepcopy(chaos.get("rank_priorities", {})),
            "auto_fallback": bool(chaos.get("cost_fallback", True)),
        }
        atomic_json(self.preset_path, presets)

    def snapshot(self) -> dict:
        with self._lock:
            bot = self.bot
            running = self.running
            mode = self.mode
            status = self.status
            paused = bool(getattr(bot, "paused", False)) if bot is not None else False
            connected = self.adb is not None
            device_id = self.device_id
            last_stats = copy.deepcopy(self.last_stats)
        stats = last_stats
        if bot is not None:
            try:
                stats = json_safe(bot.get_stats())
            except Exception:
                stats = last_stats
        routine = self.daily.get_stats() if self.daily is not None else self.last_routine
        return {
            "id": self.session_id,
            "name": SESSION_NAMES.get(self.session_id, self.session_id),
            "connected": connected,
            "device_id": device_id,
            "running": running,
            "mode": mode,
            "status": status,
            "paused": paused,
            "stats": json_safe(stats),
            "routine": json_safe(routine),
        }

    # ------------------------------------------------------------- connection
    def connect(self, device_id: str = ""):
        with self._lock:
            if self.running:
                raise ValueError("运行中不能重新连接")
            if self.adb is not None:
                raise ValueError("已经连接")
            cfg = copy.deepcopy(self.config.get("connection", {}))
            cfg["device_id"] = device_id or ""
            target = device_id or ""
            if target:
                if ":" in target:
                    ip, port = target.rsplit(":", 1)
                else:
                    ip, port = cfg.get("ip", DEFAULT_IP), cfg.get("port", "5555")
            else:
                ip, port = cfg.get("ip", DEFAULT_IP), str(cfg.get("port", "5555"))
            port_num = as_int(port, "端口", 1)
            ctrl = ADBController()
            connected = False
            message = ""
            try:
                if target and ":" not in target:
                    connected = ctrl.connect_device(target)
                else:
                    connected = ctrl.connect(ip, port_num)
                if connected:
                    ok, message = ctrl.test_connection()
                    connected = bool(ok)
            except Exception as exc:
                message = str(exc)
                connected = False
            if not connected:
                try:
                    ctrl.disconnect()
                except Exception:
                    pass
                self.status = f"连接失败：{message}" if message else "连接失败"
                raise ValueError(self.status)
            if cfg.get("mumu_mode"):
                ctrl.set_input_profile("mumu")
            self.adb = ctrl
            self.device_id = target or f"{ip}:{port_num}"
            self.status = "已连接"
            self.config["connection"]["device_id"] = target
            self.config["connection"]["ip"] = ip
            self.config["connection"]["port"] = str(port_num)
            self._save()
            logger.info("ADB 连接成功: %s", self.device_id)
            return self.snapshot()

    def disconnect(self):
        with self._lock:
            if self.running:
                raise ValueError("运行中不能断开连接")
            ctrl, self.adb = self.adb, None
            self.device_id = None
            self.status = "未连接"
        if ctrl is not None:
            try:
                ctrl.disconnect()
            except Exception:
                pass
        return self.snapshot()

    def connected_device(self):
        with self._lock:
            return self.device_id if self.adb is not None else None

    def _connection_target(self) -> str:
        cfg = self.config.get("connection", {})
        return f"{cfg.get('ip', DEFAULT_IP)}:{cfg.get('port', '5555')}"

    def _on_daily_adb_ready(self, adb) -> None:
        """每日任务打开 BlueStacks 后，接管自动连上的 ADB。"""
        with self._lock:
            if self.adb is not None:
                return
            self.adb = adb
            self.device_id = getattr(adb, "device_id", None) or self._connection_target()
            cfg = self.config.setdefault("connection", {})
            if ":" in self.device_id:
                ip, port = self.device_id.rsplit(":", 1)
                cfg["ip"] = ip
                cfg["port"] = port
            cfg["device_id"] = ""
            self._save()
            logger.info("ADB 已由每日任务自动连接: %s", self.device_id)

    # -------------------------------------------------------------------- run
    def start(self, mode: str):
        if mode not in TAB_IDS:
            raise ValueError("未知模式")
        with self._lock:
            if self.running:
                raise ValueError("已有任务在运行")
            if mode == "daily":
                routine = DailyRoutine(
                    self.adb, self.resource_root, self.config, self._build_bot,
                    on_adb_ready=self._on_daily_adb_ready,
                    runtime_dir=self.runtime_dir,
                )
                if not routine.tasks:
                    raise ValueError("请至少勾选一个每日任务")
                if self.adb is None:
                    if not routine.can_bootstrap_adb:
                        raise ValueError("请先连接 ADB（或把「打开本机 BlueStacks」排在第一个已勾选任务）")
                    target = self._connection_target()
                    pending = ADBController()
                    pending.device_id = target
                    routine.adb = pending
                    launcher = getattr(routine, "_launcher", None)
                    if launcher is not None:
                        launcher.adb = pending
                    logger.info("尚未连接 ADB：先由每日任务启动 BlueStacks 并自动连接 %s", target)
                self.daily = routine
                self.bot = routine
                self.mode = mode
                self.was_stopped = False
                self.last_stats = {}
                self.last_routine = routine.get_stats()
                self.running = True
                self.status = "运行中"
                self.thread = threading.Thread(target=self._run_daily, daemon=True)
                self.thread.start()
                logger.info("已开始每日任务: %s",
                            " → ".join(TASK_LABELS[t["id"]] for t in routine.tasks))
                return self.snapshot()
            if self.adb is None:
                raise ValueError("请先连接 ADB")
            bot, start_call = self._build_bot(mode)
            self.runtime_dir.mkdir(parents=True, exist_ok=True)
            self.bot = bot
            self.mode = mode
            self.was_stopped = False
            self.last_stats = {}
            self.running = True
            self.status = "运行中"
            self.thread = threading.Thread(target=self._run_bot, args=(mode, bot, start_call), daemon=True)
            self.thread.start()
            logger.info("已开始任务: %s", mode)
            return self.snapshot()

    def _build_bot(self, mode: str):
        cfg = self.config
        debug = bool(cfg["connection"].get("debug_mode"))
        adb = self.adb
        runtime = self.runtime_dir
        if mode == "shop":
            shop = cfg["shop"]
            thresholds = {}
            for key, raw in shop.get("thresholds", {}).items():
                value = as_float(raw, f"阈值 {key}") / 100.0
                if not 0.7 <= value <= 0.99:
                    raise ValueError("匹配阈值需在 70~99 之间")
                thresholds[key] = value
            natural = bool(shop.get("natural_refresh"))
            buy_count = as_int(shop.get("buy_count"), "购买次数", 1)
            refresh_count = 0
            if not natural:
                refresh_count = as_int(shop.get("refresh_count"), "刷新次数", 1)
                budget = as_int(shop.get("sky_stone_budget"), "天空石预算", SKY_STONES_PER_REFRESH)
                if refresh_count != budget // SKY_STONES_PER_REFRESH:
                    raise ValueError("刷新次数与天空石预算不一致（每次刷新 3 个）")
            automation = copy.deepcopy(self.remote_config)
            macro = automation.setdefault("macro", {})
            items = ["mystic_medal", "covenant_bookmark"]
            if shop.get("friendship_point"):
                items.append("friendship_point")
            macro["enabled_items"] = items
            bot = SecretShopBot(adb, thresholds=thresholds, debug_mode=debug,
                                automation_settings=automation, runtime_dir=runtime)
            if natural:
                call = (lambda b=bot, n=buy_count: b.run_natural_refresh(n))
            else:
                call = (lambda b=bot, r=refresh_count, n=buy_count: b.run(r, n))
            return bot, call

        if mode == "penguin":
            cycle = as_int(cfg["penguin"].get("cycle_count"), "购买周期", 1)
            bot = PenguinBot(adb, cycle_count=cycle, debug_mode=debug, runtime_dir=runtime)
            return bot, bot.run

        if mode == "event":
            ev = cfg["event"]
            interval = as_float(ev.get("bag_interval"), "背包检查周期") * 60.0
            if interval <= 0:
                raise ValueError("背包检查周期必须大于 0")
            base = load_event_config()
            auto_upgrade = bool(ev.get("auto_upgrade"))
            auto_challenge = bool(ev.get("auto_challenge"))
            try:
                upgrade_retry = as_int(ev.get("upgrade_retry_sell_count"), "升级重试出售次数", 0)
            except ValueError:
                if auto_upgrade:
                    raise
                upgrade_retry = base.upgrade_retry_sell_count
            try:
                challenge_retry = as_int(ev.get("challenge_retry_upgrade_count"), "挑战重试升级次数", 0)
            except ValueError:
                if auto_challenge:
                    raise
                challenge_retry = base.challenge_retry_upgrade_count
            event_cfg = MinigameEventConfig(
                event_id=base.event_id, enabled=base.enabled,
                auto_fever=bool(ev.get("auto_fever")), auto_upgrade=auto_upgrade,
                auto_challenge=auto_challenge, bag_check_interval_sec=interval,
                poll_interval_sec=base.poll_interval_sec,
                fever_rest_backoff_sec=base.fever_rest_backoff_sec,
                fever_verify_timeout_sec=base.fever_verify_timeout_sec,
                bag_transition_timeout_sec=base.bag_transition_timeout_sec,
                upgrade_backoff_sec=base.upgrade_backoff_sec,
                upgrade_retry_sell_count=upgrade_retry,
                upgrade_effect_timeout_sec=base.upgrade_effect_timeout_sec,
                max_upgrades_per_visit=base.max_upgrades_per_visit,
                challenge_backoff_sec=base.challenge_backoff_sec,
                challenge_start_timeout_sec=base.challenge_start_timeout_sec,
                challenge_retry_upgrade_count=challenge_retry,
                mission_tap_count=base.mission_tap_count,
                mission_tap_interval_sec=base.mission_tap_interval_sec,
                max_consecutive_unknown=base.max_consecutive_unknown,
                end_time=base.end_time,
            )
            bot = MinigameEventBot(adb, config=event_cfg, resource_dir=str(self.resource_root),
                                   runtime_dir=runtime, debug_mode=debug)
            return bot, bot.run

        if mode == "chaos":
            chaos = cfg["chaos"]
            catalog = self._chaos_catalog()
            classes = catalog["classes"]
            heroes = catalog["heroes"]
            chosen = chaos.get("heroes", {}) if isinstance(chaos.get("heroes"), dict) else {}
            preferred = {"knight": "ras", "thief": "savior_adin"}
            hero_by_class = {}
            ordered = []
            for class_id in catalog["class_order"]:
                choices = [hid for hid, hero in heroes.items() if hero["class"] == class_id]
                if not choices:
                    continue
                saved = chosen.get(class_id)
                if saved in choices:
                    hero_id = saved
                elif preferred.get(class_id) in choices:
                    hero_id = preferred[class_id]
                elif classes[class_id].get("default_hero") in choices:
                    hero_id = classes[class_id]["default_hero"]
                else:
                    hero_id = choices[0]
                hero_by_class[class_id] = hero_id
                ordered.append(hero_id)
            priorities = chaos.get("rank_priorities", {}) if isinstance(chaos.get("rank_priorities"), dict) else {}
            ranked = []
            for class_id, hero_id in hero_by_class.items():
                raw = priorities.get(class_id, DEFAULT_PRIORITIES.get(class_id))
                if raw in (None, ""):
                    continue
                try:
                    position = int(raw)
                except (TypeError, ValueError):
                    continue
                if 1 <= position <= 4:
                    ranked.append((position, hero_id))
            ranked.sort(key=lambda pair: pair[0])
            rank_priority = [hero_id for _, hero_id in ranked] or ordered
            target_clears = as_int(chaos.get("target_clears"), "目标通关次数", 1)
            bot = ExplorationBot(
                adb, str(self.resource_root), runtime, hero_ids=ordered,
                debug_mode=debug, rank_priority=rank_priority, target_clears=target_clears,
                event_mode="random", save_unknown_events=bool(chaos.get("save_unknown")),
                auto_fallback=bool(chaos.get("cost_fallback")),
                buy_future_investment=bool(chaos.get("buy_future_investment")),
            )
            return bot, bot.run

        arena = cfg["arena"]
        preset = as_int(arena.get("preset_index"), "编队预设位置", 1)
        if preset > 12:
            raise ValueError("编队预设位置需在 1~12 之间")
        max_battles = as_int(arena.get("max_battles"), "最大战斗场数", 0)
        bot = ArenaBot(
            adb, preset_index=preset, max_battles=max_battles, debug_mode=debug,
            runtime_dir=runtime, base_dir=str(self.resource_root),
            use_friend_flags=bool(arena.get("friend_flags")),
            daily_state_path=self.logs_dir / "arena_daily_flags.json",
        )
        return bot, bot.run

    def _run_daily(self):
        with log_session(self.session_id):
            routine = self.daily
            final = {}
            error = None
            try:
                final = routine.run() or {}
            except Exception as exc:
                error = exc
                logger.exception("每日任务运行出错: %s", exc)
            snapshot = routine.get_stats()
            with self._lock:
                self.last_stats = json_safe(final) if isinstance(final, dict) else {}
                self.last_routine = json_safe(snapshot)
                if error is not None:
                    self.status = f"出错：{error}"
                elif snapshot.get("status") == "stopped":
                    self.status = "已停止"
                elif snapshot.get("status") == "failed":
                    failed = next((t for t in snapshot.get("tasks", [])
                                   if t.get("status") == "failed"), None)
                    self.status = f"出错：{(failed or {}).get('detail') or '每日任务失败'}"
                else:
                    self.status = "已完成"
                self.running = False
                self.daily = None
                self.bot = None
                self.thread = None

    def _run_bot(self, mode, bot, start_call):
        with log_session(self.session_id):
            final = {}
            error = None
            try:
                final = start_call() or {}
            except Exception as exc:
                error = exc
                logger.exception("任务运行出错: %s", exc)
            try:
                stats = bot.get_stats()
            except Exception:
                stats = {}
            if not isinstance(stats, dict):
                stats = {}
            final = final if isinstance(final, dict) else {}
            stats.update(final)
            with self._lock:
                self.last_stats = json_safe(stats)
                if error is not None:
                    self.status = f"出错：{error}"
                elif self.was_stopped or final.get("status") == "stopped":
                    self.status = "已停止"
                elif final.get("status") == "failed":
                    self.status = f"出错：{final.get('reason', '运行失败')}"
                else:
                    self.status = "已完成"
                self.running = False
                self.bot = None
                self.thread = None

    def action(self, action: str):
        with self._lock:
            if action == "stop":
                if self.running:
                    self.was_stopped = True
                    if self.bot:
                        self.bot.set_user_action("stop")
                    self.status = "正在停止…"
            elif action in ("pause", "resume"):
                if self.running and self.bot:
                    self.bot.set_user_action(action)
                    self.status = "已暂停" if action == "pause" else "运行中"
            else:
                raise ValueError("未知操作")
        return self.snapshot()

    def _chaos_catalog(self) -> dict:
        return RecruitmentObserver.load_config(self.resource_root)


class EABService:
    def __init__(self, settings_path=None, preset_path=None, logs_dir=None, resource_root=None,
                 log_handler=None, setup_logging=False):
        self.resource_root = Path(resource_root) if resource_root else Path(__file__).resolve().parent.parent
        self.settings_path = Path(settings_path) if settings_path else get_session_settings_path()
        if preset_path is None:
            base = Path.home() / "Library" / "Application Support" if os.name == "posix" else Path(os.environ.get("LOCALAPPDATA") or Path.home())
            preset_path = base / "SecretShopBot-E7" / "exploration-presets.json"
        self.preset_path = Path(preset_path)
        self.logs_dir = Path(logs_dir) if logs_dir else self.resource_root / "logs"
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        self.log_handler = log_handler or WebLogHandler()
        if setup_logging:
            configure_logging(self.logs_dir / "web.log", self.log_handler)
        self._lock = threading.Lock()
        self.sessions = {
            sid: SessionEngine(sid, self.settings_path, self.preset_path, self.logs_dir,
                               self.resource_root, self.log_handler)
            for sid in SESSIONS
        }
        try:
            store = load_session_settings_store(self.settings_path)
            saved = store.get("active_session")
            self.active_session = saved if saved in SESSIONS else "session_1"
        except Exception:
            self.active_session = "session_1"
        self._build_catalog()

    def _build_catalog(self):
        try:
            from . import i18n
            i18n.set_language("zh", persist=False)
            raw = RecruitmentObserver.load_config(self.resource_root)
            classes = {cid: {"label": CLASS_NAMES.get(cid, cid), "default_hero": info.get("default_hero")}
                       for cid, info in raw["classes"].items()}
            heroes = []
            for hero_id, info in raw["heroes"].items():
                element = ELEMENT_NAMES.get(info.get("element"), info.get("element", ""))
                name = i18n.tr(info.get("name", hero_id))
                heroes.append({"id": hero_id, "class": info["class"],
                               "label": f"{name} · {element}"})
            self.catalog = {"class_order": raw["class_order"], "classes": classes, "heroes": heroes}
        except Exception:
            logger.exception("加载探索英雄目录失败")
            self.catalog = {"class_order": [], "classes": {}, "heroes": []}

    def engine(self, session_id=None) -> SessionEngine:
        sid = session_id or self.active_session
        if sid not in self.sessions:
            raise ValueError("无效会话")
        return self.sessions[sid]

    def select_session(self, session_id: str) -> dict:
        if session_id not in self.sessions:
            raise ValueError("无效会话")
        self.active_session = session_id
        try:
            from .session_settings import update_active_session
            update_active_session(self.settings_path, session_id)
        except Exception:
            pass
        return self.state(session_id)

    def state(self, session_id=None) -> dict:
        sid = session_id if session_id in self.sessions else self.active_session
        engine = self.engine(sid)
        snap = engine.snapshot()
        with engine._lock:
            config = copy.deepcopy(engine.config)
        return {
            "session": sid,
            "sessions": [{"id": other_id, "name": SESSION_NAMES[other_id],
                          "running": self.sessions[other_id].snapshot()["running"],
                          "connected": self.sessions[other_id].adb is not None}
                         for other_id in SESSIONS],
            "active_session": self.active_session,
            "config": config,
            "runtime": {k: snap[k] for k in ("connected", "device_id", "running", "mode", "status", "paused")},
            "stats": snap["stats"],
            "routine": snap.get("routine"),
            "catalog": self.catalog,
        }

    def poll(self, session_id=None, after: int = 0) -> dict:
        sid = session_id if session_id in self.sessions else self.active_session
        snap = self.engine(sid).snapshot()
        return {
            "runtime": {k: snap[k] for k in ("connected", "device_id", "running", "mode", "status", "paused")},
            "stats": snap["stats"],
            "routine": snap.get("routine"),
            "sessions": [{"id": other_id, "name": SESSION_NAMES[other_id],
                          "running": self.sessions[other_id].snapshot()["running"],
                          "connected": self.sessions[other_id].adb is not None}
                         for other_id in SESSIONS],
            "logs": self.log_handler.get(sid, int(after or 0)),
        }

    def logs(self, session_id=None, after: int = 0) -> dict:
        sid = session_id if session_id in self.sessions else self.active_session
        return {"logs": self.log_handler.get(sid, int(after or 0))}

    def scan_devices(self) -> dict:
        devices = ADBController().get_devices()
        rows = []
        for device in devices or []:
            status = device.get("status", "unknown")
            label = f"{device.get('id')} ({status})"
            rows.append({"id": device.get("id"), "status": status, "label": label})
        return {"devices": rows}

    def _device_in_use(self, device_id: str, requester: SessionEngine) -> bool:
        if not device_id:
            return False
        for other in self.sessions.values():
            if other is not requester and other.adb is not None and other.device_id == device_id:
                return True
        return False

    def connect(self, session_id: str, device_id: str = ""):
        engine = self.engine(session_id)
        target = device_id or ""
        if not target:
            cfg = engine.config.get("connection", {})
            target = f"{cfg.get('ip', DEFAULT_IP)}:{cfg.get('port', '5555')}"
        if self._device_in_use(target, engine):
            raise ValueError("该设备已在其他会话中使用")
        return engine.connect(device_id)

    def disconnect(self, session_id: str):
        return self.engine(session_id).disconnect()

    def update_config(self, session_id: str, config: dict):
        return self.engine(session_id).update_config(config)

    def action(self, session_id: str, action: str):
        return self.engine(session_id).action(action)

    def start(self, session_id: str, mode: str):
        engine = self.engine(session_id)
        if mode == "daily" and engine.adb is None:
            target = engine._connection_target()
            if self._device_in_use(target, engine):
                raise ValueError("该设备已在其他会话中使用")
        return engine.start(mode)

    def clear_logs(self):
        self.log_handler.clear()


def configure_logging(log_path: Path, handler: WebLogHandler) -> None:
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    for existing in root.handlers[:]:
        root.removeHandler(existing)
    session_filter = SessionContextFilter()
    file_handler = logging.FileHandler(log_path, encoding="utf-8")
    file_handler.setFormatter(logging.Formatter("%(asctime)s  %(levelname)s  [%(session_name)s]  %(message)s",
                                                datefmt="%Y-%m-%d %H:%M:%S"))
    file_handler.addFilter(session_filter)
    root.addHandler(file_handler)
    handler.addFilter(session_filter)
    handler.setLevel(logging.INFO)
    root.addHandler(handler)


def _load_ui() -> bytes:
    return (Path(__file__).with_name("web_ui.html")).read_bytes()


class EABWebHandler(BaseHTTPRequestHandler):
    server_version = "EABWeb/1.0"

    def log_message(self, fmt, *args):
        pass

    @property
    def service(self) -> EABService:
        return self.server.service

    def _send(self, status: int, body: bytes, content_type: str):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(body)
        except BrokenPipeError:
            pass

    def _json(self, payload, status=200):
        self._send(status, json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                   "application/json; charset=utf-8")

    def _error(self, message: str, status=400):
        self._json({"ok": False, "error": str(message)}, status)

    def _body(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        if length > 2 * 1024 * 1024:
            raise ValueError("请求体过大")
        try:
            data = json.loads(self.rfile.read(length).decode("utf-8"))
        except ValueError:
            raise ValueError("JSON 格式不正确") from None
        if not isinstance(data, dict):
            raise ValueError("请求体必须是对象")
        return data

    def do_GET(self):
        parsed = urlparse(self.path)
        query = parse_qs(parsed.query)
        sid = (query.get("session") or [self.service.active_session])[0]
        try:
            if parsed.path in ("/", "/index.html"):
                self._send(200, _load_ui(), "text/html; charset=utf-8")
            elif parsed.path == "/api/state":
                self._json({"ok": True, **self.service.state(sid)})
            elif parsed.path == "/api/poll":
                after = int((query.get("after") or ["0"])[0])
                self._json({"ok": True, **self.service.poll(sid, after)})
            elif parsed.path == "/api/logs":
                after = int((query.get("after") or ["0"])[0])
                self._json({"ok": True, **self.service.logs(sid, after)})
            elif parsed.path == "/favicon.ico":
                self._send(204, b"", "image/x-icon")
            else:
                self._error("Not found", 404)
        except Exception as exc:
            self._error(exc)

    def do_POST(self):
        parsed = urlparse(self.path)
        try:
            body = self._body()
            sid = body.get("session") or self.service.active_session
            if parsed.path == "/api/select_session":
                state = self.service.select_session(sid)
                self._json({"ok": True, **state})
                return
            if parsed.path == "/api/config":
                config = self.service.update_config(sid, body.get("config"))
                self._json({"ok": True, "config": config})
                return
            if parsed.path == "/api/action":
                action = body.get("action")
                if action == "scan":
                    self._json({"ok": True, **self.service.scan_devices()})
                elif action == "connect":
                    self.service.connect(sid, body.get("device_id") or "")
                    self._json({"ok": True, **self.service.state(sid)})
                elif action == "disconnect":
                    self.service.disconnect(sid)
                    self._json({"ok": True, **self.service.state(sid)})
                elif action == "start":
                    self.service.start(sid, body.get("mode"))
                    self._json({"ok": True, **self.service.state(sid)})
                elif action in ("stop", "pause", "resume"):
                    self.service.action(sid, action)
                    self._json({"ok": True, **self.service.state(sid)})
                elif action == "clear_logs":
                    self.service.clear_logs()
                    self._json({"ok": True})
                else:
                    self._error("未知操作")
                return
            self._error("Not found", 404)
        except Exception as exc:
            self._error(exc)


class EABHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, service):
        super().__init__(address, EABWebHandler)
        self.service = service


def create_server(host="0.0.0.0", port=DEFAULT_PORT, service=None) -> EABHTTPServer:
    return EABHTTPServer((host, port), service or EABService(setup_logging=True))


def main(argv=None):
    parser = argparse.ArgumentParser(description="EAB 网页服务")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    args = parser.parse_args(argv)
    service = EABService(setup_logging=True)
    httpd = create_server(args.host, args.port, service)
    logger.info("EAB 网页服务已启动: http://%s:%s", args.host, args.port)
    print(f"EAB 网页服务已启动: http://{args.host}:{args.port}", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
