"""Launcher translations and texts: placeholders kept, only texts the launcher uses, nothing from the
Uncharted port left in the launcher's files."""
import ast
import re
import sys
import unittest

from paths import ROOT

sys.path.insert(0, str(ROOT / 'launcher'))
import port_i18n  # noqa: E402

LAUNCHER_FILES = ['port_launcher.py', 'port_widgets.py', 'port_i18n.py', 'port_i18n_texts.py']
UNCHARTED_WORDS = re.compile(r'uncharted|naughty dog|bluepoint|drake|CUSA02343|CUSA02320|CUSA02344|CUSA02826|'
                             r'antikmewzik|BilalReloaded|checkpoint|cheat|collection', re.IGNORECASE)


def launcher_strings():
    tree = ast.parse((ROOT / 'launcher' / 'port_launcher.py').read_text(encoding='utf-8'))
    return {node.value for node in ast.walk(tree) if isinstance(node, ast.Constant) and isinstance(node.value, str)}


class LauncherTextTests(unittest.TestCase):
    def test_every_language_has_a_table(self):
        codes = [code for code, _name in port_i18n.LANGUAGES if code and code != 'en']
        self.assertEqual(sorted(codes), sorted(port_i18n.TRANSLATIONS))

    def test_placeholders_are_kept(self):
        for code, table in port_i18n.TRANSLATIONS.items():
            for text, translated in table.items():
                with self.subTest(language=code, text=text[:40]):
                    self.assertEqual(text.count('{}'), translated.count('{}'))

    def test_tables_hold_only_launcher_texts(self):
        used = launcher_strings() | {name for _code, name in port_i18n.LANGUAGES} | \
            {'Platinum', 'Gold', 'Silver', 'Bronze'}
        for code, table in port_i18n.TRANSLATIONS.items():
            with self.subTest(language=code):
                self.assertEqual(sorted(set(table) - used), [])

    def test_no_uncharted_texts(self):
        for name in LAUNCHER_FILES:
            text = (ROOT / 'launcher' / name).read_text(encoding='utf-8')
            with self.subTest(file=name):
                self.assertEqual(UNCHARTED_WORDS.findall(text), [])


if __name__ == '__main__':
    unittest.main()
