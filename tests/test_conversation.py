import json
import unittest

from test_bot import FakeHTTP, FakeVK, completed, event, plan
from brain import Brain, NOTICE
from transport import APIError
from config import Settings
from conversation import ConversationMemory
from knowledge import Knowledge
from vk import Bot


class MemoryTests(unittest.TestCase):
    def test_six_pairs_and_expiry_after_inactivity(self):
        now = [0.0]
        memory = ConversationMemory(clock=lambda: now[0])
        for i in range(8):
            memory.add(1, f'q{i}', f'a{i}')
        self.assertEqual(len(memory.get(1)), 12)
        self.assertEqual(memory.get(1)[0]['content'], 'q2')
        now[0] = 1700
        memory.add(1, 'last', 'answer')
        now[0] = 1801
        self.assertEqual(memory.get(1)[-2]['content'], 'last')
        now[0] = 3500
        self.assertEqual(memory.get(1), [])

    def test_isolation_copies_capacity_and_restart(self):
        memory = ConversationMemory(limit=2)
        memory.add(1, 'Figma', 'price')
        memory.add(2, 'Sites', 'schedule')
        copied = memory.get(1)
        copied[0]['content'] = 'changed'
        self.assertEqual(memory.get(1)[0]['content'], 'Figma')
        self.assertEqual(memory.get(3), [])
        memory.add(3, 'new', 'answer')
        self.assertEqual(memory.get(1), [])
        self.assertEqual(ConversationMemory().get(2), [])


class ConversationTests(unittest.TestCase):
    def setUp(self):
        self.kb = Knowledge.load()
        self.http = FakeHTTP([])
        self.vk = FakeVK()
        self.bot = Bot(self.vk, Brain(Settings(), self.kb, self.http))

    def ask(self, text, selection, cmid=1, peer=44):
        self.http.results.append(completed(selection))
        self.bot.event(event(text, cmid=cmid, peer_id=peer, from_id=peer))
        return json.loads(self.http.calls[-1][1]['body'])['input']

    def test_followup_and_program_switch_include_delivered_answers(self):
        self.ask('Сколько стоит Дизайн в Figma?', plan(['program_1.price']))
        inputs = self.ask('Когда начнётся обучение?', plan(['program_1.schedule']), 2)
        self.assertEqual([m['role'] for m in inputs], ['developer', 'user', 'assistant', 'user'])
        self.assertIn('Figma', inputs[1]['content'])
        self.assertIn('6 900', inputs[2]['content'])
        inputs = self.ask('А видеомонтаж?', plan(['program_2.schedule']), 3)
        self.assertIn('Когда начнётся', inputs[-3]['content'])
        self.assertIn('Видеомонтаж', self.vk.sent[-1][2])

    def test_clarification_preserves_unresolved_question(self):
        self.ask('Когда начнётся обучение?', plan(clarify=True))
        inputs = self.ask('Дизайн в Figma', plan(['program_1.schedule']), 2)
        self.assertEqual(inputs[1]['content'], 'Когда начнётся обучение?')
        self.assertIn('Какая программа', inputs[2]['content'])
        self.assertIn('феврал', self.vk.sent[-1][2])

    def test_other_users_never_receive_history(self):
        self.ask('Figma цена?', plan(['program_1.price']))
        inputs = self.ask('Когда начнётся обучение?', plan(clarify=True), peer=45)
        self.assertEqual(len(inputs), 2)
        self.assertNotIn('Figma цена?', json.dumps(inputs, ensure_ascii=False))

    def test_reset_clears_even_when_rate_limited(self):
        for cmid, command in enumerate(('/reset', '/RESET'), 2):
            with self.subTest(command=command):
                self.bot.memory.add(44, 'old', 'reply')
                self.bot.limits.allow = lambda peer: False
                self.bot.event(event(command, cmid=cmid))
                self.assertEqual(self.bot.memory.get(44), [])

    def test_sensitive_and_local_messages_not_recorded_or_sent(self):
        self.ask('Figma цена?', plan(['program_1.price']))
        before = self.bot.memory.get(44)
        for cmid, text in enumerate(('мой телефон +79991234567', 'менеджер', ' '), 2):
            self.bot.event(event(text, cmid=cmid))
        self.assertEqual(len(self.http.calls), 1)
        self.assertEqual(self.bot.memory.get(44), before)

    def test_reset_next_question_has_no_history_and_no_repeated_notice(self):
        self.ask('Figma цена?', plan(['program_1.price']))
        self.bot.event(event('/reset', cmid=2))
        self.assertEqual(self.bot.memory.get(44), [])
        self.assertNotIn(NOTICE, self.vk.sent[-1][2])
        inputs = self.ask('Когда обучение?', plan(clarify=True), 3)
        self.assertEqual(len(inputs), 2)
        self.assertNotIn(NOTICE, self.vk.sent[-1][2])

    def test_notice_is_per_user_and_retry_after_send_failure(self):
        self.vk.fail = True
        self.http.results.append(completed(plan(['program_1.price'])))
        with self.assertRaises(APIError):
            self.bot.event(event())
        self.assertFalse(self.bot.notified.has(44))
        self.vk.fail = False
        self.ask('Цена Figma?', plan(['program_1.price']))
        self.assertTrue(self.vk.sent[-1][2].startswith(NOTICE))
        self.ask('Цена Figma?', plan(['program_1.price']), peer=45)
        self.assertTrue(self.vk.sent[-1][2].startswith(NOTICE))

    def test_optional_info_and_legacy_commands_do_not_require_confirmation(self):
        for cmid, command in enumerate(('/start', '/privacy', '/agree', '/stop'), 1):
            self.bot.event(event(command, cmid=cmid))
        self.assertEqual(self.http.calls, [])
        self.ask('Цена Figma?', plan(['program_1.price']), 5)
        self.assertIn('6 900', self.vk.sent[-1][2])

    def test_failed_delivery_duplicate_and_model_failure_do_not_add_turns(self):
        self.vk.fail = True
        self.http.results.append(completed(plan(['program_1.price'])))
        with self.assertRaises(APIError):
            self.bot.event(event())
        self.assertEqual(self.bot.memory.get(44), [])
        self.vk.fail = False
        self.ask('Цена?', plan(['program_1.price']))
        self.bot.event(event('Цена?'))
        self.assertEqual(len(self.bot.memory.get(44)), 2)
        self.ask('Когда?', {'invalid': True}, 2)
        self.assertEqual(len(self.bot.memory.get(44)), 2)


if __name__ == '__main__':
    unittest.main()
