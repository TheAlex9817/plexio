"""Deep edge-case coverage for plexio.dependencies and plexio.rate_limit.

RED tests pin genuine bugs found while hardening these two modules:

* Legacy base64 install URLs decode to valid JSON that is not a mapping
  (e.g. ``[1]``, ``"x"``, ``123``). ``AddonConfiguration(**value)`` then raises
  ``TypeError``, which the legacy path did not catch, so a malformed URL
  produced a 500 instead of the documented 400.
* Rate-limit eviction at ``max_clients`` fell back to dropping the
  *first-inserted* client, even when it was the most recently active one. A
  busy client could therefore have its window reset by unrelated churn.
* ``limit_public_api`` read the *leftmost* ``X-Forwarded-For`` entry, which is
  the client-supplied (spoofable) one when a trusted proxy appends the real
  peer address on the right. Rotating the spoofed prefix bypassed the limit.

The rest are characterization guards for behavior that already worked.
"""

import asyncio
import base64
import json
import secrets
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import patch

from fastapi import HTTPException

from plexio.dependencies import (
    get_addon_configuration,
    set_sentry_user,
    verify_admin_key,
)
from plexio.models.addon import AddonConfiguration
from plexio.rate_limit import InMemoryRateLimiter, limit_public_api
from plexio.settings import settings


def configuration_dict(**overrides):
    config = {
        'accessToken': 'secret',
        'discoveryUrl': 'https://example.plex.direct:32400',
        'streamingUrl': 'http://192.168.1.2:32400',
        'serverName': 'Home',
    }
    config.update(overrides)
    return config


def encode(payload: bytes) -> str:
    return base64.urlsafe_b64encode(payload).decode().rstrip('=')


def request_with(*, host='10.0.0.1', forwarded=None):
    headers = {} if forwarded is None else {'x-forwarded-for': forwarded}
    return SimpleNamespace(
        client=SimpleNamespace(host=host),
        headers=headers,
    )


class LegacyConfigurationDeepTests(IsolatedAsyncioTestCase):
    async def _decode(self, payload: bytes):
        with patch.object(settings, 'enable_legacy_urls', True):
            return await get_addon_configuration(
                SimpleNamespace(), base64_cfg=encode(payload)
            )

    async def test_non_mapping_json_is_a_bad_request(self):
        # RED: `AddonConfiguration(**value)` raises TypeError for these.
        for payload in (b'[1]', b'"x"', b'123', b'true'):
            with self.subTest(payload=payload):
                with self.assertRaises(HTTPException) as raised:
                    await self._decode(payload)
                self.assertEqual(raised.exception.status_code, 400)
                self.assertEqual(
                    raised.exception.detail,
                    'Invalid legacy configuration URL',
                )

    async def test_invalid_field_values_are_a_bad_request(self):
        # PRESERVE: pydantic ValidationError is a ValueError and was caught.
        with self.assertRaises(HTTPException) as raised:
            await self._decode(json.dumps(configuration_dict(accessToken='')).encode())
        self.assertEqual(raised.exception.status_code, 400)
        self.assertEqual(
            raised.exception.detail, 'Invalid legacy configuration URL'
        )

    async def test_undecodable_payload_is_a_bad_request(self):
        # PRESERVE: invalid base64/utf-8/json all map to the same 400.
        for payload in (b'\xff\xfe', b'not json'):
            with self.subTest(payload=payload):
                with self.assertRaises(HTTPException) as raised:
                    await self._decode(payload)
                self.assertEqual(raised.exception.status_code, 400)

    async def test_valid_legacy_configuration_round_trips(self):
        # PRESERVE
        model = await self._decode(json.dumps(configuration_dict()).encode())
        self.assertEqual(model.server_name, 'Home')
        self.assertEqual(model.access_token, 'secret')


class SessionConfigurationDeepTests(IsolatedAsyncioTestCase):
    async def test_missing_session_store_is_not_found(self):
        # PRESERVE: attribute absent and explicitly None both mean disabled.
        for state in (SimpleNamespace(), SimpleNamespace(sessions=None)):
            with self.subTest(state=state):
                with self.assertRaises(HTTPException) as raised:
                    await get_addon_configuration(
                        SimpleNamespace(state=state), session_id='abc'
                    )
                self.assertEqual(raised.exception.status_code, 404)
                self.assertEqual(raised.exception.detail, 'Sessions are not enabled')

    async def test_unknown_session_is_not_found(self):
        # PRESERVE
        model = AddonConfiguration(**configuration_dict())

        class Store:
            async def get_config(self, session_id):
                return model if session_id == 'known' else None

        request = SimpleNamespace(state=SimpleNamespace(sessions=Store()))
        self.assertIs(
            await get_addon_configuration(request, session_id='known'), model
        )
        with self.assertRaises(HTTPException) as raised:
            await get_addon_configuration(request, session_id='missing')
        self.assertEqual(raised.exception.status_code, 404)
        self.assertEqual(raised.exception.detail, 'Session not found')


class AdminKeyDeepTests(TestCase):
    def test_unset_admin_key_disables_endpoint(self):
        # PRESERVE
        with patch.object(settings, 'admin_key', None):
            with self.assertRaises(HTTPException) as raised:
                verify_admin_key('anything')
        self.assertEqual(raised.exception.status_code, 403)
        self.assertEqual(
            raised.exception.detail,
            'Session administration is disabled (ADMIN_KEY unset)',
        )

    def test_wrong_or_missing_key_is_unauthorized(self):
        # PRESERVE
        with patch.object(settings, 'admin_key', 'secret'):
            for supplied in ('wrong', None, 'secre', 'secret '):
                with self.subTest(supplied=supplied):
                    with self.assertRaises(HTTPException) as raised:
                        verify_admin_key(supplied)
                    self.assertEqual(raised.exception.status_code, 401)
                    self.assertEqual(
                        raised.exception.detail, 'Invalid or missing admin key'
                    )

    def test_matching_key_passes(self):
        # PRESERVE
        with patch.object(settings, 'admin_key', 'secret'):
            verify_admin_key('secret')

    def test_non_ascii_key_is_compared(self):
        # PRESERVE: comparison must not choke on non-ASCII secrets.
        with patch.object(settings, 'admin_key', 'clé-secrète'):
            verify_admin_key('clé-secrète')
            with self.assertRaises(HTTPException):
                verify_admin_key('clé-secrete')

    def test_comparison_uses_constant_time_primitive(self):
        # RED: the plain `!=` path never calls compare_digest.
        calls = []
        real = secrets.compare_digest

        def spy(left, right):
            calls.append((left, right))
            return real(left, right)

        with patch.object(settings, 'admin_key', 'secret'), patch(
            'plexio.dependencies.compare_digest', spy
        ):
            verify_admin_key('secret')

        self.assertEqual(len(calls), 1)


class SentryUserDeepTests(TestCase):
    def test_identifier_selection(self):
        # PRESERVE
        with patch('plexio.dependencies.set_user') as set_user:
            set_sentry_user(installation_id='install', session_id='session')
            set_user.assert_called_once_with({'id': 'install'})

        with patch('plexio.dependencies.set_user') as set_user:
            set_sentry_user(session_id='session')
            set_user.assert_called_once_with({'id': 'session'})

        with patch('plexio.dependencies.set_user') as set_user:
            set_sentry_user(installation_id='', session_id='session')
            set_user.assert_called_once_with({'id': 'session'})

    def test_no_identifier_leaves_sentry_untouched(self):
        # PRESERVE
        with patch('plexio.dependencies.set_user') as set_user:
            set_sentry_user()
            set_user.assert_not_called()


class RateLimiterDeepTests(IsolatedAsyncioTestCase):
    async def test_window_boundary_expires_exactly_after_window(self):
        # PRESERVE: an event exactly `window_seconds` old no longer counts.
        limiter = InMemoryRateLimiter(requests=1, window_seconds=60)
        self.assertTrue(await limiter.allow('client', now=0))
        self.assertFalse(await limiter.allow('client', now=59))
        self.assertTrue(await limiter.allow('client', now=60))

    async def test_expired_clients_are_evicted_before_active_ones(self):
        # PRESERVE: at capacity, an active client keeps its window.
        limiter = InMemoryRateLimiter(
            requests=1, window_seconds=60, max_clients=2
        )
        self.assertTrue(await limiter.allow('expired', now=0))
        self.assertTrue(await limiter.allow('active', now=100))
        self.assertTrue(await limiter.allow('new', now=101))
        self.assertFalse(await limiter.allow('active', now=102))
        self.assertTrue(await limiter.allow('expired', now=102))

    async def test_eviction_keeps_the_most_recently_active_client(self):
        # RED: insertion-order fallback evicts 'A' even though 'B' is older,
        # resetting the busiest client's window.
        limiter = InMemoryRateLimiter(
            requests=1, window_seconds=60, max_clients=2
        )
        self.assertTrue(await limiter.allow('A', now=100))
        self.assertTrue(await limiter.allow('B', now=99))
        self.assertTrue(await limiter.allow('C', now=100))
        self.assertFalse(await limiter.allow('A', now=101))

    async def test_concurrent_calls_never_exceed_the_limit(self):
        # PRESERVE: async safety under interleaving.
        limiter = InMemoryRateLimiter(requests=3, window_seconds=60)
        results = await asyncio.gather(
            *(limiter.allow('client') for _ in range(20))
        )
        self.assertEqual(sum(results), 3)


class PublicApiLimitDeepTests(IsolatedAsyncioTestCase):
    async def test_uses_rightmost_forwarded_entry_from_trusted_proxy(self):
        # RED: leftmost entries are client-supplied and rotate per request.
        limiter = InMemoryRateLimiter(requests=1)
        with patch.object(settings, 'trust_proxy_headers', True), patch(
            'plexio.rate_limit.public_api_limiter', limiter
        ):
            await limit_public_api(
                request_with(forwarded='6.6.6.6, 203.0.113.9')
            )
            with self.assertRaises(HTTPException) as raised:
                await limit_public_api(
                    request_with(forwarded='7.7.7.7, 203.0.113.9')
                )
        self.assertEqual(raised.exception.status_code, 429)

    async def test_ignores_forwarded_header_when_untrusted(self):
        # PRESERVE: without trust, the socket peer is the key.
        limiter = InMemoryRateLimiter(requests=1)
        with patch.object(settings, 'trust_proxy_headers', False), patch(
            'plexio.rate_limit.public_api_limiter', limiter
        ):
            await limit_public_api(
                request_with(host='198.51.100.4', forwarded='1.1.1.1')
            )
            with self.assertRaises(HTTPException):
                await limit_public_api(
                    request_with(host='198.51.100.4', forwarded='2.2.2.2')
                )

    async def test_429_carries_retry_after_and_message(self):
        # PRESERVE: status, detail and header are part of the contract.
        limiter = InMemoryRateLimiter(requests=1)
        with patch.object(settings, 'trust_proxy_headers', False), patch(
            'plexio.rate_limit.public_api_limiter', limiter
        ):
            await limit_public_api(request_with())
            with self.assertRaises(HTTPException) as raised:
                await limit_public_api(request_with())
        self.assertEqual(raised.exception.status_code, 429)
        self.assertEqual(
            raised.exception.detail, 'Too many requests; retry in one minute'
        )
        self.assertEqual(raised.exception.headers, {'Retry-After': '60'})

    async def test_missing_client_falls_back_to_unknown(self):
        # PRESERVE
        limiter = InMemoryRateLimiter(requests=1)
        request = SimpleNamespace(client=None, headers={})
        with patch.object(settings, 'trust_proxy_headers', False), patch(
            'plexio.rate_limit.public_api_limiter', limiter
        ):
            await limit_public_api(request)
            with self.assertRaises(HTTPException):
                await limit_public_api(request)
