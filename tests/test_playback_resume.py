import asyncio
import json
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase

import aiohttp
from yarl import URL

from plexio.plex.playback import proxy_playback


class _Content:
    def __init__(self, plan):
        # plan: list of bytes chunks; a marker 'DROP' raises a ClientError.
        self.plan = list(plan)

    async def read(self, _size):
        if not self.plan:
            return b''
        nxt = self.plan.pop(0)
        if nxt == 'DROP':
            raise aiohttp.ClientConnectionError('dropped')
        return nxt


class _Resp:
    def __init__(self, *, headers, plan, status=206):
        self.headers = headers
        self.status = status
        self.content = _Content(plan)
        self.closed = False

    def __await__(self):
        async def resolve():
            return self

        return resolve().__await__()

    async def read(self):
        return b'{"MediaContainer": {"playbackState": "progress"}}'

    def close(self):
        self.closed = True


class _Client:
    def __init__(self, stream_scripts):
        self.stream_scripts = list(stream_scripts)
        self.media_calls = []
        self.timeline_states = []

    def get(self, url, **kwargs):
        if ':/timeline' in str(url):
            state = kwargs.get('params', {}).get('state') if 'params' in kwargs else None
            return _Resp(
                headers={},
                plan=[b'ok'],
                status=200,
            )
        self.media_calls.append(kwargs.get('headers', {}))
        return self.stream_scripts.pop(0)

    def head(self, url, **kwargs):  # pragma: no cover - unused here
        return self.stream_scripts.pop(0)


def _setup():
    headers = {'Content-Range': 'bytes 0-9/10', 'Content-Length': '10'}
    first = _Resp(headers=headers, plan=[b'aaaa', 'DROP'])
    second = _Resp(headers=headers, plan=[b'bbbb', b'cc'])
    client = _Client([first, second])
    configuration = SimpleNamespace(
        streaming_url=URL('https://plex.example.test:32400'),
        discovery_url=URL('https://plex.example.test:32400'),
        access_token='secret',
    )
    request = SimpleNamespace(
        headers={'range': 'bytes=0-'},
        method='GET',
    )
    return client, configuration, request


class ResumeTests(IsolatedAsyncioTestCase):
    async def test_resumes_from_pending_byte_after_drop(self):
        client, configuration, request = _setup()

        response = await proxy_playback(
            request,
            client=client,
            configuration=configuration,
            rating_key='1',
            duration_ms=1000,
            part_key='/library/parts/1/file.mkv',
            identifier='sess',
        )
        body = b''.join([chunk async for chunk in response.body_iterator])

        # All 10 bytes delivered across the drop, no duplication.
        self.assertEqual(body, b'aaaabbbbcc')
        # Two media requests: initial + one resume, the resume at byte 4.
        self.assertEqual(len(client.media_calls), 2)
        self.assertEqual(client.media_calls[1]['Range'], 'bytes=4-')

    async def test_streaming_response_disables_proxy_buffering(self):
        client, configuration, request = _setup()
        response = await proxy_playback(
            request,
            client=client,
            configuration=configuration,
            rating_key='1',
            duration_ms=1000,
            part_key='/library/parts/1/file.mkv',
            identifier='sess',
        )
        self.assertEqual(response.headers['x-accel-buffering'], 'no')
