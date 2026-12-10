from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase

from fastapi import HTTPException
from yarl import URL

from plexio.plex.playback import proxy_playback


class _Resp:
    def __init__(self, status):
        self.status = status
        self.headers = {'Content-Type': 'text/plain'}
        self.closed = False

    def __await__(self):
        async def resolve():
            return self

        return resolve().__await__()

    def close(self):
        self.closed = True


class _Client:
    def __init__(self, status):
        self.status = status

    def get(self, url, **kwargs):
        return _Resp(self.status)

    def head(self, url, **kwargs):
        return _Resp(self.status)


def _run(client, method='GET'):
    return proxy_playback(
        SimpleNamespace(method=method, headers={}),
        client=client,
        configuration=SimpleNamespace(
            streaming_url=URL('https://plex.example.test:32400'),
            discovery_url=URL('https://plex.example.test:32400'),
            access_token='secret',
        ),
        rating_key='1',
        duration_ms=1000,
        part_key='/library/parts/1/file.mkv',
        identifier='sess',
    )


class RemotePlay403Tests(IsolatedAsyncioTestCase):
    async def test_403_maps_to_actionable_remote_play_error(self):
        with self.assertRaises(HTTPException) as raised:
            await _run(_Client(403))
        self.assertEqual(raised.exception.status_code, 403)
        self.assertIn('remote playback', raised.exception.detail.lower())

    async def test_401_maps_to_credentials_error(self):
        with self.assertRaises(HTTPException) as raised:
            await _run(_Client(401))
        self.assertEqual(raised.exception.status_code, 502)
        self.assertIn('credentials', raised.exception.detail.lower())
