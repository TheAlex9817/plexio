import time
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from plexio.cache import MemoryCache, RedisCache, CacheType, init_cache


class TestCacheDeep(IsolatedAsyncioTestCase):
    async def test_memory_set_get(self):
        c = MemoryCache()
        await c.set('k', 'v', ttl=10)
        self.assertEqual(await c.get('k'), 'v')

    async def test_memory_expired(self):
        c = MemoryCache()
        with patch('plexio.cache.time.monotonic', side_effect=[10, 10.5, 11.1]):
            await c.set('k', 'v', ttl=1)
            self.assertEqual(await c.get('k'), 'v')
            self.assertIsNone(await c.get('k'))

    async def test_memory_zero_ttl_no_store(self):
        c = MemoryCache()
        await c.set('k', 'v', ttl=0)
        self.assertIsNone(await c.get('k'))

    async def test_memory_close_noop(self):
        c = MemoryCache()
        await c.close()  # no raise

    async def test_init_cache_memory(self):
        from types import SimpleNamespace
        settings = SimpleNamespace(cache_type=CacheType.memory)
        cache = init_cache(settings)
        self.assertIsInstance(cache, MemoryCache)

    async def test_redis_get_decodes_bytes(self):
        r = RedisCache.__new__(RedisCache)
        r._redis = AsyncMock()
        r._redis.get = AsyncMock(return_value=b'hello')
        r.RETRY_TIMES = 1
        r.RETRY_BACKOFF_SEC = 0
        self.assertEqual(await r.get('k'), 'hello')

    async def test_redis_get_none(self):
        r = RedisCache.__new__(RedisCache)
        r._redis = AsyncMock()
        r._redis.get = AsyncMock(return_value=None)
        r.RETRY_TIMES = 1
        r.RETRY_BACKOFF_SEC = 0
        self.assertIsNone(await r.get('k'))

    async def test_redis_set_zero_ttl(self):
        r = RedisCache.__new__(RedisCache)
        r._redis = AsyncMock()
        r.RETRY_TIMES = 1
        await r.set('k', 'v', ttl=0)
        r._redis.set.assert_not_awaited()
