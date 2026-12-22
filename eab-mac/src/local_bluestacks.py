"""每日任务：打开本机 BlueStacks，遇到 MAA 等占用时按退让原则报错退出。"""
from __future__ import annotations

import logging
import re
import subprocess
import time
from pathlib import Path
from typing import Callable, Optional

from .game_launcher import GAME_PACKAGES

logger = logging.getLogger(__name__)

# 其他会占用同一台模拟器的自动化工具（只匹配可执行文件路径/进程名）。
OTHER_EMULATOR_APPS = ("MAA", "MAAKAS", "MFAAvalonia", "MaaAssistant", "MaaCore")
BLUESTACKS_APP_CANDIDATES = (
    Path("/Applications/BlueStacks.app"),
    Path.home() / "Applications" / "BlueStacks.app",
    Path.home() / "Desktop" / "Willber_local" / "快捷方式" / "BlueStacks.app",
)
_SAFE_FOREGROUND_PREFIXES = ("com.bluestacks.", "com.uncube.")
_SAFE_FOREGROUND_PACKAGES = {"android", "com.android.systemui"}


def _processes() -> list[tuple[int, str]]:
    result = subprocess.run(
        ["/bin/ps", "-axo", "pid=,comm="],
        capture_output=True, text=True, timeout=5, check=False,
    )
    if result.returncode != 0:
        raise RuntimeError((result.stderr or "").strip() or f"ps 退出码 {result.returncode}")
    entries = []
    for line in (result.stdout or "").splitlines():
        line = line.strip()
        if not line:
            continue
        parts = line.split(None, 1)
        if len(parts) == 2 and parts[0].isdigit():
            entries.append((int(parts[0]), parts[1]))
    return entries


def _is_other_emulator_app(comm: str) -> bool:
    base = Path(comm).name
    if base in OTHER_EMULATOR_APPS:
        return True
    return any(token in comm for token in ("/MAA.app/", "/MAAKAS/", "/MFAAvalonia"))


def find_other_emulator_users(processes: Optional[list[tuple[int, str]]] = None) -> list[str]:
    entries = _processes() if processes is None else processes
    return [f"{Path(comm).name}({pid})" for pid, comm in entries
            if _is_other_emulator_app(comm)]


def _is_bluestacks_process(comm: str) -> bool:
    return Path(comm).name == "BlueStacks"


def _find_bluestacks_app() -> Optional[Path]:
    for path in BLUESTACKS_APP_CANDIDATES:
        if path.exists():
            return path
    return None


def _open_app(path: Path) -> None:
    result = subprocess.run(
        ["/usr/bin/open", "-a", str(path)],
        capture_output=True, text=True, timeout=20, check=False,
    )
    if result.returncode != 0:
        raise RuntimeError((result.stderr or result.stdout or "").strip()
                           or f"open 退出码 {result.returncode}")


def _serial_of(adb) -> str:
    return str(getattr(adb, "device_id", "") or "127.0.0.1:5555")


def _adb_connect(adb, serial: str) -> bool:
    if ":" not in serial:
        return True
    try:
        result = adb._run_adb(["connect", serial], text=True, timeout=10)
    except Exception as exc:
        logger.debug("adb connect %s 失败: %s", serial, exc)
        return False
    output = (getattr(result, "stdout", "") or "") + (getattr(result, "stderr", "") or "")
    lowered = output.lower()
    return "connected" in lowered and "cannot" not in lowered and "unable" not in lowered


def _device_ready(adb, serial: str) -> bool:
    try:
        result = adb._run_adb(
            ["-s", serial, "shell", "getprop", "sys.boot_completed"],
            text=True, timeout=8,
        )
    except Exception:
        return False
    return result.returncode == 0 and (result.stdout or "").strip() == "1"


def _foreground_package(adb, serial: str) -> Optional[str]:
    try:
        result = adb._run_adb(
            ["-s", serial, "shell", "dumpsys", "window"], text=True, timeout=8)
    except Exception:
        return None
    if result.returncode != 0:
        return None
    for line in (result.stdout or "").splitlines():
        if "mCurrentFocus=" not in line and "mFocusedApp=" not in line:
            continue
        match = re.search(r"([A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)+)/", line)
        if match:
            return match.group(1)
    return None


def _foreground_conflict(package: Optional[str]) -> Optional[str]:
    if not package:
        return None
    if package in GAME_PACKAGES or "epicseven" in package.lower():
        return None
    if package in _SAFE_FOREGROUND_PACKAGES or package.startswith(_SAFE_FOREGROUND_PREFIXES):
        return None
    lowered = package.lower()
    if "launcher" in lowered or "home" in lowered:
        return None
    return package


def open_local_bluestacks(adb, *, timeout: float = 120.0, poll: float = 1.0,
                          should_stop: Optional[Callable[[], bool]] = None) -> dict:
    """打开本机 BlueStacks 并等待 ADB 就绪；被其他应用占用时报错退出（不抢占）。"""
    def stopped() -> bool:
        return bool(should_stop and should_stop())

    def conflict_reason(conflicts: list[str]) -> str:
        return (f"检测到 {'、'.join(conflicts)} 正在运行（可能正在使用 BlueStacks）；"
                "按退让原则不抢占，已退出")

    if stopped():
        return {"status": "stopped", "reason": "用户停止"}
    try:
        conflicts = find_other_emulator_users()
    except Exception as exc:
        reason = f"无法确认 MAA 等应用是否占用模拟器（{exc}）；按退让原则不启动 BlueStacks"
        logger.warning(reason)
        return {"status": "failed", "reason": reason}
    if conflicts:
        reason = conflict_reason(conflicts)
        logger.warning(reason)
        return {"status": "failed", "reason": reason}

    try:
        running = any(_is_bluestacks_process(comm) for _, comm in _processes())
    except Exception as exc:
        reason = f"无法检查本机 BlueStacks 进程（{exc}）；按退让原则不启动"
        logger.warning(reason)
        return {"status": "failed", "reason": reason}

    serial = _serial_of(adb)
    launched = False
    if running:
        logger.info("本机 BlueStacks 已在运行，不重复打开、不抢占")
    else:
        app = _find_bluestacks_app()
        if app is None:
            reason = "未找到本机 BlueStacks.app，无法打开"
            logger.error(reason)
            return {"status": "failed", "reason": reason}
        logger.info("打开本机 BlueStacks: %s", app)
        try:
            _open_app(app)
        except Exception as exc:
            reason = f"打开本机 BlueStacks 失败: {exc}"
            logger.error(reason)
            return {"status": "failed", "reason": reason}
        launched = True
        up_deadline = time.monotonic() + min(15.0, float(timeout))
        while True:
            if stopped():
                return {"status": "stopped", "reason": "用户停止"}
            try:
                entries = _processes()
                conflicts = find_other_emulator_users(entries)
            except Exception as exc:
                reason = f"无法检查 BlueStacks/MAA 进程（{exc}）；按退让原则停止"
                logger.warning(reason)
                return {"status": "failed", "reason": reason}
            if conflicts:
                reason = conflict_reason(conflicts)
                logger.warning(reason)
                return {"status": "failed", "reason": reason}
            if any(_is_bluestacks_process(comm) for _, comm in entries):
                break
            if time.monotonic() >= up_deadline:
                reason = "BlueStacks 已请求打开，但 15 秒内未发现 BlueStacks 进程"
                logger.error(reason)
                return {"status": "failed", "reason": reason}
            time.sleep(poll)

    deadline = time.monotonic() + float(timeout)
    while True:
        if stopped():
            return {"status": "stopped", "reason": "用户停止"}
        try:
            conflicts = find_other_emulator_users()
        except Exception as exc:
            reason = f"无法检查 MAA 等应用是否占用模拟器（{exc}）；按退让原则退出"
            logger.warning(reason)
            return {"status": "failed", "reason": reason}
        if conflicts:
            reason = conflict_reason(conflicts)
            logger.warning(reason)
            return {"status": "failed", "reason": reason}
        _adb_connect(adb, serial)
        if _device_ready(adb, serial):
            foreground = _foreground_package(adb, serial)
            conflict = _foreground_conflict(foreground)
            if conflict:
                reason = (f"BlueStacks 当前前台是其他应用 {conflict}（可能正被 MAA 等使用）；"
                          "按退让原则不抢占，已退出")
                logger.warning(reason)
                return {"status": "failed", "reason": reason}
            reason = "本机 BlueStacks 已打开并连接 ADB 就绪" if launched else "本机 BlueStacks 已在运行且 ADB 就绪"
            logger.info(reason)
            return {"status": "completed", "reason": reason, "launched": launched,
                    "foreground": foreground or ""}
        if time.monotonic() >= deadline:
            reason = f"BlueStacks 已启动，但 ADB 设备 {serial} 在 {int(timeout)} 秒内未就绪"
            logger.error(reason)
            return {"status": "failed", "reason": reason}
        time.sleep(poll)
