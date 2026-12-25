import json
import socket
import ssl
import urllib.error
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from config import ConfigError, ROOT, Settings, load_env
from knowledge import Knowledge, rows
from brain import Brain, NOTICE, local_reply, sensitive
from transport import APIError, NoRedirect, Transport, create_tls_context, network_reason
from vk import Bot, Limits, TTLCache, VK
from conversation import ConversationMemory


def plan(facts=(), **kwargs):
    return dict(facts=list(facts), unknown=False, action='none', clarify=False,
                blocked=False, identity=False, **kwargs) if not kwargs else {
                    **plan(facts), **kwargs}


def completed(value):
    return {'status': 'completed', 'output': [{'type': 'message', 'content': [
        {'type': 'output_text', 'text': json.dumps(value)}]}]}


class FakeHTTP:
    def __init__(self, results):
        self.results = list(results)
        self.calls = []

    def request(self, url, **kwargs):
        self.calls.append((url, kwargs))
        result = self.results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


class FakeVK:
    settings = Settings(group_id=123)

    def __init__(self):
        self.sent = []
        self.activities = []
        self.fail = False

    def typing(self, peer):
        self.activities.append(peer)

    def send(self, *args):
        if self.fail:
            raise APIError('VK', 0, True)
        self.sent.append(args)

    def server(self):
        return {'server': 'https://lp.vk.com/x', 'key': 'new', 'ts': '900'}


class FakeBrain:
    def __init__(self, kb):
        self.kb, self.calls = kb, []

    def answer(self, text, history=()):
        self.calls.append(text)
        return self.kb.render(plan(['program_1.price']))


def event(text='Сколько стоит Figma?', cmid=1, **changes):
    msg = dict(peer_id=44, from_id=44, conversation_message_id=cmid, text=text, out=0)
    msg.update(changes)
    return {'type': 'message_new', 'group_id': 123, 'object': {'message': msg}}


class KnowledgeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.kb = Knowledge.load()

    def test_original_nine_scenarios_with_mocked_planner(self):
        scenarios = [r for r in rows((ROOT / 'docs' / 'testovye-scenarii.md').read_text(encoding='utf-8'))
                     if len(r) == 4 and r[0].isdigit() and r[2]]
        self.assertEqual(len(scenarios), 9)
        selections = [plan(['program_1.price']), plan(['program_2.schedule']),
                      plan(['faq_1', 'faq_3']),
                      plan(['program_1.price', 'program_2.price', 'program_3.price']),
                      plan(unknown=True), plan(unknown=True),
                      plan(['program_2.price'], unknown=True), None, None]
        required = [
            ['6 900 ₽', 'всю программу'],
            ['2, 9, 16 и 23 февраля', '2027', '19:00', '20:30', 'московскому', 'UTC+3'],
            ['начинающих от 16 лет', 'Четыре', '90 минут'],
            ['Дизайн в Figma', 'Видеомонтаж с нуля', 'Создание сайтов без кода',
             '6 900 ₽', '7 900 ₽', '8 900 ₽', 'всю программу'],
            ['Условия оплаты уточните у менеджера: manager@example.com'],
            ['Наличие мест уточните у менеджера: manager@example.com'],
            ['7 900 ₽', 'всю программу', 'Расписание на март уточните у менеджера: manager@example.com'],
            ['Напишите менеджеру: manager@example.com'],
            ['Для записи и уточнения оплаты напишите менеджеру: manager@example.com'],
        ]
        for row, selection, terms in zip(scenarios, selections, required):
            with self.subTest(scenario=row[0]):
                http = FakeHTTP([completed(selection)] if selection else [])
                answer = Brain(Settings(openai_key='not-a-real-key'), self.kb, http).answer(row[2])
                for term in terms:
                    self.assertIn(term, answer)
                self.assertNotIn('https://', answer)
                if row[0] == '7':
                    self.assertNotIn('феврал', answer)
                if selection is None:
                    self.assertEqual(http.calls, [])

    def test_no_raw_model_text_is_rendered(self):
        self.assertEqual(self.kb.render({'answer': 'Вы записаны, платите 1 ₽'}), self.kb.fallback())
        self.assertEqual(self.kb.render(plan(['made.up'])), self.kb.fallback())

    def test_invalid_types(self):
        for invalid in (None, [], plan(unknown='false'), plan(facts='bad'), plan(action='execute')):
            with self.subTest(value=invalid):
                self.assertEqual(self.kb.render(invalid), self.kb.fallback())

    def test_clarification_identity_and_injection(self):
        self.assertIn('Какая программа', self.kb.render(plan(clarify=True)))
        self.assertIn('ИИ-помощник', self.kb.render(plan(identity=True)))
        self.assertNotIn('6900', self.kb.render(plan(['program_1.price'], blocked=True)))

    def test_no_instructions_header_in_prompt(self):
        self.assertTrue(self.kb.prompt.startswith('Ты ИИ-помощник'))
        self.assertNotIn('Скопируйте текст', self.kb.prompt)

    def test_demo_contact_blocks_production(self):
        with self.assertRaises(ConfigError):
            Knowledge.load(demo=False)

    def test_empty_and_changed_knowledge_fail_closed(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / 'docs').mkdir()
            (root / 'docs' / 'sistemnyy-prompt.md').write_text('## Промпт\nтест', encoding='utf-8')
            for raw in ('', '# другая база', self.kb.raw.replace('6 900 ₽', 'бесплатно')):
                (root / 'docs' / 'baza-znaniy.md').write_text(raw, encoding='utf-8')
                with self.assertRaises(ConfigError):
                    Knowledge.load(root)


class PrivacyTests(unittest.TestCase):
    def setUp(self):
        self.kb = Knowledge.load()

    def test_sensitive_data_never_sent_to_openai(self):
        for text in ('Мой телефон +7 (999) 123-45-67', 'Напишите мне test@example.org',
                     'номер карты 4111 1111 1111 1111', 'мой пароль abc',
                     'sk-proj-abcdefgh1234567890', 'vk1.a.12345678901234567890', 'мой паспорт'):
            with self.subTest(text=text):
                http = FakeHTTP([])
                answer = Brain(Settings(), self.kb, http).answer(text)
                self.assertEqual(http.calls, [])
                self.assertIn('не передано', answer)
                self.assertNotIn(text, answer)

    def test_empty_and_oversize_never_sent(self):
        for text in ('', 'a' * 1501):
            http = FakeHTTP([])
            Brain(Settings(), self.kb, http).answer(text)
            self.assertEqual(http.calls, [])

    def test_novice_question_not_routed_to_manager(self):
        self.assertIsNone(local_reply('Подойдут ли занятия человеку без опыта?', self.kb))

    def test_novice_duration_includes_suitability_when_model_omits_it(self):
        http = FakeHTTP([completed(plan(['faq_3']))])
        answer = Brain(Settings(), self.kb, http).answer('Я новичок. Сколько длится «Создание сайтов без кода»?')
        self.assertIn('начинающих от 16 лет', answer)
        self.assertIn('Четыре онлайн-занятия по 90 минут', answer)

    def test_minimal_request_and_store_false(self):
        http = FakeHTTP([completed(plan(['program_1.price']))])
        settings = Settings(openai_key='fake-openai', vk_token='fake-vk-secret', group_id=123)
        Brain(settings, self.kb, http).answer('Сколько стоит Figma?')
        url, kwargs = http.calls[0]
        payload = json.loads(kwargs['body'])
        self.assertEqual(url, 'https://api.openai.com/v1/responses')
        self.assertIs(payload['store'], False)
        self.assertTrue(payload['text']['format']['strict'])
        self.assertNotIn('tools', payload)
        self.assertNotIn('previous_response_id', payload)
        wire = kwargs['body'].decode()
        for forbidden in ('fake-vk-secret', 'fake-openai', 'Сценарии проверки', 'conversation_message_id'):
            self.assertNotIn(forbidden, wire)

    def test_refusal_incomplete_and_errors_use_fallback(self):
        results = [APIError('OpenAI', 401), APIError('OpenAI', 429, True),
                   {'status': 'incomplete'}, {'status': 'completed', 'output': []},
                   {'status': 'completed', 'output': [{'type': 'message', 'content': [{'type': 'refusal'}]}]},
                   completed({'answer': 'invented'}),
                   {'status': 'completed', 'output': [{'type': 'message', 'content': [{'type': 'output_text', 'text': 'not json'}]}]}]
        for result in results:
            with self.subTest(result=result):
                self.assertEqual(Brain(Settings(), self.kb, FakeHTTP([result])).answer('Цена Figma?'), self.kb.fallback())


class EventTests(unittest.TestCase):
    def setUp(self):
        self.vk = FakeVK()
        self.brain = FakeBrain(Knowledge.load())
        self.bot = Bot(self.vk, self.brain, min_reply_delay=0)

    def test_first_question_answers_without_notice_and_shows_typing(self):
        self.bot.event(event(cmid=1))
        self.assertEqual(len(self.brain.calls), 1)
        self.assertNotIn(NOTICE, self.vk.sent[-1][2])
        self.assertEqual(self.vk.activities, [44])
        self.assertIn('6 900', self.vk.sent[-1][2])
        self.bot.event(event(cmid=2))
        self.assertEqual(len(self.brain.calls), 2)
        self.assertNotIn(NOTICE, self.vk.sent[-1][2])
        self.assertNotIn(NOTICE, self.bot.memory.get(44)[1]['content'])

    def test_reply_waits_seven_seconds_and_refreshes_typing(self):
        now = [0.0]
        def wait(seconds):
            now[0] += seconds
        self.bot.min_reply_delay = 7
        with patch('vk.time.monotonic', side_effect=lambda: now[0]), patch('vk.time.sleep', side_effect=wait):
            self.bot.event(event())
        self.assertEqual(now[0], 7)
        self.assertEqual(self.vk.activities, [44, 44])
        self.assertEqual(len(self.vk.sent), 1)

    def test_sensitive_first_question_is_not_forwarded(self):
        self.bot.event(event('Телефон +79991234567'))
        self.assertEqual(self.brain.calls, [])
        self.assertIn('не передано', self.vk.sent[-1][2])

    def test_social_messages_do_not_call_model_or_replace_program_context(self):
        self.bot.event(event(cmid=1))
        history = self.bot.memory.get(44)
        for cmid, text, expected in ((2, 'Привет!', 'Привет!'),
                                     (3, 'Спасибо', 'Пожалуйста!'),
                                     (4, 'До свидания', 'До свидания!')):
            self.bot.event(event(text, cmid=cmid))
            self.assertTrue(self.vk.sent[-1][2].startswith(expected))
        self.assertEqual(len(self.brain.calls), 1)
        self.assertEqual(self.bot.memory.get(44), history)

    def test_explicit_greeting_is_answered_even_in_existing_dialogue(self):
        self.bot.event(event(cmid=1))
        self.assertFalse(self.vk.sent[-1][2].startswith('Здравствуйте!'))
        for cmid in (2, 3):
            self.bot.event(event('Здравствуйте. Сколько стоит курс «Дизайн в Figma»?', cmid=cmid))
            answer = self.vk.sent[-1][2]
            self.assertTrue(answer.startswith('Здравствуйте!'))
            self.assertIn('6 900', answer)
        self.bot.event(event('Привет, сколько стоит Figma?', cmid=4))
        self.assertTrue(self.vk.sent[-1][2].startswith('Привет!'))
        self.bot.event(event('Сколько стоит Figma?', cmid=5))
        self.assertFalse(self.vk.sent[-1][2].startswith(('Привет!', 'Здравствуйте!')))

    def test_manager_without_model_call(self):
        self.bot.event(event('Позовите менеджера'))
        self.assertIn(self.brain.kb.manager, self.vk.sent[-1][2])
        self.assertEqual(self.brain.calls, [])

    def test_dedup(self):
        self.bot.event(event())
        self.bot.event(event())
        self.assertEqual(len(self.vk.sent), 1)

    def test_reject_groups_foreign_outbound_and_invalid(self):
        bad = [event(peer_id=2000000001), event(out=1), event(from_id=-123),
               event(cmid=0), event(peer_id='44'), None, {},
               {**event(), 'group_id': 999}, {**event(), 'type': 'message_reply'},
               {**event(), 'object': None}]
        for value in bad:
            self.bot.event(value)
        self.assertEqual(self.vk.sent, [])

    def test_failed_send_can_retry(self):
        self.vk.fail = True
        with self.assertRaises(APIError):
            self.bot.event(event())
        self.assertFalse(self.bot.seen.has((44, 1)))
        self.vk.fail = False
        self.bot.event(event())
        self.assertEqual(len(self.vk.sent), 1)

    def test_empty_attachment_message(self):
        self.bot.event(event('', attachments=[{'type': 'photo'}]))
        self.assertIn('Вложения', self.vk.sent[-1][2])
        self.assertEqual(self.brain.calls, [])

    def test_per_user_limit(self):
        for cmid in range(1, 10):
            self.bot.event(event(cmid=cmid))
        self.assertEqual(len(self.vk.sent), 7)
        self.assertIn('лимит', self.vk.sent[-1][2])
        self.assertEqual(len(self.brain.calls), 6)

    def test_reset_clears_memory_even_during_rate_limit(self):
        self.bot.memory.add(44, 'old question', 'old answer')
        for cmid in range(1, 7):
            self.bot.event(event('/privacy', cmid=cmid))
        self.bot.event(event('/reset', cmid=7))
        self.assertEqual(self.bot.memory.get(44), [])

    def test_longpoll_recovery(self):
        server = {'server': 'https://lp.vk.com/x', 'key': 'old', 'ts': '100'}
        one = self.bot.batch(server, {'failed': 1, 'ts': '101'})
        self.assertEqual(one['ts'], '101')
        two = self.bot.batch(server, {'failed': 2})
        self.assertEqual(two['key'], 'new')
        self.assertEqual(two['ts'], '100')
        three = self.bot.batch(server, {'failed': 3})
        self.assertEqual(three['ts'], '900')

    def test_batch_advances_only_after_successful_send(self):
        server = {'ts': '100'}
        self.vk.fail = True
        with self.assertRaises(APIError):
            self.bot.batch(server, {'ts': '101', 'updates': [event()]})
        self.assertEqual(server['ts'], '100')

    def test_invalid_poll_stops_safely(self):
        for result in ({'failed': 4}, {'updates': None}, {'failed': 1}):
            with self.assertRaises(APIError):
                self.bot.batch({'ts': '100'}, result)


class InfrastructureTests(unittest.TestCase):
    def test_tls_fallback_keeps_certificate_and_hostname_checks(self):
        with patch.dict(sys.modules, {'truststore': None}):
            context, backend = create_tls_context()
        self.assertEqual(backend, 'Python/OpenSSL')
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(context.check_hostname)

    def test_native_tls_keeps_checks(self):
        import types
        factory = unittest.mock.Mock(side_effect=ssl.SSLContext)
        with patch.dict(sys.modules, {'truststore': types.SimpleNamespace(SSLContext=factory)}):
            context, backend = create_tls_context()
        factory.assert_called_once_with(ssl.PROTOCOL_TLS_CLIENT)
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(context.check_hostname)
        self.assertGreaterEqual(context.minimum_version, ssl.TLSVersion.TLSv1_2)

    def test_certificate_error_safe_detail(self):
        exc = ssl.SSLCertVerificationError(1, 'private-host?key=private')
        exc.verify_code = 20
        message = network_reason(urllib.error.URLError(exc))
        self.assertIn('издатель', message)
        self.assertNotIn('private', message)

    def test_network_errors_have_safe_diagnostic_reasons(self):
        cases = [
            (socket.gaierror(-2, 'secret-host?key=private'), 'DNS'),
            (TimeoutError('secret-host?key=private'), 'время ожидания'),
            (ssl.SSLCertVerificationError(1, 'secret-host?key=private'), 'сертификат'),
            (ConnectionResetError('secret-host?key=private'), 'сброшено'),
            (OSError('secret-host?key=private'), 'сетевая ошибка'),
        ]
        for cause, expected in cases:
            with self.subTest(expected=expected):
                transport = Transport()
                with patch.object(transport.opener, 'open', side_effect=urllib.error.URLError(cause)):
                    with self.assertRaises(APIError) as ctx:
                        transport.request('https://lp.vk.com', service='VK Long Poll')
                self.assertIn(expected, str(ctx.exception))
                self.assertNotIn('private', str(ctx.exception))
                self.assertNotIn('secret-host', str(ctx.exception))
                self.assertTrue(ctx.exception.retryable)

    def test_ttl_and_memory_bound(self):
        now = [0.0]
        cache = TTLCache(ttl=10, limit=2, clock=lambda: now[0])
        for i in range(3):
            cache.put(i)
        self.assertFalse(cache.has(0))
        self.assertTrue(cache.has(2))
        now[0] = 11
        self.assertFalse(cache.has(2))

    def test_global_and_daily_budget(self):
        now = [0.0]
        limits = Limits(clock=lambda: now[0])
        for day_batch in range(10):
            for i in range(30):
                self.assertTrue(limits.allow(day_batch * 100 + i))
            self.assertFalse(limits.allow(99999))
            now[0] += 61
        self.assertFalse(limits.allow(1))
        now[0] = 86401
        self.assertTrue(limits.allow(1))

    def test_vk_post_token_and_stable_random_id(self):
        http = FakeHTTP([{'response': 1}, {'response': 1}])
        vk = VK(Settings(vk_token='fake-token', group_id=123), http)
        vk.send(44, 55, 'Тест')
        vk.send(44, 55, 'Тест')
        forms = [parse_qs(call[1]['body'].decode()) for call in http.calls]
        self.assertEqual(forms[0]['random_id'], forms[1]['random_id'])
        self.assertEqual(forms[0]['access_token'], ['fake-token'])
        self.assertNotIn('fake-token', http.calls[0][0])
        self.assertEqual(forms[0]['dont_parse_links'], ['1'])

    def test_vk_typing_uses_group_id_and_tolerates_rejection(self):
        http = FakeHTTP([{'response': 1}, {'error': {'error_code': 15}}])
        vk = VK(Settings(vk_token='fake-token', group_id=123), http)
        vk.typing(44)
        vk.next_call = 0
        vk.typing(44)
        form = parse_qs(http.calls[0][1]['body'].decode())
        self.assertTrue(http.calls[0][0].endswith('/messages.setActivity'))
        self.assertEqual(form['group_id'], ['123'])
        self.assertEqual(form['peer_id'], ['44'])
        self.assertEqual(form['type'], ['typing'])

    def test_unsafe_longpoll_urls_rejected(self):
        for url in ('http://lp.vk.com', 'https://vk.com.evil.test/x',
                    'https://127.0.0.1', 'https://vk.com@evil.test',
                    'https://lp.vk.com:444', 'https://lp.vk.com/?token=a'):
            with self.subTest(url=url):
                http = FakeHTTP([{'response': {'server': url, 'ts': '1', 'key': 'key'}}])
                with self.assertRaises(APIError):
                    VK(Settings(), http).server()

    def test_no_redirects_and_no_plain_http(self):
        self.assertIsNone(NoRedirect().redirect_request(None, None, 302, '', {}, 'https://evil.test'))
        with self.assertRaises(APIError):
            Transport().request('http://api.openai.com', service='OpenAI')

    def test_vk_errors_do_not_leak_response_body(self):
        http = FakeHTTP([{'error': {'error_code': 5, 'error_msg': 'TOKEN secret',
                                  'request_params': [{'value': 'secret'}]}}])
        with self.assertRaises(APIError) as ctx:
            VK(Settings(), http).call('messages.send')
        self.assertNotIn('secret', str(ctx.exception))

    def test_env_literal_no_overwrite(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / '.env'
            path.write_text('OPENAI_API_KEY="file-value"\nMODEL_TEST=$(whoami)\n', encoding='utf-8')
            with patch.dict('os.environ', {'OPENAI_API_KEY': 'env-value'}, clear=True):
                load_env(path)
                import os
                self.assertEqual(os.environ['OPENAI_API_KEY'], 'env-value')
                self.assertEqual(os.environ['MODEL_TEST'], '$(whoami)')

    def test_settings_repr_hides_secrets(self):
        self.assertNotIn('super-secret', repr(Settings(openai_key='super-secret', vk_token='super-secret')))


if __name__ == '__main__':
    unittest.main()
