"""Decoded copies of compressed bodies, for reading them in chunks.

A window from the middle of a compressed stream cannot be decoded by itself,
so the detail pane's later chunks come from one decoded copy rather than
decoding again from the start for every chunk.
"""

from __future__ import annotations

import threading
from collections import OrderedDict
from collections.abc import Callable, Hashable


class DecodedBodyCache:
    """A small LRU of decoded bodies bounded by their total size."""

    def __init__(self, max_bytes: int) -> None:
        self._max_bytes = max_bytes
        self._bytes = 0
        self._entries: OrderedDict[Hashable, bytes] = OrderedDict()
        self._lock = threading.Lock()

    def get(self, key: Hashable, decode: Callable[[], bytes]) -> bytes:
        with self._lock:
            body = self._entries.get(key)
            if body is not None:
                self._entries.move_to_end(key)
                return body
        # Decode outside the lock; a concurrent miss only repeats the work.
        body = decode()
        with self._lock:
            if key not in self._entries and len(body) <= self._max_bytes:
                self._entries[key] = body
                self._bytes += len(body)
                while self._bytes > self._max_bytes:
                    _, evicted = self._entries.popitem(last=False)
                    self._bytes -= len(evicted)
        return body

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()
            self._bytes = 0


__all__ = ["DecodedBodyCache"]
