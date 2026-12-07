"""Second hardening pass over the shared Plex transport and ``get_json``.

RED tests pin genuine bugs found by exercising the transport against a real
aiohttp server:

* ``_request`` always forwarded ``timeout``, so its default ``None`` was
  turned into ``ClientTimeout(total=None)`` by aiohttp, silently disabling
  the session timeout instead of using it.
* ``fetch_json`` only treated ``>= 400`` as an error, so with redirects
  disabled a 3xx response was parsed as if it were a successful body.
* ``errors='ignore'`` on the body decode silently *deleted* invalid bytes,
  which can merge or truncate data inside a JSON string.
* ``get_json`` re-raised the raw ``JSONDecodeError`` for an invalid body,
  escaping the typed contract as a 500 instead of a mapped 502.

The remaining tests characterize behavior that already worked and must keep
working.
"""

import asyncio
from unittest import IsolatedAsyncioTestCase

import aiohttp
from fastapi import HTTPException
from yarl import URL

from plexio.plex.transport import (
    PlexConnectionError,
    PlexDecodeError,
    PlexStatusError,
    PlexTimeoutError,
    fetch_json,
    fetch_status,
)
from plexio.plex.utils import PlexUnauthorizedError, get_json

URL_ = URL('https://plex.example.test')


class FakeResponse:
    def __init__(self, body=b'{}', status=200, read_error=None):
        self.body = body
        self.status = status
        self.read_error = read_error

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def read(self):
        if self.read_error is not None:
            raise self.read_error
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


class RequestOptionTests(IsolatedAsyncioTestCase):
    async def test_omitted_timeout_leaves_session_default_in_place(self):
        # BUG: timeout=None was forwarded, which aiohttp reads as "no timeout".
        client = FakeClient(FakeResponse())
        await fetch_json(client, 'GET', URL_)
        _method, _url, kwargs = client.calls[0]
        self.assertNotIn('timeout', kwargs)

    async def test_explicit_timeout_is_forwarded(self):
        client = FakeClient(FakeResponse())
        await fetch_json(client, 'GET', URL_, timeout=7)
        self.assertEqual(client.calls[0][2]['timeout'], 7)

    async def test_allow_redirects_defaults_to_true(self):
        client = FakeClient(FakeResponse())
        await fetch_json(client, 'GET', URL_)
        self.assertIs(client.calls[0][2]['allow_redirects'], True)

    async def test_allow_redirects_false_is_forwarded(self):
        client = FakeClient(FakeResponse())
        await fetch_json(client, 'GET', URL_, allow_redirects=False)
        self.assertIs(client.calls[0][2]['allow_redirects'], False)

    async def test_empty_params_dict_is_forwarded(self):
        client = FakeClient(FakeResponse())
        await fetch_json(client, 'GET', URL_, params={})
        self.assertEqual(client.calls[0][2]['params'], {})

    async def test_empty_headers_dict_is_forwarded(self):
        client = FakeClient(FakeResponse())
        await fetch_json(client, 'GET', URL_, headers={})
        self.assertEqual(client.calls[0][2]['headers'], {})


class ResponseEdgeTests(IsolatedAsyncioTestCase):
    async def test_status_exactly_400_raises_status_error(self):
        client = FakeClient(FakeResponse(b'bad request', status=400))
        with self.assertRaises(PlexStatusError) as raised:
            await fetch_json(client, 'GET', URL_)
        self.assertEqual(raised.exception.status, 400)

    async def test_unfollowed_redirect_is_a_status_error(self):
        # BUG: a 3xx with allow_redirects=False fell through to JSON parsing.
        client = FakeClient(FakeResponse(b'<html>login</html>', status=302))
        with self.assertRaises(PlexStatusError) as raised:
            await fetch_json(client, 'GET', URL_, allow_redirects=False)
        self.assertEqual(raised.exception.status, 302)

    async def test_empty_body_is_a_decode_error_with_empty_payload(self):
        client = FakeClient(FakeResponse(b''))
        with self.assertRaises(PlexDecodeError) as raised:
            await fetch_json(client, 'GET', URL_)
        self.assertEqual(raised.exception.payload, b'')

    async def test_invalid_utf8_bytes_are_not_silently_deleted(self):
        # BUG: errors='ignore' turned this into {'t': 'xy'}.
        client = FakeClient(FakeResponse(b'{"t":"x\xffy"}'))
        result = await fetch_json(client, 'GET', URL_)
        self.assertEqual(result, {'t': 'x\ufffdy'})

    async def test_payload_error_while_reading_is_a_connection_error(self):
        client = FakeClient(
            FakeResponse(read_error=aiohttp.ClientPayloadError('broken'))
        )
        with self.assertRaises(PlexConnectionError):
            await fetch_json(client, 'GET', URL_)

    async def test_fetch_status_returns_status_without_parsing_body(self):
        client = FakeClient(FakeResponse(b'not json', status=204))
        self.assertEqual(await fetch_status(client, 'GET', URL_), 204)


class GetJsonMappingTests(IsolatedAsyncioTestCase):
    async def test_401_and_403_raise_unauthorized(self):
        for status in (401, 403):
            with self.subTest(status=status):
                client = FakeClient(FakeResponse(b'nope', status=status))
                with self.assertRaises(PlexUnauthorizedError):
                    await get_json(client, URL_)

    async def test_other_4xx_and_5xx_map_to_bad_gateway(self):
        for status in (400, 404, 500, 503):
            with self.subTest(status=status):
                client = FakeClient(FakeResponse(b'nope', status=status))
                with self.assertRaises(HTTPException) as raised:
                    await get_json(client, URL_)
                self.assertEqual(raised.exception.status_code, 502)
                self.assertEqual(
                    raised.exception.detail, 'Received error from plex server'
                )

    async def test_server_disconnected_has_its_own_detail(self):
        client = FakeClient(error=aiohttp.ServerDisconnectedError())
        with self.assertRaises(HTTPException) as raised:
            await get_json(client, URL_)
        self.assertEqual(raised.exception.status_code, 502)
        self.assertEqual(
            raised.exception.detail, 'Plex server disconnected error'
        )

    async def test_other_client_error_has_connection_detail(self):
        client = FakeClient(error=aiohttp.ClientConnectionError())
        with self.assertRaises(HTTPException) as raised:
            await get_json(client, URL_)
        self.assertEqual(raised.exception.status_code, 502)
        self.assertEqual(
            raised.exception.detail, 'Plex server connection error'
        )

    async def test_timeout_maps_to_gateway_timeout(self):
        client = FakeClient(error=asyncio.TimeoutError())
        with self.assertRaises(HTTPException) as raised:
            await get_json(client, URL_)
        self.assertEqual(raised.exception.status_code, 504)

    async def test_invalid_json_maps_to_bad_gateway(self):
        # BUG: the raw JSONDecodeError escaped as a 500.
        client = FakeClient(FakeResponse(b'not json'))
        with self.assertRaises(HTTPException) as raised:
            await get_json(client, URL_)
        self.assertEqual(raised.exception.status_code, 502)
        self.assertEqual(
            raised.exception.detail, 'Plex server returned an invalid response'
        )
