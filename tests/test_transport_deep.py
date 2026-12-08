import asyncio
from unittest import IsolatedAsyncioTestCase

import aiohttp
from yarl import URL

from plexio.plex.transport import (
    PlexConnectionError,
    PlexDecodeError,
    PlexStatusError,
    PlexTimeoutError,
    fetch_json,
)


class FakeResponse:
    def __init__(self, body=b'{}', status=200):
        self.body = body
        self.status = status

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def read(self):
        return self.body


class FakeClient:
    def __init__(self, response=None, error=None):
        self.response = response
        self.error = error
        self.calls = []

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        if self.error:
            raise self.error
        return self.response


class TestTransportDeep(IsolatedAsyncioTestCase):
    async def test_parses_json(self):
        client = FakeClient(FakeResponse(b'{"a": 1}'))
        result = await fetch_json(client, 'GET', URL('https://x'))
        self.assertEqual(result, {'a': 1})

    async def test_status_error_carries_status(self):
        client = FakeClient(FakeResponse(b'nope', status=503))
        with self.assertRaises(PlexStatusError) as raised:
            await fetch_json(client, 'GET', URL('https://x'))
        self.assertEqual(raised.exception.status, 503)

    async def test_decode_error_keeps_payload(self):
        client = FakeClient(FakeResponse(b'not json'))
        with self.assertRaises(PlexDecodeError) as raised:
            await fetch_json(client, 'GET', URL('https://x'))
        self.assertEqual(raised.exception.payload, b'not json')

    async def test_timeout_is_typed(self):
        client = FakeClient(error=asyncio.TimeoutError())
        with self.assertRaises(PlexTimeoutError):
            await fetch_json(client, 'GET', URL('https://x'))

    async def test_client_error_is_typed(self):
        client = FakeClient(error=aiohttp.ClientConnectionError())
        with self.assertRaises(PlexConnectionError):
            await fetch_json(client, 'GET', URL('https://x'))

    async def test_omits_none_headers_and_params(self):
        client = FakeClient(FakeResponse())
        await fetch_json(client, 'GET', URL('https://x'))
        _method, _url, kwargs = client.calls[0]
        self.assertNotIn('headers', kwargs)
        self.assertNotIn('params', kwargs)

    def test_error_contract_maps_each_type(self):
        from plexio.main import plex_error_response
        from plexio.plex.transport import PlexUnauthorizedError

        cases = [
            (PlexTimeoutError(), 504, 'plex-timeout'),
            (PlexStatusError(503), 502, 'plex-upstream-503'),
            (PlexDecodeError(b'x'), 502, 'plex-bad-response'),
            (PlexUnauthorizedError(), 502, 'plex-auth-expired'),
            (PlexConnectionError(), 502, 'plex-unreachable'),
        ]
        for exc, expected, expected_code in cases:
            with self.subTest(exc=type(exc).__name__):
                response = plex_error_response(exc)
                self.assertEqual(response.status_code, expected)
                body = __import__('json').loads(response.body)
                self.assertEqual(body['code'], expected_code)
                self.assertEqual(response.headers['x-plexio-error'], expected_code)
