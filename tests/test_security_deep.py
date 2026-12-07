import asyncio
import time
from unittest import IsolatedAsyncioTestCase

from plexio.security import (
    SECURITY_HEADERS,
    RequestBodyLimitMiddleware,
    SecurityHeadersMiddleware,
)


async def _run(app, scope, incoming):
    """Drive an ASGI app, feeding ``incoming`` and recording what it sends."""
    sent = []
    pending = list(incoming)

    async def receive():
        if pending:
            return pending.pop(0)
        await asyncio.sleep(0)
        return {'type': 'http.disconnect'}

    async def send(message):
        sent.append(message)

    await app(scope, receive, send)
    return sent


def _http_scope(method='POST'):
    return {'type': 'http', 'method': method, 'headers': []}


class SecurityHeadersDeepTests(IsolatedAsyncioTestCase):
    async def test_non_http_scopes_are_not_wrapped(self):
        sent = []

        async def inner(_scope, _receive, send):
            await send({'type': 'websocket.accept', 'headers': []})

        async def send(message):
            sent.append(message)

        async def receive():
            return {'type': 'websocket.disconnect', 'code': 1000}

        await SecurityHeadersMiddleware(inner)(
            {'type': 'websocket'}, receive, send
        )

        self.assertEqual(sent, [{'type': 'websocket.accept', 'headers': []}])

    async def test_existing_headers_are_never_duplicated(self):
        async def inner(_scope, _receive, send):
            await send(
                {
                    'type': 'http.response.start',
                    'status': 200,
                    'headers': [
                        (b'X-Frame-Options', b'SAMEORIGIN'),
                        (b'x-frame-options', b'DENY'),
                    ],
                }
            )
            await send({'type': 'http.response.body', 'body': b''})

        sent = await _run(SecurityHeadersMiddleware(inner), _http_scope(), [])

        names = [name.lower() for name, _ in sent[0]['headers']]
        # The two application-provided duplicates are left untouched...
        self.assertEqual(names.count(b'x-frame-options'), 2)
        # ...and every other security header is still added exactly once.
        for header in SECURITY_HEADERS:
            encoded = header.lower().encode('latin-1')
            if encoded == b'x-frame-options':
                continue
            self.assertEqual(names.count(encoded), 1, header)

    async def test_response_body_message_is_forwarded_untouched(self):
        body = {'type': 'http.response.body', 'body': b'payload', 'more_body': True}

        async def inner(_scope, _receive, send):
            await send({'type': 'http.response.start', 'status': 200, 'headers': []})
            await send(body)

        sent = await _run(SecurityHeadersMiddleware(inner), _http_scope(), [])

        self.assertIs(sent[1], body)


class RequestBodyLimitDeepTests(IsolatedAsyncioTestCase):
    async def test_replay_forwards_disconnect_after_buffered_body(self):
        received = []

        async def inner(_scope, receive, _send):
            received.append(await receive())
            received.append(await receive())

        await _run(
            RequestBodyLimitMiddleware(inner, max_body_size=4),
            _http_scope(),
            [{'type': 'http.request', 'body': b'abc', 'more_body': False}],
        )

        self.assertEqual(received[0]['body'], b'abc')
        self.assertEqual(received[1]['type'], 'http.disconnect')

    async def test_replay_preserves_message_order_and_content(self):
        incoming = [
            {'type': 'http.request', 'body': b'a', 'more_body': True},
            {'type': 'http.request', 'body': b'bc', 'more_body': True},
            {'type': 'http.request', 'body': b'', 'more_body': False},
        ]
        received = []

        async def inner(_scope, receive, _send):
            while True:
                message = await receive()
                received.append(message)
                if not message.get('more_body', False):
                    break

        await _run(
            RequestBodyLimitMiddleware(inner, max_body_size=4),
            _http_scope(),
            incoming,
        )

        self.assertEqual(
            [(m['body'], m['more_body']) for m in received],
            [(b'a', True), (b'bc', True), (b'', False)],
        )

    async def test_disconnect_while_buffering_does_not_call_app(self):
        called = False

        async def inner(_scope, _receive, _send):
            nonlocal called
            called = True

        sent = await _run(
            RequestBodyLimitMiddleware(inner, max_body_size=4),
            _http_scope(),
            [
                {'type': 'http.request', 'body': b'ab', 'more_body': True},
                {'type': 'http.disconnect'},
            ],
        )

        self.assertFalse(called)
        self.assertEqual(sent, [])

    async def test_replay_of_many_small_chunks_stays_linear(self):
        # 200k one-byte chunks used to cost O(n^2) via list.pop(0): ~2.8s here,
        # versus ~0.08s with an O(1) front pop. The budget is far from both.
        asyncio.get_running_loop().set_debug(False)
        await asyncio.sleep(0)
        chunks = 200_000
        payload = [
            {'type': 'http.request', 'body': b'x', 'more_body': True}
            for _ in range(chunks)
        ]
        payload.append(
            {'type': 'http.request', 'body': b'', 'more_body': False}
        )
        stream = iter(payload)

        async def receive():
            try:
                return next(stream)
            except StopIteration:
                return {'type': 'http.disconnect'}

        async def inner(_scope, receive, _send):
            while True:
                message = await receive()
                if not message.get('more_body', False):
                    break

        async def send(_message):
            pass

        middleware = RequestBodyLimitMiddleware(inner, max_body_size=chunks)
        started = time.perf_counter()
        await middleware(_http_scope(), receive, send)
        elapsed = time.perf_counter() - started

        self.assertLess(elapsed, 1.0, f'replay took {elapsed:.2f}s')
