"""Second deep edge-case pass over plexio.plex.playback.

RED tests pin genuine defects found while hardening the playback reporter:

* A HEAD probe sent to Plex never followed redirects (aiohttp's ``head``
  defaults to ``allow_redirects=False`` while ``get`` defaults to True), so a
  redirecting streaming URL answered the probe with the 302 itself instead of
  the media headers a GET would see.
* The playback heartbeat was started from the first upstream chunk even when
  Plex answered with an error status, so a failed playback reported a fake
  "playing" session and then a "stopped" one.
* ``_keepalive_loop`` sent its final ``stopped`` timeline only on a normal
  exit: cancelling the task (shutdown, reload) left a phantom session marked
  playing on the Plex server.
* ``start_keepalive`` discarded finished tasks without ever reading their
  exception, so a crashed keepalive was silent and leaked the "Task exception
  was never retrieved" traceback.

The remaining tests are characterization guards for the hinted edge cases
that already behaved correctly and must keep doing so.
"""

import asyncio
import json
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import patch

from yarl import URL

from plexio.plex import playback
from plexio.plex.playback import (
    _keepalive_loop,
    _playback_state,
    _position_ms,
    _timeline,
    _total_and_start,
    proxy_playback,
    start_keepalive,
)


class FakeContent:
    def __init__(self, chunks):
        self.chunks = list(chunks)

    async def read(self, _size):
        return self.chunks.pop(0) if self.chunks else b''


class FakeResponse:
    def __init__(self, *, headers=None, status=200, chunks=(), state='progress'):
        self.headers = headers or {}
        self.status = status
        self.content = FakeContent(chunks)
        self.state = state
        self.closed = False
        self.read_called = False

    def __await__(self):
        async def resolve():
            return self

        return resolve().__await__()

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, traceback):
        self.close()
        return False

    async def read(self):
        self.read_called = True
        if self.state is None:
            return b'not json'
        return json.dumps({'MediaContainer': {'playbackState': self.state}}).encode()

    def close(self):
        self.closed = True


class RecordingClient:
    """Streams one response and records every timeline call."""

    def __init__(self, stream_response, *, head_response=None):
        self.stream_response = stream_response
        self.head_response = head_response or stream_response
        self.calls = []
        self.timeline_states = []

    def get(self, url, **kwargs):
        self.calls.append(('GET', url, kwargs))
        if '/:/timeline' in str(url):
            self.timeline_states.append(url.query['state'])
            return FakeResponse()
        return self.stream_response

    def head(self, url, **kwargs):
        self.calls.append(('HEAD', url, kwargs))
        return self.head_response


def _configuration():
    return SimpleNamespace(
        streaming_url=URL('https://plex.example.test'),
        discovery_url=URL('https://plex.example.test'),
        access_token='secret',
    )


class HeadProbeTests(IsolatedAsyncioTestCase):
    async def test_head_probe_follows_redirects_like_get(self):
        """A redirecting part URL must be probed past the redirect.

        aiohttp's ``head`` defaults to ``allow_redirects=False``, so without an
        explicit flag the probe reports the 302 and its empty headers instead
        of the 206 a GET would receive.
        """
        media = FakeResponse(
            status=206,
            headers={
                'Content-Length': '1000',
                'Content-Range': 'bytes 0-999/1000',
                'Content-Type': 'video/x-matroska',
            },
        )
        redirect = FakeResponse(
            status=302, headers={'Location': 'https://plex.example.test/real'}
        )

        class RedirectingClient:
            def head(self, url, **kwargs):
                return media if kwargs.get('allow_redirects') else redirect

            def get(self, url, **kwargs):  # pragma: no cover - not used
                raise AssertionError('unexpected GET')

        response = await proxy_playback(
            SimpleNamespace(method='HEAD', headers={}),
            client=RedirectingClient(),
            configuration=_configuration(),
            rating_key='42',
            duration_ms=60_000,
            part_key='/library/parts/1/file.mkv',
            identifier='session-id',
        )

        self.assertEqual(response.status_code, 206)
        self.assertEqual(response.headers['content-range'], 'bytes 0-999/1000')


class ProxyHeartbeatTests(IsolatedAsyncioTestCase):
    async def test_upstream_error_stream_does_not_report_playback(self):
        """Plex's error page must be forwarded without a fake Plex session."""
        upstream = FakeResponse(
            status=404,
            headers={'Content-Length': '5', 'Content-Type': 'text/plain'},
            chunks=(b'error',),
        )
        client = RecordingClient(upstream)

        response = await proxy_playback(
            SimpleNamespace(method='GET', headers={}),
            client=client,
            configuration=_configuration(),
            rating_key='42',
            duration_ms=60_000,
            part_key='/library/parts/1/file.mkv',
            identifier='session-id',
        )
        body = b''.join([chunk async for chunk in response.body_iterator])

        self.assertEqual(response.status_code, 404)
        self.assertEqual(body, b'error')
        self.assertEqual(client.timeline_states, [])


class KeepaliveClient:
    def __init__(self, playback_states=('progress',)):
        self.script = list(playback_states)
        self.last = self.script[-1]
        self.states = []

    def get(self, url, **kwargs):
        state = self.script.pop(0) if len(self.script) > 1 else self.last
        self.states.append(url.query['state'])
        return FakeResponse(state=state)


class KeepaliveLifecycleTests(IsolatedAsyncioTestCase):
    @patch('plexio.plex.playback.PING_INTERVAL', 30)
    async def test_cancelled_keepalive_reports_stopped(self):
        """Cancellation must not leave the Plex session marked as playing."""
        client = KeepaliveClient()
        task = asyncio.create_task(
            _keepalive_loop(
                client,
                url=URL('https://plex.example.test'),
                token='secret',
                rating_key='42',
                duration_ms=60_000,
                identifier='session-id',
            )
        )
        await asyncio.sleep(0.01)
        task.cancel()

        with self.assertRaises(asyncio.CancelledError):
            await task

        self.assertEqual(client.states[0], 'playing')
        self.assertEqual(client.states[-1], 'stopped')

    async def test_failed_keepalive_task_is_logged_and_released(self):
        """A crashed background keepalive must not fail silently."""

        async def explode(*args, **kwargs):
            raise RuntimeError('keepalive exploded')

        before = set(playback._KEEPALIVE_TASKS)
        with patch('plexio.plex.playback._keepalive_loop', explode):
            with self.assertLogs(
                'plexio.plex.playback', level='ERROR'
            ) as captured:
                start_keepalive(
                    client=object(),
                    configuration=_configuration(),
                    rating_key='42',
                    duration_ms=60_000,
                    part_key='/library/parts/1/file.mkv',
                    identifier='session-id',
                )
                await asyncio.sleep(0.01)

        self.assertTrue(
            any('keepalive' in message.lower() for message in captured.output)
        )
        self.assertEqual(playback._KEEPALIVE_TASKS - before, set())


class PlaybackStateTests(TestCase):
    def test_playback_state_reads_progress(self):
        body = json.dumps({'MediaContainer': {'playbackState': 'ignore'}}).encode()
        self.assertEqual(_playback_state(body), 'ignore')

    def test_playback_state_tolerates_unexpected_shapes(self):
        for body in (
            b'not json',
            b'',
            b'null',
            b'[]',
            b'{}',
            b'{"MediaContainer": null}',
            b'{"MediaContainer": []}',
            b'{"MediaContainer": {"playbackState": null}}',
            b'\xff\xfe\x00',
        ):
            with self.subTest(body=body):
                self.assertIsNone(_playback_state(body))


class TotalAndStartTests(TestCase):
    def _resp(self, **headers):
        return SimpleNamespace(headers=headers)

    def test_content_range_offset_is_parsed(self):
        self.assertEqual(
            _total_and_start(self._resp(**{'Content-Range': 'bytes 500-1499/2000'})),
            (2000, 500),
        )

    def test_malformed_content_range_falls_back_without_raising(self):
        for value in (
            'bytes 100-199/*',
            'bytes */1000',
            'bytes 100-199',
            'bytes 0-99/200, bytes 0-99/200',
            'garbage',
            'bytes',
            'bytes /',
        ):
            with self.subTest(value=value):
                self.assertEqual(
                    _total_and_start(
                        self._resp(**{'Content-Range': value, 'Content-Length': '100'})
                    ),
                    (100, 0),
                )

    def test_non_numeric_content_length_is_unknown(self):
        self.assertEqual(
            _total_and_start(self._resp(**{'Content-Length': 'abc'})), (None, 0)
        )
        self.assertEqual(
            _total_and_start(self._resp(**{'Content-Length': '0'})), (None, 0)
        )
        self.assertEqual(_total_and_start(self._resp()), (None, 0))


class PositionTests(TestCase):
    def test_unknown_or_zero_total_uses_elapsed_time_only(self):
        for total in (None, 0):
            with self.subTest(total=total):
                self.assertEqual(
                    _position_ms(
                        total=total,
                        start=50,
                        duration_ms=1000,
                        started_at=0,
                        now=0.5,
                    ),
                    500,
                )

    def test_zero_duration_reports_zero(self):
        self.assertEqual(
            _position_ms(total=100, start=0, duration_ms=0, started_at=0, now=5),
            0,
        )

    def test_negative_elapsed_time_does_not_move_backwards(self):
        self.assertEqual(
            _position_ms(total=100, start=0, duration_ms=1000, started_at=10, now=5),
            0,
        )


class TimelineTests(IsolatedAsyncioTestCase):
    async def test_http_error_is_unknown_and_releases_the_response(self):
        response = FakeResponse(status=503, state='progress')

        class ErrorClient:
            def get(self, url, **kwargs):
                return response

        state = await _timeline(
            ErrorClient(),
            url=URL('https://plex.example.test'),
            token='secret',
            rating_key='42',
            state='playing',
            time_ms=0,
            duration_ms=60_000,
            identifier='session-id',
        )

        self.assertIsNone(state)
        self.assertTrue(response.read_called)
        self.assertTrue(response.closed)

    async def test_unreadable_body_is_unknown(self):
        response = FakeResponse(state=None)

        class UnreadableClient:
            def get(self, url, **kwargs):
                return response

        state = await _timeline(
            UnreadableClient(),
            url=URL('https://plex.example.test'),
            token='secret',
            rating_key='42',
            state='playing',
            time_ms=0,
            duration_ms=60_000,
            identifier='session-id',
        )

        self.assertIsNone(state)
