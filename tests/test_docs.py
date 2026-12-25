from pathlib import Path
import shutil
import tempfile
import unittest

from config import ROOT, ConfigError
from knowledge import Knowledge


class EditableDocsTests(unittest.TestCase):
    def test_add_program_and_faq_without_code_changes(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            shutil.copytree(ROOT / 'docs', root / 'docs')
            path = root / 'docs' / 'baza-znaniy.md'
            raw = path.read_text(encoding='utf-8')
            raw = raw.replace('## Частые вопросы', '|Новая программа|Учебное описание.|9 900 ₽|5 февраля|\n\n## Частые вопросы')
            raw = raw.replace('## Контакт менеджера', '|Есть ли сертификат?|Да, учебный сертификат.|\n\n## Контакт менеджера')
            path.write_text(raw, encoding='utf-8')
            kb = Knowledge.load(root)
            self.assertIn('9 900 ₽', kb.facts['program_4.price'])
            self.assertEqual(kb.facts[kb.faq_key(r'^Есть ли сертификат\?$')], 'Да, учебный сертификат.')

    def test_duplicate_program_and_invalid_price_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            shutil.copytree(ROOT / 'docs', root / 'docs')
            path = root / 'docs' / 'baza-znaniy.md'
            raw = path.read_text(encoding='utf-8')
            for changed in (raw.replace('6 900 ₽', 'бесплатно'),
                            raw.replace('## Частые вопросы', '|Дизайн в Figma|Описание|9 900 ₽|5 февраля|\n\n## Частые вопросы')):
                path.write_text(changed, encoding='utf-8')
                with self.assertRaises(ConfigError):
                    Knowledge.load(root)
