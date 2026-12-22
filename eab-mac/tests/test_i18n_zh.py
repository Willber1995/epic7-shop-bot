"""Checks for the Simplified Chinese localization of EAB."""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src import i18n


class ChineseLocalizationTests(unittest.TestCase):
    def test_default_language_is_chinese(self):
        self.assertEqual(i18n.DEFAULT_LANGUAGE, i18n.LANG_ZH)
        self.assertIn(i18n.LANG_ZH, i18n.SUPPORTED_LANGUAGES)
        self.assertEqual(i18n.LANGUAGE_LABELS[i18n.LANG_ZH], "简体中文")

    def test_chinese_catalog_covers_every_english_key(self):
        en = i18n._CATALOG[i18n.LANG_EN]
        zh = i18n._CATALOG[i18n.LANG_ZH]
        missing = sorted(k for k in en if k not in zh or not zh[k])
        self.assertEqual(missing, [])

    def test_core_ui_terms_are_translated(self):
        zh = i18n._CATALOG[i18n.LANG_ZH]
        self.assertEqual(zh["비밀상점"], "秘密商店")
        self.assertEqual(zh["자동 탐사"], "自动探索")
        self.assertEqual(zh["이벤트"], "活动")
        self.assertEqual(zh["연결 설정 (ADB)"], "连接设置 (ADB)")

    def test_arena_feature_is_supported_in_all_languages(self):
        for lang in i18n.SUPPORTED_LANGUAGES:
            self.assertTrue(i18n.is_feature_supported("arena", lang), lang)

    def test_arena_templates_exist(self):
        for name in ("lobby_header.png", "team_start_btn.png", "popup_confirm_btn.png",
                     "battle_auto_a.png", "battle_ui_mark.png", "victory.png"):
            self.assertTrue((ROOT / "images" / "arena" / name).is_file(), name)


if __name__ == "__main__":
    unittest.main()
