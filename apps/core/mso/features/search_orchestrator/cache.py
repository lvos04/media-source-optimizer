"""Begrensde cache voor identieke zoekvragen (LRU met een levensduur per item), met samenvoeging van gelijktijdige
identieke vragen: de tweede wacht op het antwoord van de eerste in plaats van de bronnen nog eens te bevragen."""

from __future__ import annotations

import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from typing import Any

MAX_ENTRIES = 256


class QueryCache:
    def __init__(self, max_entries: int = MAX_ENTRIES, clock: Callable[[], float] = time.monotonic) -> None:
        if max_entries < 1:
            raise ValueError("de cache heeft minstens één plaats")
        self.max_entries, self._clock = max_entries, clock
        self._lock = threading.Lock()
        self._items: OrderedDict[str, tuple[float, Any]] = OrderedDict()
        self._running: dict[str, threading.Event] = {}
        self.hits = self.misses = self.evictions = self.joined = 0

    def get(self, key: str) -> Any | None:
        with self._lock:
            entry = self._items.get(key)
            if entry is None or entry[0] <= self._clock():
                self._items.pop(key, None)
                self.misses += 1
                return None
            self._items.move_to_end(key)
            self.hits += 1
            return entry[1]

    def put(self, key: str, value: Any, ttl_s: float) -> None:
        if ttl_s <= 0:
            return
        with self._lock:
            self._items[key] = (self._clock() + ttl_s, value)
            self._items.move_to_end(key)
            while len(self._items) > self.max_entries:
                self._items.popitem(last=False)
                self.evictions += 1

    def lead(self, key: str) -> threading.Event | None:
        """``None`` = jij voert de vraag uit (sluit af met ``done``); anders het sein van wie al bezig is."""
        with self._lock:
            running = self._running.get(key)
            if running is None:
                self._running[key] = threading.Event()
                return None
            self.joined += 1
            return running

    def done(self, key: str) -> None:
        with self._lock:
            event = self._running.pop(key, None)
        if event is not None:
            event.set()

    def clear(self) -> int:
        with self._lock:
            n = len(self._items)
            self._items.clear()
            return n

    def stats(self) -> dict[str, Any]:
        with self._lock:
            now = self._clock()
            return {"entries": sum(1 for until, _ in self._items.values() if until > now),
                    "max_entries": self.max_entries, "hits": self.hits, "misses": self.misses,
                    "evictions": self.evictions, "joined": self.joined}
