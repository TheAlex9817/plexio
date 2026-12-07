import asyncio
import time
from abc import ABC, abstractmethod
from enum import Enum
from typing import Any

from redis.asyncio import Redis
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import TimeoutError as RedisTimeoutError

REDIS_TRANSIENT_ERRORS = (RedisConnectionError, RedisTimeoutError)

PLEX_CACHE_TTL = 24 * 60 * 60


class CacheType(Enum):
    memory = 'memory'
    redis = 'redis'


def init_cache(settings: Any) -> 'AbstractCache':
    if settings.cache_type is CacheType.memory:
        return MemoryCache()
    if settings.cache_type is CacheType.redis:
        return RedisCache(settings.redis_url)
    raise NotImplementedError(f'Cache type {settings.cache_type} not implemented')


class AbstractCache(ABC):
    @abstractmethod
    async def set(self, key: Any, value: Any, *, ttl: int = PLEX_CACHE_TTL) -> None:
        ...

    @abstractmethod
    async def get(self, key: Any) -> Any:
        ...

    @abstractmethod
    async def close(self) -> None:
        ...


class MemoryCache(AbstractCache):
    def __init__(self) -> None:
        self._cache: dict[Any, tuple[Any, float]] = {}

    async def set(self, key: Any, value: Any, *, ttl: int = PLEX_CACHE_TTL) -> None:
        if ttl <= 0:
            return
        self._cache[key] = (value, time.monotonic() + ttl)

    async def get(self, key: Any) -> Any:
        cached = self._cache.get(key)
        if cached is None:
            return None
        value, expires_at = cached
        if time.monotonic() >= expires_at:
            if self._cache.get(key) is cached:
                del self._cache[key]
            return None
        return value

    async def close(self) -> None:
        return None


class RedisCache(AbstractCache):
    RETRY_TIMES = 3
    RETRY_BACKOFF_SEC = 1

    def __init__(self, redis_url: str) -> None:
        self._redis = Redis.from_url(url=redis_url)

    async def set(self, key: Any, value: Any, *, ttl: int = PLEX_CACHE_TTL) -> None:
        if ttl <= 0:
            return
        for attempt in range(self.RETRY_TIMES):
            try:
                await self._redis.set(key, value, ex=ttl)
                return
            except REDIS_TRANSIENT_ERRORS:
                if attempt < self.RETRY_TIMES - 1:
                    await asyncio.sleep(self.RETRY_BACKOFF_SEC)

    async def get(self, key: Any) -> Any:
        for attempt in range(self.RETRY_TIMES):
            try:
                value = await self._redis.get(key)
                if value is None:
                    return None
                if isinstance(value, (bytes, bytearray)):
                    try:
                        return value.decode()
                    except UnicodeDecodeError:
                        return None
                return value
            except REDIS_TRANSIENT_ERRORS:
                if attempt < self.RETRY_TIMES - 1:
                    await asyncio.sleep(self.RETRY_BACKOFF_SEC)
        return None

    async def close(self) -> None:
        await self._redis.close()
