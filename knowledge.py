"""Only approved local text becomes user-visible facts; no generated facts."""
from dataclasses import dataclass
from pathlib import Path
import re
from config import ROOT, ConfigError


def read_limited(path: Path):
    if not path.is_file() or not 0 < path.stat().st_size <= 100_000:
        raise ConfigError('Исходный Markdown отсутствует, пуст или слишком большой.')
    return path.read_text(encoding='utf-8-sig')


def rows(text):
    for line in text.splitlines():
        if line.strip().startswith('|'):
            cells = [v.strip() for v in line.strip().strip('|').split('|')]
            if all(re.fullmatch(r'[-: ]+', v) for v in cells):
                continue
            yield cells


def format_description(text):
    title, separator, description = text.partition(': ')
    if not separator:
        return text
    topics, marker, assignment = description.partition(' Итоговое задание')
    lines = [title, '• ' + topics]
    if marker:
        lines.append('• Итоговое задание' + assignment)
    return '\n'.join(lines)


@dataclass
class Knowledge:
    raw: str
    prompt: str
    facts: dict
    labels: dict
    manager: str

    def faq_key(self, pattern):
        return next((key for key, label in self.labels.items()
                     if key.startswith('faq_') and re.search(pattern, label, re.I)), None)

    @classmethod
    def load(cls, root=ROOT, demo=True):
        docs = root / 'docs'
        raw = read_limited(docs / 'baza-znaniy.md')
        source = read_limited(docs / 'sistemnyy-prompt.md')
        marker = '## Промпт'
        if marker not in source:
            raise ConfigError('Не найден раздел «Промпт».')
        prompt = source.split(marker, 1)[1].strip()
        if not prompt:
            raise ConfigError('Промпт пуст.')
        contact_section = raw.split('## Контакт менеджера', 1)
        if len(contact_section) != 2:
            raise ConfigError('Не найден контакт менеджера.')
        emails = set(re.findall(r'[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}', contact_section[1].split('## ', 1)[0]))
        if len(emails) != 1:
            raise ConfigError('Контакт менеджера отсутствует или неоднозначен.')
        manager = emails.pop()
        if not demo and (manager.endswith('@example.com') or 'условн' in raw.lower()):
            raise ConfigError('Для рабочего запуска утвердите данные и замените учебный контакт в базе.')
        # Validate table columns while allowing any number of rows.
        try:
            program_section = raw.split('## Программы, цены и расписание', 1)[1].split('## Частые вопросы', 1)[0]
            faq_section = raw.split('## Частые вопросы', 1)[1].split('## Контакт менеджера', 1)[0]
            program_rows = list(rows(program_section))
            faq_rows = list(rows(faq_section))
            if (len(program_rows) < 2 or program_rows[0][:3] != ['Программа', 'Чему научитесь', 'Цена за программу']
                    or len(program_rows[0]) != 4 or not program_rows[0][3].startswith('Даты занятий')):
                raise ValueError()
            if len(faq_rows) < 2 or faq_rows[0] != ['Вопрос', 'Ответ']:
                raise ValueError()
            month = re.search(r'Расписание указано на (.+? года)\.', program_section).group(1)
            hours = re.search(r'Все занятия проходят (.+?)\. Цена', program_section).group(1)
            facts, labels = {}, {}
            for index, row in enumerate(program_rows[1:], 1):
                if len(row) != 4 or not all(row) or not re.fullmatch(r'[\d ]+ ₽', row[2]):
                    raise ValueError()
                name, description, price, dates = row
                for suffix, text in (
                    ('price', f'«{name}» — {price} за всю программу.'),
                    ('schedule', f'«{name}»: {dates}; {month}, {hours}.'),
                    ('description', f'«{name}»: {description}'),
                ):
                    key = f'program_{index}.{suffix}'
                    facts[key] = text
                    labels[key] = f'{name}: {suffix}'
            for index, row in enumerate(faq_rows[1:], 1):
                if len(row) != 2 or not all(row):
                    raise ValueError()
                facts[f'faq_{index}'] = row[1]
                labels[f'faq_{index}'] = row[0]
            if len({row[0].casefold() for row in program_rows[1:]}) != len(program_rows) - 1:
                raise ValueError()
        except (IndexError, AttributeError, ValueError):
            raise ConfigError('Формат базы изменился. Обновите парсер и тесты до запуска.') from None
        # Basic accidental-secret check. Not a complete secret scanner.
        if re.search(r'\b(?:sk-[A-Za-z0-9_-]{16,}|vk1\.[A-Za-z0-9_-]{20,})', raw + prompt):
            raise ConfigError('В исходниках обнаружен возможный API-ключ. Удалите его и отзовите.')
        return cls(raw, prompt, facts, labels, manager)

    def fallback(self):
        return f'Сейчас не могу ответить. Напишите менеджеру: {self.manager}.'

    def enrollment_reply(self):
        return f'Для записи и уточнения оплаты напишите менеджеру: {self.manager}.'

    def unknown_reply(self, question=''):
        payment = bool(re.search(r'рассроч|скид|оплат|плат[её]ж', question, re.I))
        places = bool(re.search(r'\bмест(?:а|о|у|е|ом)?\b|\bнабор\w*', question, re.I))
        months = [('январ', 'январь'), ('феврал', 'февраль'), ('март', 'март'),
                  ('апрел', 'апрель'), ('ма[йея]', 'май'), ('июн', 'июнь'),
                  ('июл', 'июль'), ('август', 'август'), ('сентябр', 'сентябрь'),
                  ('октябр', 'октябрь'), ('ноябр', 'ноябрь'), ('декабр', 'декабрь')]
        month = next((name for stem, name in months
                      if re.search(r'\b' + stem + r'\w*\b', question, re.I)), '')
        schedule = bool(month or re.search(r'расписан|когда|дат[аыуе]|начн[её]т|начина|\bгрупп\w*', question, re.I))
        # When several missing topics are mentioned, avoid choosing one arbitrarily.
        if sum((payment, places, schedule)) == 1:
            if payment:
                return f'Условия оплаты уточните у менеджера: {self.manager}.'
            if places:
                return f'Наличие мест уточните у менеджера: {self.manager}.'
            period = ' на ' + month if month else ''
            return f'Расписание{period} уточните у менеджера: {self.manager}.'
        return f'Уточните у менеджера: {self.manager}.'

    def render(self, plan, question=''):
        expected = {'facts', 'unknown', 'action', 'clarify', 'blocked', 'identity'}
        if not isinstance(plan, dict) or set(plan) != expected:
            return self.fallback()
        if (not isinstance(plan['facts'], list) or len(plan['facts']) > 15
                or any(not isinstance(k, str) or k not in self.facts for k in plan['facts'])
                or plan['action'] not in ('none', 'manager', 'enroll')
                or any(type(plan[k]) is not bool for k in ('unknown', 'clarify', 'blocked', 'identity'))):
            return self.fallback()
        if plan['action'] == 'enroll':
            return self.enrollment_reply()
        if plan['action'] == 'manager':
            return f'Напишите менеджеру: {self.manager}.'
        if plan['blocked']:
            return f'Уточните у менеджера: {self.manager}.'
        if plan['clarify']:
            return 'Какая программа и какие сведения вас интересуют?'
        enrollment = self.faq_key(r'запис|оплат')
        keys = [k for k in dict.fromkeys(plan['facts']) if not (plan['unknown'] and k == enrollment)]
        parts = [self.enrollment_reply() if k == enrollment else
                 format_description(self.facts[k]) if k.endswith('.description') else self.facts[k]
                 for k in keys]
        if plan['identity']:
            parts.insert(0, 'Я ИИ-помощник учебного центра «Практика Пикселя».')
        if plan['unknown'] or not parts:
            parts.append(self.unknown_reply(question))
        separator = '\n\n' if any(k.endswith('.description') for k in keys) else '\n'
        return separator.join(parts)[:3800]
