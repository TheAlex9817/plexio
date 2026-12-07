"""Second hardening pass over ``plexio.cache`` and ``plexio.stream_cache``.

RED tests pin genuine bugs found by exercising the cache helpers directly:

* ``MemoryCache.get`` validated an entry and then deleted it *by key*, so an
  entry refreshed between the read and the delete was discarded even though it
  was still valid.
* ``RedisCache`` retried connection errors but let a transient
  ``redis.exceptions.TimeoutError`` escape, so one slow round-trip failed the
  whole cache operation instead of retrying like any other transient error.
* ``serialize_stream_response``/``deserialize_stream_response`` used fixed
  placeholder strings without escaping them, so a payload that already
  contained a placeholder was rewritten into the access token on read.
* ``configuration_cache_namespace`` fell back to ``vars()`` for every non-dict
  configuration, which raises ``TypeError`` for objects without ``__dict__``
  (lists, ints, slotted classes).

The remaining tests characterize behavior that already worked and must keep
working: ``ttl <= 0`` never stores, undecodable bytes are treated as a miss,
Redis retry exhaustion is bounded, and a corrupt cached model list falls back
to the loader and is re-cached.
"""

import os
import re
import time
import unittest
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch
from urllib.parse import quote

from pydantic import BaseModel
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import TimeoutError as RedisTimeoutError

from plexio.cache import MemoryCache, RedisCache
from plexio.models.stremio import StremioStream, StremioStreamsResponse
from plexio.stream_cache import (
    cache_get,
    cache_set,
    cached_model_list,
    configuration_cache_namespace,
    deserialize_stream_response,
    serialize_stream_response,
)

_TOKEN_PLACEHOLDER = '__PLEXIO_ACCESS_TOKEN__'
_ENCODED_TOKEN_PLACEHOLDER = '__PLEXIO_ENCODED_ACCESS_TOKEN__'


def _redis_cache(*, retry_times=3, backoff=0):
    cache = RedisCache.__new__(RedisCache)
    cache._redis = AsyncMock()
    cache.RETRY_TIMES = retry_times
    cache.RETRY_BACKOFF_SEC = backoff
    return cache


def _response(description='Direct Play', url=None):
    return StremioStreamsResponse(
        streams=[StremioStream(name='Plex', description=description, url=url)]
    )


class ExpiredEntryRaceTests(IsolatedAsyncioTestCase):
    async def test_expired_get_keeps_entry_refreshed_after_read(self):
        cache = MemoryCache()
        await cache.set('key', 'stale', ttl=1)
        real_monotonic = time.monotonic
        calls = 0

        def racing_monotonic():
            # Simulates a concurrent set() refreshing the key after get() read
            # the old tuple but before it decides the entry is expired.
            nonlocal calls
            calls += 1
            if calls == 1:
                cache._cache['key'] = ('fresh', real_monotonic() + 100)
            return real_monotonic() + 10

        with patch('plexio.cache.time.monotonic', side_effect=racing_monotonic):
            self.assertIsNone(await cache.get('key'))

        self.assertEqual(cache._cache['key'][0], 'fresh')
        self.assertEqual(await cache.get('key'), 'fresh')


class RedisRetryTests(IsolatedAsyncioTestCase):
    async def test_get_retries_transient_timeout(self):
        cache = _redis_cache()
        cache._redis.get = AsyncMock(
            side_effect=[RedisTimeoutError('slow'), b'ok']
        )
        self.assertEqual(await cache.get('key'), 'ok')
        self.assertEqual(cache._redis.get.await_count, 2)

    async def test_set_retries_transient_timeout(self):
        cache = _redis_cache()
        cache._redis.set = AsyncMock(
            side_effect=[RedisTimeoutError('slow'), None]
        )
        await cache.set('key', 'value', ttl=10)
        self.assertEqual(cache._redis.set.await_count, 2)

    async def test_get_retry_exhaustion_is_bounded(self):
        cache = _redis_cache()
        cache._redis.get = AsyncMock(side_effect=RedisConnectionError('down'))
        with patch('plexio.cache.asyncio.sleep', new=AsyncMock()) as sleep:
            self.assertIsNone(await cache.get('key'))
        self.assertEqual(cache._redis.get.await_count, 3)
        self.assertEqual(sleep.await_count, 2)

    async def test_set_retry_exhaustion_is_bounded(self):
        cache = _redis_cache()
        cache._redis.set = AsyncMock(side_effect=RedisConnectionError('down'))
        with patch('plexio.cache.asyncio.sleep', new=AsyncMock()) as sleep:
            await cache.set('key', 'value', ttl=10)
        self.assertEqual(cache._redis.set.await_count, 3)
        self.assertEqual(sleep.await_count, 2)


class TokenPlaceholderTests(IsolatedAsyncioTestCase):
    def test_literal_placeholder_in_payload_survives_roundtrip(self):
        response = _response(description=_TOKEN_PLACEHOLDER)
        serialized = serialize_stream_response(response, 'tok-123')
        self.assertEqual(
            deserialize_stream_response(serialized, 'tok-123'), response
        )

    def test_literal_placeholder_survives_when_token_is_substring(self):
        # 'ACCESS' is a substring of the placeholder, so a naive
        # escape-then-replace still mangles the literal placeholder.
        response = _response(description=_ENCODED_TOKEN_PLACEHOLDER)
        serialized = serialize_stream_response(response, 'ACCESS')
        self.assertEqual(
            deserialize_stream_response(serialized, 'ACCESS'), response
        )

    def test_encoded_token_roundtrip(self):
        token = 'tok with spaces/percent%'
        response = _response(
            url=f'https://plex.example/file?X-Plex-Token={quote(token, safe="")}'
        )
        serialized = serialize_stream_response(response, token)
        self.assertNotIn(token, serialized)
        self.assertNotIn(quote(token, safe=''), serialized)
        self.assertEqual(deserialize_stream_response(serialized, token), response)

    def test_empty_token_leaves_payload_untouched(self):
        response = _response(description=_TOKEN_PLACEHOLDER)
        serialized = serialize_stream_response(response, '')
        self.assertEqual(deserialize_stream_response(serialized, ''), response)


class NamespaceTests(unittest.TestCase):
    def test_dict_configuration_is_stable_regardless_of_order(self):
        self.assertEqual(
            configuration_cache_namespace({'a': 1, 'b': 2}),
            configuration_cache_namespace({'b': 2, 'a': 1}),
        )

    def test_non_dict_without_dunder_dict_is_hashed(self):
        self.assertEqual(
            configuration_cache_namespace([1, 2]), configuration_cache_namespace([1, 2])
        )
        self.assertNotEqual(
            configuration_cache_namespace([1, 2]), configuration_cache_namespace([1, 3])
        )
        self.assertEqual(len(configuration_cache_namespace(3)), 64)

    def test_slotted_configuration_is_hashed_stably(self):
        class Slotted:
            __slots__ = ('a', 'b')

            def __init__(self, a, b):
                self.a = a
                self.b = b

            def __repr__(self):
                return f'Slotted(a={self.a!r}, b={self.b!r})'

        self.assertEqual(
            configuration_cache_namespace(Slotted(1, 2)),
            configuration_cache_namespace(Slotted(1, 2)),
        )
        self.assertNotEqual(
            configuration_cache_namespace(Slotted(1, 2)),
            configuration_cache_namespace(Slotted(1, 3)),
        )


class TtlTests(IsolatedAsyncioTestCase):
    async def test_memory_negative_ttl_does_not_store(self):
        cache = MemoryCache()
        await cache.set('key', 'value', ttl=-1)
        self.assertIsNone(await cache.get('key'))

    async def test_redis_negative_ttl_does_not_call_set(self):
        cache = _redis_cache()
        await cache.set('key', 'value', ttl=-1)
        cache._redis.set.assert_not_awaited()

    async def test_cache_set_negative_ttl_does_not_call_set(self):
        cache = AsyncMock()
        await cache_set(cache, 'key', 'value', ttl=-1)
        cache.set.assert_not_awaited()


class BytesDecodeTests(IsolatedAsyncioTestCase):
    async def test_cache_get_decodes_valid_bytes(self):
        cache = AsyncMock()
        cache.get = AsyncMock(return_value=b'hello')
        self.assertEqual(await cache_get(cache, 'key'), 'hello')

    async def test_cache_get_undecodable_bytes_is_a_miss(self):
        cache = AsyncMock()
        cache.get = AsyncMock(return_value=b'\xff\xfe')
        self.assertIsNone(await cache_get(cache, 'key'))

    async def test_redis_get_undecodable_bytes_is_a_miss(self):
        cache = _redis_cache(retry_times=1)
        cache._redis.get = AsyncMock(return_value=b'\xff\xfe')
        self.assertIsNone(await cache.get('key'))
        self.assertEqual(cache._redis.get.await_count, 1)


class CachedModelListTests(IsolatedAsyncioTestCase):
    class Model(BaseModel):
        a: int

    async def test_invalid_json_falls_back_to_loader_and_recaches(self):
        cache = AsyncMock()
        cache.get = AsyncMock(return_value='not-json')
        cache.set = AsyncMock()
        calls = 0

        async def loader():
            nonlocal calls
            calls += 1
            return [self.Model(a=1)]

        value, hit = await cached_model_list(
            cache=cache, key='key', model=self.Model, loader=loader, ttl=10
        )
        self.assertEqual((value, hit, calls), ([self.Model(a=1)], False, 1))
        cache.set.assert_awaited_once()

    async def test_invalid_model_falls_back_to_loader(self):
        cache = AsyncMock()
        cache.get = AsyncMock(return_value='[{"a": "not-an-int"}]')
        cache.set = AsyncMock()

        async def loader():
            return [self.Model(a=2)]

        value, hit = await cached_model_list(
            cache=cache, key='key', model=self.Model, loader=loader, ttl=10
        )
        self.assertEqual((value, hit), ([self.Model(a=2)], False))

    async def test_valid_cached_value_is_a_hit_without_loading(self):
        cache = AsyncMock()
        cache.get = AsyncMock(return_value='[{"a": 7}]')

        async def loader():
            raise AssertionError('loader must not run on a cache hit')

        value, hit = await cached_model_list(
            cache=cache, key='key', model=self.Model, loader=loader, ttl=10
        )
        self.assertEqual((value, hit), ([self.Model(a=7)], True))


class MemoryCacheBoundaryTests(IsolatedAsyncioTestCase):
    async def test_entry_expires_exactly_at_ttl(self):
        cache = MemoryCache()
        with patch('plexio.cache.time.monotonic', side_effect=[10, 11]):
            await cache.set('key', 'value', ttl=1)
            self.assertIsNone(await cache.get('key'))


def _legacy_serialize(response, access_token):
    serialized = response.model_dump_json(by_alias=True, exclude_none=True)
    if not access_token:
        return serialized
    encoded = quote(access_token, safe='')
    if encoded != access_token:
        serialized = serialized.replace(encoded, _ENCODED_TOKEN_PLACEHOLDER)
    return serialized.replace(access_token, _TOKEN_PLACEHOLDER)


def _legacy_deserialize(serialized, access_token):
    if access_token:
        serialized = serialized.replace(_TOKEN_PLACEHOLDER, access_token)
        serialized = serialized.replace(
            _ENCODED_TOKEN_PLACEHOLDER, quote(access_token, safe='')
        )
    return StremioStreamsResponse.model_validate_json(serialized)


@unittest.skipUnless(
    os.environ.get('PLEXIO_BENCH'), 'set PLEXIO_BENCH=1 to run benchmarks'
)
class SerializeBenchmarkTests(unittest.TestCase):
    def test_serialize_roundtrip_before_after(self):
        token = 'plex-token-0123456789abcdef'
        response = StremioStreamsResponse(
            streams=[
                StremioStream(
                    name='Plex',
                    description='Direct Play',
                    url=(
                        'https://plex.example/file?X-Plex-Token='
                        f'{token}&media={index}'
                    ),
                )
                for index in range(20)
            ]
        )
        iterations = 5000

        def measure(serialize, deserialize):
            for _ in range(100):
                deserialize(serialize(response, token), token)
            start = time.perf_counter()
            for _ in range(iterations):
                deserialize(serialize(response, token), token)
            return (time.perf_counter() - start) / iterations * 1e6

        before = measure(_legacy_serialize, _legacy_deserialize)
        after = measure(serialize_stream_response, deserialize_stream_response)
        print(
            f'\nserialize+deserialize: before={before:.2f}us '
            f'after={after:.2f}us'
        )
