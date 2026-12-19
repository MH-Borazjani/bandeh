# Copyright (C) 2026 Mohammadhossein Borazjani
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU Affero General Public License for more details.
#
# You should have received a copy of the GNU Affero General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.
"""Cache layer: Redis when it is reachable, in-memory fallback when not.

Why two backends: Redis is the real cache in production (compose.yaml
runs redis:7), but tests and local development must never REQUIRE a live
Redis. Both backends share one small interface — ``get`` / ``set`` /
``delete`` / ``delete_by_prefix`` — so callers never know which one they
are using, and tests run entirely on the in-memory backend.

Rules callers must follow:
- Cache only data that is safe to show again: public content, never a
  user's cart, account, or order.
- Every cached value has a TTL (time to live). Nothing lives forever.
- When the underlying data changes, delete the key (delete-on-change)
  instead of waiting for the TTL. A stale price is worse than a slow page.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from collections.abc import AsyncIterator, Awaitable
from typing import Annotated, Protocol, cast

from fastapi import Depends

logger = logging.getLogger("bandeh.cache")


class Cache(Protocol):
    """The small interface every cache backend implements."""

    async def get(self, key: str) -> str | None:
        """Return the cached value, or None on a miss (or an expired key)."""
        ...

    async def set(self, key: str, value: str, ttl_seconds: int) -> None:
        """Store a value that expires after ``ttl_seconds``."""
        ...

    async def delete(self, key: str) -> None:
        """Remove one key (a no-op when the key does not exist)."""
        ...

    async def delete_by_prefix(self, prefix: str) -> int:
        """Remove every key starting with ``prefix``; return how many were removed."""
        ...


def make_key(*parts: str) -> str:
    """Build a namespaced cache key, e.g. ``bandeh:landing:content``."""
    return ":".join(["bandeh", *parts])


class MemoryCache:
    """In-memory cache: a dict with expiry timestamps.

    Used in tests and as the automatic fallback when Redis is unreachable.
    One instance per process; values die with the process (which is fine —
    a cache is never the source of truth).
    """

    def __init__(self) -> None:
        self._store: dict[str, tuple[str, float]] = {}

    async def get(self, key: str) -> str | None:
        entry = self._store.get(key)
        if entry is None:
            return None
        value, expires_at = entry
        if time.monotonic() >= expires_at:
            del self._store[key]
            return None
        return value

    async def set(self, key: str, value: str, ttl_seconds: float) -> None:
        self._store[key] = (value, time.monotonic() + ttl_seconds)

    async def delete(self, key: str) -> None:
        self._store.pop(key, None)

    async def delete_by_prefix(self, prefix: str) -> int:
        doomed = [key for key in self._store if key.startswith(prefix)]
        for key in doomed:
            del self._store[key]
        return len(doomed)


class CacheClientProtocol(Protocol):
    """The subset of async Redis commands RedisCache needs."""

    def get(self, key: str, /) -> Awaitable[str | bytes | None]:
        """Return a cached value or None."""
        ...

    def set(
        self,
        key: str,
        value: str,
        /,
        ex: int | None = None,
    ) -> Awaitable[object]:
        """Store a value with an optional TTL in seconds."""
        ...

    def delete(self, *keys: str | bytes) -> Awaitable[object]:
        """Delete one or more keys."""
        ...

    def scan_iter(self, *, match: str) -> AsyncIterator[str | bytes]:
        """Iterate keys matching ``match``."""
        ...


class RedisClientProtocol(CacheClientProtocol, Protocol):
    """Minimal async Redis client interface used by shared state + cache."""

    def set(
        self,
        key: str,
        value: str,
        /,
        ex: int | None = None,
        nx: bool = False,
    ) -> Awaitable[bool | None]:
        """Store a value with an optional TTL and/or NX semantics."""
        ...

    def delete(self, *keys: str | bytes) -> Awaitable[int]:
        """Delete one or more keys; return how many were removed."""
        ...

    def ttl(self, key: str, /) -> Awaitable[int]:
        """Remaining TTL in seconds (-1 when the key has none)."""
        ...

    def zremrangebyscore(
        self, key: str, min_value: float | str, max_value: float | str, /
    ) -> Awaitable[int]:
        """Remove sorted-set members within a score range."""
        ...

    def zcard(self, key: str, /) -> Awaitable[int]:
        """Number of members in a sorted set."""
        ...

    def zadd(self, key: str, mapping: dict[str, float], /) -> Awaitable[int]:
        """Add members to a sorted set with their scores."""
        ...

    def zrem(self, key: str, *members: str) -> Awaitable[int]:
        """Remove specific members from a sorted set."""
        ...

    def expire(self, key: str, seconds: int, /) -> Awaitable[bool]:
        """Set a key's expiry in seconds."""
        ...

    def zrange(
        self,
        key: str,
        start: int,
        end: int,
        /,
        *,
        withscores: bool = False,
    ) -> Awaitable[list[tuple[str | bytes, float]] | list[str | bytes]]:
        """Return a range of sorted-set members, optionally with scores."""
        ...

    def scan_iter(self, *, match: str) -> AsyncIterator[str | bytes]:
        """Iterate keys matching ``match``."""
        ...


class RedisCache:
    """Redis-backed cache (``redis.asyncio``). Production backend."""

    def __init__(self, client: CacheClientProtocol) -> None:
        # Structural Protocol avoids importing redis at module load time so
        # MemoryCache and tests work even when the redis package is absent.
        self._client = client

    async def get(self, key: str) -> str | None:
        value = await self._client.get(key)
        if isinstance(value, bytes):
            return value.decode("utf-8")
        return value

    async def set(self, key: str, value: str, ttl_seconds: int) -> None:
        await self._client.set(key, value, ex=ttl_seconds)

    async def delete(self, key: str) -> None:
        await self._client.delete(key)

    async def delete_by_prefix(self, prefix: str) -> int:
        # SCAN (not KEYS): never blocks the Redis server on a big keyspace.
        removed = 0
        async for key in self._client.scan_iter(match=f"{prefix}*"):
            await self._client.delete(key)
            removed += 1
        return removed


_cache: Cache | None = None
_cache_lock: asyncio.Lock | None = None


def _resolve_redis_url() -> str:
    """Resolve the Redis URL: explicit ``REDIS_URL`` wins, else settings.

    Deployment sets ``REDIS_HOST``/``REDIS_PORT`` (compose.prod.yaml has
    the container named ``cache``), so reading only ``REDIS_URL`` used to
    try ``localhost:6379`` inside the web container and silently fall
    back to the per-process memory cache every time.
    """
    explicit = os.environ.get("REDIS_URL")
    if explicit:
        return explicit
    try:
        from env_settings import get_settings

        settings = get_settings()
        return f"redis://{settings.redis_host}:{settings.redis_port}/0"
    except Exception:  # noqa: BLE001 - missing settings = local default
        return "redis://localhost:6379"


def _is_production() -> bool:
    """True when the app runs with ENVIRONMENT=production."""
    try:
        from env_settings import get_settings

        return get_settings().environment == "production"
    except Exception:  # noqa: BLE001
        return os.environ.get("ENVIRONMENT", "").lower() == "production"


async def _build_cache() -> Cache:
    """Try Redis once; fall back to memory when it is unreachable.

    A failed Redis must never take the shop down — the fallback only costs
    speed, never correctness. In production the fallback is logged as an
    error (and names the URL) so a misconfigured host is never silent.
    """
    url = _resolve_redis_url()
    client = None
    try:
        import redis.asyncio

        client = redis.asyncio.from_url(
            url,
            decode_responses=True,
            socket_connect_timeout=1.0,
            socket_timeout=1.0,
        )
        await client.ping()
        logger.info("Cache backend: Redis at %s", url)
        return RedisCache(client)
    except Exception as exc:  # noqa: BLE001 - any Redis failure means fallback
        if client is not None:
            try:
                await client.aclose()
            except Exception:  # noqa: BLE001
                pass
        log = logger.error if _is_production() else logger.warning
        log(
            "Redis unavailable at %s (%s), using per-process in-memory cache",
            url,
            exc,
        )
        return MemoryCache()


async def get_cache() -> Cache:
    """Dependency: return the process-wide cache (built once, lazily)."""
    global _cache, _cache_lock
    if _cache is not None:
        return _cache
    if _cache_lock is None:
        _cache_lock = asyncio.Lock()
    async with _cache_lock:
        if _cache is None:
            _cache = await _build_cache()
    return _cache


async def get_redis_client() -> RedisClientProtocol | None:
    """Raw Redis client when Redis is the active backend, else None.

    Shared state (OTP codes, rate-limit windows) uses this so several
    workers see the same data. When Redis is unavailable the cache is
    MemoryCache and callers fall back to their in-process store.
    """
    cache = await get_cache()
    if isinstance(cache, RedisCache):
        # A RedisCache is only built around a real redis.asyncio client,
        # which implements the full shared-state command set.
        return cast(RedisClientProtocol, cache._client)  # noqa: SLF001
    return None


def reset_cache_for_tests() -> None:
    """Drop the cached backend (tests only) so the next get_cache rebuilds."""
    global _cache, _cache_lock
    _cache = None
    _cache_lock = None


# Reusable FastAPI dependency alias for the cache
CacheDep = Annotated[Cache, Depends(get_cache)]


__all__ = [
    "Cache",
    "CacheClientProtocol",
    "CacheDep",
    "MemoryCache",
    "RedisCache",
    "RedisClientProtocol",
    "get_cache",
    "get_redis_client",
    "make_key",
    "reset_cache_for_tests",
]
