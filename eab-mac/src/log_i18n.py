"""中文日志格式化：把内部状态名/残留韩文片段统一翻译为简体中文。"""
import copy
import json
import logging
import re
from pathlib import Path

LEVEL_ZH = {
    "DEBUG": "调试",
    "INFO": "信息",
    "WARNING": "警告",
    "ERROR": "错误",
    "CRITICAL": "严重",
}
_PLACEHOLDER = re.compile(r"%[-+ #0]*\d*(?:\.\d+)?[sdifr%]|%\([^)]+\)[sdifr]|\{[^{}]*\}")
_ZH_MAP = None
_PHRASES = None
_HANGUL = re.compile(r"[\uac00-\ud7a3]")


def _build_phrases(zh_map):
    phrases = {}
    # 复用界面词库（只取韩文键），补全英雄名与通用术语
    try:
        from .i18n_zh import ZH_CATALOG
        for ko, zh in ZH_CATALOG.items():
            if isinstance(ko, str) and isinstance(zh, str) and _HANGUL.search(ko):
                phrases[ko] = zh
    except Exception:
        pass
    for ko, zh in zh_map.items():
        if not isinstance(ko, str) or not isinstance(zh, str) or not _HANGUL.search(ko):
            continue
        phrases[ko] = zh
        # 带占位符的模板拆成片段，方便匹配已经格式化好的日志
        kparts = _PLACEHOLDER.split(ko)
        vparts = _PLACEHOLDER.split(zh)
        if len(kparts) == len(vparts) and len(kparts) > 1:
            for kf, vf in zip(kparts, vparts):
                kf, vf = kf.strip(), vf.strip()
                if _HANGUL.search(kf) and len(kf) >= 2 and vf:
                    phrases.setdefault(kf, vf)
    return sorted(((k, v) for k, v in phrases.items() if k != v), key=lambda kv: len(kv[0]), reverse=True)


def _load():
    global _ZH_MAP, _PHRASES
    if _PHRASES is not None:
        return _PHRASES
    path = Path(__file__).with_name("log_zh_phrases.json")
    try:
        _ZH_MAP = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        _ZH_MAP = {}
    _PHRASES = _build_phrases(_ZH_MAP)
    return _PHRASES


def translate_log_text(text):
    """把日志中的韩文片段替换为中文（未知片段保持原样）。"""
    for ko, zh in _load():
        if ko in text:
            text = text.replace(ko, zh)
    return text


class ChineseLogFormatter(logging.Formatter):
    """输出中文级别、中文会话名与中文消息，保留文件/控制台格式一致。"""

    def __init__(self, fmt="%(asctime)s  %(levelname)s  [%(session_name)s]  %(message)s", datefmt="%Y-%m-%d %H:%M:%S"):
        super().__init__(fmt=fmt, datefmt=datefmt)

    def format(self, record):
        rec = copy.copy(record)
        raw = record.getMessage()
        english_level = record.levelname
        rec.msg = translate_log_text(raw)
        rec.args = ()
        rec.levelname = LEVEL_ZH.get(english_level, english_level)
        session = getattr(record, "session_name", "App")
        if session == "App":
            rec.session_name = "应用"
        elif isinstance(session, str) and session.startswith("session_"):
            rec.session_name = "会话 " + session.split("_", 1)[1]
        elif isinstance(session, str):
            rec.session_name = translate_log_text(session)
        return super().format(rec)

    def formatException(self, ei):
        return translate_log_text(super().formatException(ei))

    def formatStack(self, stack_info):
        return translate_log_text(super().formatStack(stack_info))
