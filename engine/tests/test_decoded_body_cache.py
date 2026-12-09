from __future__ import annotations

from app.decoded_body_cache import DecodedBodyCache


def test_cache_reuses_and_evicts_least_recent_within_budget() -> None:
    cache = DecodedBodyCache(10)
    calls: list[str] = []

    def decoder(key: str, size: int):
        def decode() -> bytes:
            calls.append(key)
            return b"x" * size
        return decode

    cache.get("a", decoder("a", 4))
    cache.get("b", decoder("b", 4))
    cache.get("a", decoder("a", 4))  # hit; "b" is now least recent
    cache.get("c", decoder("c", 4))  # evicts "b"
    cache.get("a", decoder("a", 4))
    cache.get("b", decoder("b", 4))
    assert calls == ["a", "b", "c", "b"]


def test_cache_returns_but_does_not_keep_an_oversized_body() -> None:
    cache = DecodedBodyCache(4)
    calls = []
    for _ in range(2):
        assert cache.get("big", lambda: calls.append(1) or b"x" * 5) == b"x" * 5
    assert len(calls) == 2
