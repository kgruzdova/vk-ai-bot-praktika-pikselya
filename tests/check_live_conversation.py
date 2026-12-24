"""Manual synthetic OpenAI check. Makes paid model calls; never connects to VK."""
from test_bot import FakeVK, event
from brain import Brain
from config import Settings
from knowledge import Knowledge
from vk import Bot


def main():
    settings = Settings.read(require_openai=True)
    kb = Knowledge.load(demo=settings.demo)
    scenarios = [
        ('Продолжение и смена программы', [
            ('Сколько стоит «Дизайн в Figma»?', ('6 900',)),
            ('Когда начнётся обучение?', ('Дизайн в Figma', 'феврал', '2027')),
            ('А «Видеомонтаж с нуля» когда начинается?', ('Видеомонтаж с нуля', 'феврал', '2027')),
        ]),
        ('Уточнение программы', [
            ('Когда начнётся обучение?', ('Какая программа',)),
            ('Дизайн в Figma', ('Дизайн в Figma', 'феврал', '2027')),
        ]),
    ]
    passed = True
    for title, questions in scenarios:
        vk = FakeVK()
        bot = Bot(vk, Brain(settings, kb))
        for cmid, (question, required) in enumerate(questions, 1):
            bot.event(event(question, cmid=cmid))
            answer = vk.sent[-1][2]
            ok = all(term in answer for term in required)
            passed = passed and ok
            print(f'{title}, шаг {cmid}: {"PASS" if ok else "FAIL"}', flush=True)
            print(answer, flush=True)
    return 0 if passed else 1


if __name__ == '__main__':
    raise SystemExit(main())
