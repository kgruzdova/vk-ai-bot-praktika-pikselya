"""Bounded, process-local conversation history; nothing is written to disk."""
from collections import OrderedDict
import time


class ConversationMemory:
    def __init__(self, ttl=1800, turns=6, limit=1000, clock=time.monotonic):
        self.ttl, self.turns, self.limit, self.clock = ttl, turns, limit, clock
        self.values = OrderedDict()

    def _expire(self):
        now = self.clock()
        while self.values and next(iter(self.values.values()))[0] <= now:
            self.values.popitem(last=False)

    def get(self, peer):
        self._expire()
        entry = self.values.get(peer)
        return [dict(message) for message in entry[1]] if entry else []

    def add(self, peer, question, answer):
        history = self.get(peer)
        history.extend(({'role': 'user', 'content': question},
                        {'role': 'assistant', 'content': answer}))
        self.values.pop(peer, None)
        self.values[peer] = (self.clock() + self.ttl, history[-2 * self.turns:])
        while len(self.values) > self.limit:
            self.values.popitem(last=False)

    def clear(self, peer):
        self.values.pop(peer, None)
