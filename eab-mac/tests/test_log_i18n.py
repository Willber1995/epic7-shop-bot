"""中文日志格式化的最小回归检查。"""
import logging
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.log_i18n import ChineseLogFormatter, translate_log_text


class ChineseLogTests(unittest.TestCase):
    def _record(self, msg, *args, level=logging.INFO, session="session_1"):
        rec = logging.LogRecord("test", level, __file__, 1, msg, args, None)
        rec.session_name = session
        return rec

    def test_level_and_session_are_chinese(self):
        out = ChineseLogFormatter().format(self._record("自动探索已启动"))
        self.assertIn("信息", out)
        self.assertIn("[会话 1]", out)
        self.assertNotIn("INFO", out)

    def test_residual_korean_state_is_translated(self):
        out = translate_log_text("自动探索: 이벤트 흐름 N: cn_story")
        self.assertEqual(out, "自动探索: 事件流程 N: cn_story")

    def test_hero_name_and_placeholders_survive(self):
        out = ChineseLogFormatter().format(self._record("自动探索: %s 列表，探索 %s", "구원자 아딘", "왼쪽"))
        self.assertIn("救援者艾庭", out)
        self.assertIn("左侧", out)
        self.assertNotIn("구원자", out)


if __name__ == "__main__":
    unittest.main()
