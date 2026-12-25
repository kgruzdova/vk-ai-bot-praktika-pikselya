import unittest

from test_bot import FakeHTTP, completed, plan
from brain import Brain, local_reply
from config import Settings
from knowledge import Knowledge


class ShortReplyTests(unittest.TestCase):
    def setUp(self):
        self.kb = Knowledge.load()
        self.email = self.kb.manager

    def test_program_descriptions_are_separated_for_vk(self):
        answer = self.kb.render(plan(['program_1.description', 'program_2.description',
                                      'program_3.description']))
        blocks = answer.split('\n\n')
        self.assertEqual(len(blocks), 3)
        for block, name in zip(blocks, ('Дизайн в Figma', 'Видеомонтаж с нуля', 'Создание сайтов без кода')):
            self.assertTrue(block.startswith(f'«{name}»\n• '))
            self.assertIn('\n• Итоговое задание', block)
        single = self.kb.render(plan(['program_1.description']))
        self.assertEqual(single, blocks[0])

    def test_unknown_topics_have_exact_short_replies(self):
        examples = [
            ('Выдаётся ли сертификат?', 'Уточните у менеджера'),
            ('Будут ли записи прошедших уроков?', 'Уточните у менеджера'),
            ('Есть ли рассрочка?', 'Условия оплаты уточните у менеджера'),
            ('Есть ли скидки?', 'Условия оплаты уточните у менеджера'),
            ('Какие способы оплаты?', 'Условия оплаты уточните у менеджера'),
            ('Есть ли свободные места на Figma?', 'Наличие мест уточните у менеджера'),
            ('Когда новый набор?', 'Уточните у менеджера'),
            ('Есть ли свободные места?', 'Наличие мест уточните у менеджера'),
            ('Какое будет расписание?', 'Расписание уточните у менеджера'),
            ('А в марте?', 'Расписание на март уточните у менеджера'),
            ('Когда группа в мае?', 'Расписание на май уточните у менеджера'),
            ('Будет ли рассрочка и группа в марте?', 'Уточните у менеджера'),
        ]
        for question, expected in examples:
            with self.subTest(question=question):
                self.assertEqual(self.kb.render(plan(unknown=True), question),
                                 expected + ': ' + self.email + '.')

    def test_partial_reply_preserves_price_and_does_not_repeat_contact(self):
        answer = self.kb.render(plan(['program_2.price', 'faq_6'], unknown=True),
                                'Сколько стоит видеомонтаж и будет ли группа в марте?')
        self.assertEqual(answer, '«Видеомонтаж с нуля» — 7 900 ₽ за всю программу.\n'
                         + f'Расписание на март уточните у менеджера: {self.email}.')
        self.assertEqual(answer.count(self.email), 1)

    def test_enrollment_faq_and_manager_are_short(self):
        expected = f'Для записи и уточнения оплаты напишите менеджеру: {self.email}.'
        self.assertEqual(local_reply('Запишите меня и пришлите ссылку на оплату', self.kb), expected)
        self.assertEqual(self.kb.render(plan(action='enroll')), expected)
        self.assertEqual(self.kb.render(plan(['faq_6'])), expected)
        self.assertEqual(local_reply('Соедините с менеджером', self.kb),
                         f'Напишите менеджеру: {self.email}.')

    def test_payment_conditions_are_not_treated_as_enrollment(self):
        question = 'Какие способы оплаты доступны?'
        self.assertIsNone(local_reply(question, self.kb))
        answer = Brain(Settings(), self.kb, FakeHTTP([completed(plan(unknown=True))])).answer(question)
        self.assertEqual(answer, f'Условия оплаты уточните у менеджера: {self.email}.')

    def test_universal_reply_and_errors_do_not_expose_internal_wording(self):
        self.assertEqual(self.kb.render(plan(unknown=True)), f'Уточните у менеджера: {self.email}.')
        self.assertEqual(self.kb.render(plan(blocked=True)), f'Уточните у менеджера: {self.email}.')
        self.assertEqual(self.kb.fallback(), f'Сейчас не могу ответить. Напишите менеджеру: {self.email}.')


if __name__ == '__main__':
    unittest.main()
