"""Deep edge-case coverage for plexio.routers.plex_proxy.

RED tests pin genuine origin-resolution bugs found while hardening the Plex
PIN proxy:

* A forwarded header whose first comma-separated element is empty (for
  example ``X-Forwarded-Host: ', public.example'``) was discarded entirely,
  so the internal request URL was sent to Plex as the PIN origin.
* When only one of X-Forwarded-Proto / X-Forwarded-Host was present, both
  were ignored, with the same internal-origin result.
* A malformed Origin/Referer whose host contains characters that are illegal
  in a hostname (whitespace, control characters, ...) was accepted verbatim
  and forwarded to Plex as an invalid ``Origin`` header instead of falling
  back to the next candidate.

The remaining tests are characterization guards for behavior that already
worked and must keep working after the origin helpers are introduced.
"""

from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import AsyncMock, patch, sentinel

from fastapi import HTTPException
from yarl import URL

from plexio.routers.plex_proxy import (
    _request_origin,
    create_plex_pin,
    get_plex_resources,
    get_plex_token,
)
from plexio.settings import settings

INTERNAL_URL = 'http://internal.test/api/v1/plex-pin'


def _request(headers=None, url=INTERNAL_URL):
    return SimpleNamespace(headers=headers or {}, url=URL(url))


class RequestOriginDeepTests(TestCase):
    # --- RED: forwarded headers with empty / partial values ----------------

    def test_forwarded_host_skips_empty_first_element(self):
        request = _request(
            {
                'x-forwarded-proto': 'https',
                'x-forwarded-host': ', public.example',
            }
        )

        with (
            patch.object(settings, 'trust_proxy_headers', True),
            patch.object(settings, 'base_url', None),
        ):
            self.assertEqual(_request_origin(request), 'https://public.example')

    def test_forwarded_headers_are_used_individually(self):
        cases = (
            ({'x-forwarded-host': 'public.example'}, 'http://public.example'),
            ({'x-forwarded-proto': 'https'}, 'https://internal.test'),
        )
        for headers, expected in cases:
            with self.subTest(headers=headers):
                with (
                    patch.object(settings, 'trust_proxy_headers', True),
                    patch.object(settings, 'base_url', None),
                ):
                    self.assertEqual(_request_origin(_request(headers)), expected)

    # --- RED: malformed origin host is forwarded verbatim ------------------

    def test_malformed_origin_host_falls_back_to_referer(self):
        request = _request(
            {
                'origin': 'https://exa mple.com',
                'referer': 'https://good.example/login',
            }
        )

        self.assertEqual(_request_origin(request), 'https://good.example')

    # --- PRESERVE: candidate precedence and fallbacks ----------------------

    def test_origin_takes_precedence_over_referer_and_base_url(self):
        request = _request(
            {
                'origin': 'https://browser.example',
                'referer': 'https://referer.example/page',
            }
        )

        with patch.object(settings, 'base_url', 'https://base.example'):
            self.assertEqual(_request_origin(request), 'https://browser.example')

    def test_null_origin_falls_back_to_referer(self):
        request = _request(
            {
                'origin': 'null',
                'referer': 'https://referer.example/page',
            }
        )

        self.assertEqual(_request_origin(request), 'https://referer.example')

    def test_base_url_is_used_when_headers_are_missing(self):
        with patch.object(settings, 'base_url', 'https://base.example/plexio'):
            self.assertEqual(_request_origin(_request()), 'https://base.example')

    def test_forwarded_headers_are_ignored_without_trust(self):
        request = _request(
            {
                'x-forwarded-proto': 'https',
                'x-forwarded-host': 'public.example',
            }
        )

        with (
            patch.object(settings, 'trust_proxy_headers', False),
            patch.object(settings, 'base_url', None),
        ):
            self.assertEqual(_request_origin(request), 'http://internal.test')

    def test_unusable_request_url_raises_bad_request(self):
        with patch.object(settings, 'base_url', None):
            with self.assertRaises(HTTPException) as raised:
                _request_origin(_request(url='http:///path'))

        self.assertEqual(raised.exception.status_code, 400)
        self.assertEqual(
            raised.exception.detail,
            'Unable to determine a valid public origin',
        )


class PlexProxyEndpointDeepTests(IsolatedAsyncioTestCase):
    async def test_pin_endpoint_forwards_origin_and_identifier(self):
        with patch(
            'plexio.routers.plex_proxy._plex_request',
            new_callable=AsyncMock,
            return_value={'id': 1},
        ) as plex_request:
            result = await create_plex_pin(
                request=_request({'origin': 'https://app.example'}),
                http=sentinel.client,
                client_identifier='client-id',
            )

        self.assertEqual(result, {'id': 1})
        plex_request.assert_awaited_once_with(
            sentinel.client,
            'POST',
            '/pins',
            headers={
                'X-Plex-Client-Identifier': 'client-id',
                'Origin': 'https://app.example',
            },
            params={'strong': 'true'},
        )

    async def test_pin_endpoint_rejects_unresolvable_origin_before_plex(self):
        with (
            patch.object(settings, 'base_url', None),
            patch(
                'plexio.routers.plex_proxy._plex_request',
                new_callable=AsyncMock,
            ) as plex_request,
        ):
            with self.assertRaises(HTTPException) as raised:
                await create_plex_pin(
                    request=_request(url='http:///path'),
                    http=sentinel.client,
                    client_identifier='client-id',
                )

        self.assertEqual(raised.exception.status_code, 400)
        plex_request.assert_not_awaited()

    async def test_token_endpoint_builds_pin_path_and_code(self):
        with patch(
            'plexio.routers.plex_proxy._plex_request',
            new_callable=AsyncMock,
            return_value={'authToken': 'token'},
        ) as plex_request:
            result = await get_plex_token(
                http=sentinel.client,
                pin_id=42,
                client_identifier='client-id',
                code='abcd',
            )

        self.assertEqual(result, {'authToken': 'token'})
        plex_request.assert_awaited_once_with(
            sentinel.client,
            'GET',
            '/pins/42',
            headers={'X-Plex-Client-Identifier': 'client-id'},
            params={'code': 'abcd'},
        )

    async def test_resources_with_both_flags_uses_list_normalizing_fetch(self):
        with (
            patch(
                'plexio.routers.plex_proxy.fetch_plex_resources',
                new_callable=AsyncMock,
                return_value=[{'name': 'server'}],
            ) as fetch,
            patch(
                'plexio.routers.plex_proxy._plex_request',
                new_callable=AsyncMock,
            ) as plex_request,
        ):
            result = await get_plex_resources(
                http=sentinel.client,
                client_identifier='client-id',
                token='secret',
                include_https=1,
                include_relay=1,
            )

        self.assertEqual(result, [{'name': 'server'}])
        fetch.assert_awaited_once_with(sentinel.client, 'secret', 'client-id')
        plex_request.assert_not_awaited()

    async def test_resources_with_filtered_flags_forwards_them(self):
        for include_https, include_relay in ((1, 0), (0, 1), (0, 0)):
            with self.subTest(
                include_https=include_https,
                include_relay=include_relay,
            ):
                with patch(
                    'plexio.routers.plex_proxy._plex_request',
                    new_callable=AsyncMock,
                    return_value=[],
                ) as plex_request:
                    await get_plex_resources(
                        http=sentinel.client,
                        client_identifier='client-id',
                        token='secret',
                        include_https=include_https,
                        include_relay=include_relay,
                    )

                plex_request.assert_awaited_once_with(
                    sentinel.client,
                    'GET',
                    '/resources',
                    headers={
                        'X-Plex-Client-Identifier': 'client-id',
                        'X-Plex-Token': 'secret',
                    },
                    params={
                        'includeHttps': include_https,
                        'includeRelay': include_relay,
                    },
                )

    async def test_upstream_http_exception_propagates(self):
        error = HTTPException(
            status_code=502,
            detail='Plex API returned HTTP 401',
        )
        with patch(
            'plexio.routers.plex_proxy._plex_request',
            new_callable=AsyncMock,
            side_effect=error,
        ):
            with self.assertRaises(HTTPException) as raised:
                await get_plex_token(
                    http=sentinel.client,
                    pin_id=1,
                    client_identifier='client-id',
                    code='abcd',
                )

        self.assertIs(raised.exception, error)
