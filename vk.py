"""Community Bots Long Poll; only private incoming messages are accepted."""
from collections import OrderedDict, deque
import hashlib
import json
import logging
import time
from urllib.parse import urlencode, urlsplit
from brain import NOTICE, greeting, local_reply, sensitive, MAX_INPUT
from conversation import ConversationMemory
from transport import APIError, Transport

LOG = logging.getLogger('vk_bot')


class TTLCache:
    def __init__(self, ttl=86400, limit=10000, clock=time.monotonic):
        self.ttl, self.limit, self.clock = ttl, limit, clock
        self.values = OrderedDict()

    def has(self, key):
        now = self.clock()
        while self.values and next(iter(self.values.values())) <= now:
            self.values.popitem(last=False)
        return key in self.values

    def put(self, key):
        self.values.pop(key, None)
        self.values[key] = self.clock() + self.ttl
        while len(self.values) > self.limit:
            self.values.popitem(last=False)

    def remove(self, key):
        self.values.pop(key, None)


class Limits:
    """Bounded in-memory limits; a provider-side spending limit is also required."""
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.users = OrderedDict()
        self.global_times = deque()
        self.day_start = clock()
        self.day_calls = 0

    def allow(self, peer):
        now = self.clock()
        while self.global_times and self.global_times[0] <= now - 60:
            self.global_times.popleft()
        if now - self.day_start >= 86400:
            self.day_start, self.day_calls = now, 0
        times = self.users.pop(peer, deque())
        while times and times[0] <= now - 60:
            times.popleft()
        self.users[peer] = times
        while len(self.users) > 10000:
            self.users.popitem(last=False)
        if len(times) >= 6 or len(self.global_times) >= 30 or self.day_calls >= 300:
            return False
        times.append(now)
        self.global_times.append(now)
        self.day_calls += 1
        return True


class VK:
    def __init__(self, settings, transport=None):
        self.settings = settings
        self.http = transport or Transport()
        self.next_call = 0.0

    def call(self, method, **params):
        if method not in ('groups.getLongPollServer', 'messages.send', 'messages.setActivity'):
            raise APIError('VK')
        delay = self.next_call - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        self.next_call = time.monotonic() + 0.35
        params.update(access_token=self.settings.vk_token, v=self.settings.version)
        result = self.http.request('https://api.vk.com/method/' + method,
            service='VK', body=urlencode(params).encode('utf-8'),
            headers={'Content-Type': 'application/x-www-form-urlencoded'}, timeout=40)
        if 'error' in result:
            code = result['error'].get('error_code', 0)
            raise APIError('VK', code, code in (1, 6, 9, 10, 29))
        if 'response' not in result:
            raise APIError('VK')
        return result['response']

    def server(self):
        server = self.call('groups.getLongPollServer', group_id=self.settings.group_id)
        try:
            parsed = urlsplit(server['server'])
            host = parsed.hostname or ''
            if (parsed.scheme != 'https' or parsed.username or parsed.password
                    or parsed.port not in (None, 443) or parsed.query or parsed.fragment
                    or not any(host == domain or host.endswith('.' + domain) for domain in ('vk.com', 'vk.ru'))):
                raise ValueError()
            if not str(server['ts']).isdigit() or not isinstance(server['key'], str) or not server['key']:
                raise ValueError()
        except (KeyError, TypeError, ValueError):
            raise APIError('VK') from None
        return dict(server)

    def poll(self, server):
        url = server['server'] + '?' + urlencode({
            'act': 'a_check', 'key': server['key'], 'ts': server['ts'], 'wait': 25,
        })
        return self.http.request(url, service='VK Long Poll', timeout=35)

    def send(self, peer, cmid, text):
        seed = f'{self.settings.group_id}:{peer}:{cmid}'.encode('ascii')
        random_id = int.from_bytes(hashlib.blake2s(seed, digest_size=4).digest(), 'big') & 0x7fffffff
        return self.call('messages.send', peer_id=peer, random_id=random_id or 1,
                         message=text, dont_parse_links=1)

    def typing(self, peer):
        # VK may reject activity for some token types. Replies must still work.
        try:
            self.call('messages.setActivity', group_id=self.settings.group_id, peer_id=peer, type='typing')
        except APIError as exc:
            LOG.info('Индикатор печати недоступен: %s', exc)


class Bot:
    def __init__(self, vk, brain, min_reply_delay=7):
        self.vk, self.brain = vk, brain
        self.min_reply_delay = min_reply_delay
        self.seen = TTLCache()
        self.limits = Limits()
        self.memory = ConversationMemory()
        self.throttled = TTLCache(ttl=60)
        self.greeted = TTLCache(ttl=1800)

    def deliver(self, peer, cmid, answer):
        self.vk.send(peer, cmid, answer)

    def event(self, event):
        if not isinstance(event, dict) or event.get('type') != 'message_new':
            return
        if event.get('group_id') != self.vk.settings.group_id:
            return
        obj = event.get('object')
        msg = obj.get('message') if isinstance(obj, dict) else None
        if not isinstance(msg, dict):
            return
        peer, sender = msg.get('peer_id'), msg.get('from_id')
        cmid = msg.get('conversation_message_id', msg.get('id'))
        if (type(peer) is not int or type(sender) is not int or type(cmid) is not int
                or not 0 < peer < 2_000_000_000 or sender != peer or cmid <= 0 or msg.get('out', 0) != 0):
            return
        key = (peer, cmid)
        if self.seen.has(key):
            return
        text = msg.get('text', '')
        if not isinstance(text, str):
            return
        cmd = text.strip().lower()
        # Reset takes effect even if rate limits suppress the acknowledgement.
        if cmd == '/reset':
            self.memory.clear(peer)
            self.greeted.remove(peer)
        if not self.limits.allow(peer):
            # One acknowledgement per minute; repeated excess events remain bounded.
            if not self.throttled.has(peer):
                answer = ('Память диалога очищена. Напишите новый вопрос позже.' if cmd == '/reset'
                          else 'Сейчас достигнут лимит обращений. Попробуйте позже или напишите менеджеру: '
                          + self.brain.kb.manager + '.')
                self.deliver(peer, cmid, answer)
                self.throttled.put(peer)
            self.seen.put(key)
            return
        remember = False
        started = time.monotonic()
        if cmd and not cmd.startswith('/'):
            self.vk.typing(peer)
        if cmd == '/reset':
            answer = 'Память диалога очищена. Напишите новый вопрос об обучении.'
        elif cmd in ('/start', '/privacy'):
            answer = NOTICE
        elif cmd.startswith('/'):
            answer = 'Просто напишите вопрос об обучении. Для очистки памяти используйте /reset.'
        else:
            answer = local_reply(text, self.brain.kb)
            if answer is None:
                answer = self.brain.answer(text, history=self.memory.get(peer))
                remember = answer != self.brain.kb.fallback()
            hello, remainder = greeting(text)
            if (hello and remainder and not self.greeted.has(peer)
                    and len(text) <= MAX_INPUT and not sensitive(text)):
                answer = hello + ' ' + answer
        if cmd and not cmd.startswith('/'):
            elapsed = time.monotonic() - started
            if self.min_reply_delay >= 7 and 5 <= elapsed < self.min_reply_delay:
                self.vk.typing(peer)
                elapsed = time.monotonic() - started
            if elapsed < self.min_reply_delay:
                first_wait = min(5, self.min_reply_delay - elapsed)
                time.sleep(first_wait)
                remaining = self.min_reply_delay - (time.monotonic() - started)
                if remaining > 0:
                    self.vk.typing(peer)
                    time.sleep(max(0, self.min_reply_delay - (time.monotonic() - started)))
        self.deliver(peer, cmid, answer)
        if cmd and not cmd.startswith('/'):
            self.greeted.put(peer)
        # Commit only after delivery, so failed sends and duplicate events add no turns.
        if remember:
            self.memory.add(peer, text, answer)
        self.seen.put(key)

    def batch(self, server, result):
        failure = result.get('failed')
        if failure == 1:
            if not str(result.get('ts', '')).isdigit():
                raise APIError('VK Long Poll', reason='в ответе failed=1 отсутствует корректный ts')
            return {**server, 'ts': result['ts']}
        if failure in (2, 3):
            refreshed = self.vk.server()
            if failure == 2:
                refreshed['ts'] = server['ts']
            return refreshed
        if failure is not None:
            raise APIError('VK Long Poll', reason='сервер вернул неподдерживаемое значение failed')
        updates = result.get('updates')
        if not isinstance(updates, list) or not str(result.get('ts', '')).isdigit():
            raise APIError('VK Long Poll', reason='в ответе отсутствуют корректные updates или ts')
        for update in updates:
            self.event(update)
        # Advance only after processing; failed sends may be retried with the same random_id.
        return {**server, 'ts': result['ts']}

    def run(self):
        server, failures = None, 0
        LOG.info('Бот запущен. Содержимое сообщений и ключи не журналируются.')
        while True:
            try:
                if server is None:
                    server = self.vk.server()
                server = self.batch(server, self.vk.poll(server))
                failures = 0
            except APIError as exc:
                LOG.warning('%s', exc)
                if not exc.retryable:
                    raise
                failures += 1
                time.sleep(min(2 ** min(failures, 5), 30))
