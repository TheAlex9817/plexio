"""Second hardening pass over the playback proxy and Plex router helpers.

RED tests pin genuine defects found by exercising the real aiohttp/Starlette
behaviour these modules rely on:

* Both playback paths re-emitted upstream headers verbatim, but Starlette
  encodes header values as latin-1. A Plex ``Content-Disposition`` carrying a
  UTF-8 filename (decoded by aiohttp into real unicode) therefore turned a
  HEAD probe or a streamed GET into an unhandled ``UnicodeEncodeError`` (500)
  instead of a playable response.
* A refused connection to the Plex server escaped ``proxy_playback`` as
  ``aiohttp.ClientConnectorError`` (500) because only the handshake timeout
  was mapped. Every other Plex call in the app maps transport failures to a
  gateway error, so the playback proxy must too.
* ``b64decode_path`` used the non-validating base64 decoder, which silently
  *discards* characters outside the alphabet. A corrupt token decoded to a
  different path (or an empty one) instead of raising the documented
  ``ValueError``.

The remaining tests are characterization guards for behaviour that already
worked and must keep working.
"""

import asyncio
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, TestCase

import aiohttp
from fastapi import HTTPException, status
from yarl import URL

from plexio.plex.playback import b64decode_path, proxy_playback


class FakeContent:
    def __init__(self, chunks):
        self.chunks = list(chunks)

    async def read(self, _size):
        return self.chunks.pop(0) if self.chunks else b''


class FakeResponse:
    def __init__(self, *, headers=None, status=200, chunks=()):
        self.headers = headers or {}
        self.status = status
        self.content = FakeContent(chunks)
        self.closed = False

    def __await__(self):
        async def resolve():
            return self

        return resolve().__await__()

    def close(self):
        self.closed = True


class FakeClient:
    def __init__(self, response=None, *, error=None):
        self.response = response
        self.error = error
        self.calls = []

    def _respond(self, method, url, kwargs):
        self.calls.append((method, url, kwargs))
        if self.error is not None:
            raise self.error
        return self.response

    def get(self, url, **kwargs):
        return self._respond('GET', url, kwargs)

    def head(self, url, **kwargs):
        return self._respond('HEAD', url, kwargs)


def _configuration():
    return SimpleNamespace(
        streaming_url=URL('https://plex.example.test'),
        discovery_url=URL('https://plex.example.test'),
        access_token='secret',
    )


CJK_FILENAME = 'attachment; filename="映画.mkv"'


class UnencodableHeaderTests(IsolatedAsyncioTestCase):
    """Plex can send a UTF-8 filename that Starlette cannot emit as latin-1."""

    def _upstream(self):
        return FakeResponse(
            status=206,
            headers={
                'Content-Length': '1000',
                'Content-Range': 'bytes 0-999/1000',
                'Content-Type': 'video/x-matroska',
                'Content-Disposition': CJK_FILENAME,
            },
            chunks=(b'first', b'second'),
        )

    async def test_head_probe_drops_unencodable_upstream_header(self):
        upstream = self._upstream()

        response = await proxy_playback(
            SimpleNamespace(method='HEAD', headers={}),
            client=FakeClient(upstream),
            configuration=_configuration(),
            rating_key='42',
            duration_ms=60_000,
            part_key='/library/parts/1/file.mkv',
            identifier='session-id',
        )

        self.assertEqual(response.status_code, 206)
        self.assertNotIn('content-disposition', response.headers)
        self.assertEqual(response.headers['content-length'], '1000')
        self.assertEqual(response.headers['content-range'], 'bytes 0-999/1000')
        self.assertTrue(upstream.closed)

    async def test_streamed_get_drops_unencodable_upstream_header(self):
        upstream = self._upstream()

        response = await proxy_playback(
            SimpleNamespace(method='GET', headers={}),
            client=FakeClient(upstream),
            configuration=_configuration(),
            rating_key='42',
            duration_ms=60_000,
            part_key='/library/parts/1/file.mkv',
            identifier='session-id',
        )
        body = b''.join([chunk async for chunk in response.body_iterator])

        self.assertEqual(body, b'firstsecond')
        self.assertNotIn('content-disposition', response.headers)
        self.assertEqual(response.headers['content-length'], '1000')
        self.assertTrue(upstream.closed)

    async def test_encodable_header_is_preserved(self):
        upstream = FakeResponse(
            headers={
                'Content-Length': '1000',
                'Content-Type': 'video/x-matroska',
                'Content-Disposition': 'attachment; filename="movie.mkv"',
            }
        )

        response = await proxy_playback(
            SimpleNamespace(method='HEAD', headers={}),
            client=FakeClient(upstream),
            configuration=_configuration(),
            rating_key='42',
            duration_ms=60_000,
            part_key='/library/parts/1/file.mkv',
            identifier='session-id',
        )

        self.assertEqual(
            response.headers['content-disposition'],
            'attachment; filename="movie.mkv"',
        )


class UpstreamConnectionErrorTests(IsolatedAsyncioTestCase):
    """A refused connection must be a gateway error, never an unhandled 500."""

    async def test_unreachable_plex_maps_to_bad_gateway(self):
        for method in ('HEAD', 'GET'):
            with self.subTest(method=method):
                client = FakeClient(error=aiohttp.ClientConnectionError('refused'))

                with self.assertRaises(HTTPException) as raised:
                    await proxy_playback(
                        SimpleNamespace(method=method, headers={}),
                        client=client,
                        configuration=_configuration(),
                        rating_key='42',
                        duration_ms=60_000,
                        part_key='/library/parts/1/file.mkv',
                        identifier='session-id',
                    )

                self.assertEqual(
                    raised.exception.status_code,
                    status.HTTP_502_BAD_GATEWAY,
                )
                self.assertNotIn('secret', raised.exception.detail)


class PathTokenTests(TestCase):
    def test_valid_token_still_decodes(self):
        self.assertEqual(b64decode_path('L2xpYnJhcnk'), '/library')

    def test_invalid_characters_are_rejected(self):
        for token in ('!!!!', 'AAAA!!!!', 'L2xpYnJhcnk=!!', 'L2xp YnJhcnk'):
            with self.subTest(token=token):
                with self.assertRaises(ValueError):
                    b64decode_path(token)
