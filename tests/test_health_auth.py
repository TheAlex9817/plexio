from unittest import IsolatedAsyncioTestCase

import aiohttp
from yarl import URL

from plexio.plex.media_server_api import server_status

URL_ = URL('https://plex.example.test:32400')


class _Response:
    def __init__(self, status):
        self.status = status

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def read(self):
        return b''


class _Client:
    def __init__(self, *, status=None, error=None):
        self.status = status
        self.error = error

    def request(self, _method, _url, **_kwargs):
        if self.error is not None:
            raise self.error
        return _Response(self.status)


class ServerStatusTests(IsolatedAsyncioTestCase):
    async def test_ok_is_reachable_and_authorized(self):
        self.assertEqual(
            await server_status(client=_Client(status=200), url=URL_, token='t'),
            (True, True),
        )

    async def test_unauthorized_is_reachable_but_not_authorized(self):
        for code in (401, 403):
            with self.subTest(code=code):
                self.assertEqual(
                    await server_status(
                        client=_Client(status=code), url=URL_, token='t'
                    ),
                    (True, False),
                )

    async def test_other_error_status_is_reachable_but_not_authorized(self):
        self.assertEqual(
            await server_status(client=_Client(status=500), url=URL_, token='t'),
            (True, False),
        )

    async def test_connection_error_is_unreachable(self):
        self.assertEqual(
            await server_status(
                client=_Client(error=aiohttp.ClientConnectionError()),
                url=URL_,
                token='t',
            ),
            (False, False),
        )
