import json
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from plexio.models.stremio import StremioStreamsResponse, StremioStream
from plexio.stream_cache import (
    serialize_stream_response,
    deserialize_stream_response,
    cache_get,
    cache_set,
    cached_model_list,
    configuration_cache_namespace,
    resource_cache_key,
)


class StreamCacheDeepTests(IsolatedAsyncioTestCase):
    async def test_roundtrip_preserves_response(self):
        token = 'tok-123'
        response = StremioStreamsResponse(
            streams=[StremioStream(name='Plex', description='d', url=f'https://x/f?X-Plex-Token={token}')]
        )
        serialized = serialize_stream_response(response, token)
        self.assertNotIn(token, serialized)
        restored = deserialize_stream_response(serialized, token)
        self.assertEqual(restored, response)

    async def test_empty_token_no_replacement(self):
        response = StremioStreamsResponse(streams=[])
        serialized = serialize_stream_response(response, '')
        self.assertEqual(deserialize_stream_response(serialized, ''), response)

    async def test_cache_get_none_cache(self):
        self.assertIsNone(await cache_get(None, 'k'))

    async def test_cache_set_none_cache(self):
        await cache_set(None, 'k', 'v', ttl=10)  # no raise

    async def test_cache_set_zero_ttl(self):
        cache = AsyncMock()
        await cache_set(cache, 'k', 'v', ttl=0)
        cache.set.assert_not_awaited()

    async def test_cached_model_list_none_cache(self):
        async def loader():
            return []
        value, hit = await cached_model_list(cache=None, key='k', model=dict, loader=loader, ttl=10)
        self.assertEqual(value, [])
        self.assertFalse(hit)

    async def test_cached_model_list_invalid_cached(self):
        cache = AsyncMock()
        cache.get = AsyncMock(return_value='not-json')
        async def loader():
            return [M(a=1)]
        # model must be a BaseModel subclass; use dict won't validate. Use a simple pydantic.
        from pydantic import BaseModel
        class M(BaseModel):
            a: int
        value, hit = await cached_model_list(cache=cache, key='k', model=M, loader=loader, ttl=10)
        self.assertFalse(hit)

    async def test_resource_cache_key_deterministic(self):
        k1 = resource_cache_key('ns', 'res', 'id')
        k2 = resource_cache_key('ns', 'res', 'id')
        self.assertEqual(k1, k2)
        self.assertNotEqual(resource_cache_key('ns', 'res', 'id2'), k1)

    async def test_configuration_cache_namespace_stable(self):
        from types import SimpleNamespace
        cfg = SimpleNamespace(a=1, b=2)
        ns1 = configuration_cache_namespace(cfg)
        ns2 = configuration_cache_namespace(cfg)
        self.assertEqual(ns1, ns2)
        self.assertEqual(len(ns1), 64)
