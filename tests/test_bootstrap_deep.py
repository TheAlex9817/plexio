"""Edge-case tests for the application bootstrap: lifespan, middleware order,
frontend mounting, SPA static fallback, and settings parsing/validation."""

import os
import re
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException as FastAPIHTTPException
from pydantic import ValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException

from plexio.main import app, before_send, lifespan
from plexio.settings import Settings, settings
from plexio.static import SPAStaticFiles


def _http_scope(*, method='GET', path='/', accept='text/html', headers=()):
    return {
        'type': 'http',
        'asgi': {'version': '3.0'},
        'http_version': '1.1',
        'method': method,
        'scheme': 'http',
        'path': path,
        'raw_path': path.encode(),
        'query_string': b'',
        'root_path': '',
        'headers': [(b'accept', accept.encode()), *headers],
        'client': ('127.0.0.1', 1234),
        'server': ('testserver', 80),
    }


async def _run(asgi_app, scope, incoming=()):
    sent = []
    pending = list(incoming)

    async def receive():
        if pending:
            return pending.pop(0)
        return {'type': 'http.disconnect'}

    async def send(message):
        sent.append(message)

    await asgi_app(scope, receive, send)
    return sent


class MiddlewareOrderingTests(IsolatedAsyncioTestCase):
    async def test_cors_headers_survive_body_limit_rejection(self):
        stack = app.build_middleware_stack()

        sent = await _run(
            stack,
            _http_scope(
                method='POST',
                path='/api/v1/sessions',
                headers=[
                    (b'host', b'testserver'),
                    (b'origin', b'http://localhost:3000'),
                    (b'content-length', b'999999'),
                ],
            ),
        )

        self.assertEqual(sent[0]['status'], 413)
        headers = dict(sent[0]['headers'])
        # The browser can only read the rejection if CORS wraps the limiter.
        self.assertEqual(
            headers[b'access-control-allow-origin'], b'http://localhost:3000'
        )
        self.assertEqual(headers[b'x-content-type-options'], b'nosniff')


class BeforeSendTests(TestCase):
    @staticmethod
    def _hint(exception):
        return {'exc_info': (type(exception), exception, None)}

    def test_drops_bad_gateway_and_timeout_http_exceptions(self):
        for exception in (
            FastAPIHTTPException(status_code=502),
            StarletteHTTPException(status_code=504),
        ):
            with self.subTest(exception=type(exception).__name__):
                self.assertIsNone(before_send({}, self._hint(exception)))

    def test_keeps_everything_else(self):
        self.assertEqual(before_send({'event': 1}, {}), {'event': 1})
        # A hint without exception info must not crash the reporter.
        self.assertEqual(before_send({'event': 2}, {'exc_info': None}), {'event': 2})
        self.assertEqual(
            before_send({}, self._hint(StarletteHTTPException(status_code=500))), {}
        )
        self.assertEqual(before_send({}, self._hint(ValueError('boom'))), {})


class LifespanCleanupTests(IsolatedAsyncioTestCase):
    async def test_resources_are_closed_when_initialization_fails(self):
        client = SimpleNamespace(close=AsyncMock())
        cache = SimpleNamespace(close=AsyncMock())

        with (
            patch('plexio.main.aiohttp.ClientSession', return_value=client),
            patch('plexio.main.init_cache', return_value=cache),
            patch(
                'plexio.main.init_sessions',
                AsyncMock(side_effect=RuntimeError('session init failed')),
            ),
        ):
            with self.assertRaises(RuntimeError):
                async with lifespan(None):
                    pass

        client.close.assert_awaited_once()
        cache.close.assert_awaited_once()

    async def test_resources_are_closed_when_the_application_raises(self):
        client = SimpleNamespace(close=AsyncMock())
        cache = SimpleNamespace(close=AsyncMock())
        sessions = SimpleNamespace(close=AsyncMock())

        with (
            patch('plexio.main.aiohttp.ClientSession', return_value=client),
            patch('plexio.main.init_cache', return_value=cache),
            patch('plexio.main.init_sessions', AsyncMock(return_value=sessions)),
        ):
            with self.assertRaises(RuntimeError):
                async with lifespan(None):
                    raise RuntimeError('request handling failed')

        client.close.assert_awaited_once()
        cache.close.assert_awaited_once()
        sessions.close.assert_awaited_once()

    async def test_resources_are_closed_on_normal_shutdown(self):
        client = SimpleNamespace(close=AsyncMock())
        cache = SimpleNamespace(close=AsyncMock())
        sessions = SimpleNamespace(close=AsyncMock())

        with (
            patch('plexio.main.aiohttp.ClientSession', return_value=client),
            patch('plexio.main.init_cache', return_value=cache),
            patch('plexio.main.init_sessions', AsyncMock(return_value=sessions)),
        ):
            async with lifespan(None) as state:
                self.assertIs(state['plex_client'], client)

        client.close.assert_awaited_once()
        cache.close.assert_awaited_once()
        sessions.close.assert_awaited_once()


class FrontendDirectoryTests(TestCase):
    def test_empty_configured_directory_does_not_mount_the_working_directory(self):
        from plexio.main import _frontend_directory

        with patch.dict(os.environ, {'PLEXIO_FRONTEND_DIR': ''}):
            self.assertEqual(_frontend_directory(), Path('frontend/dist'))

    def test_configured_directory_is_used(self):
        from plexio.main import _frontend_directory

        with patch.dict(os.environ, {'PLEXIO_FRONTEND_DIR': '/srv/frontend'}):
            self.assertEqual(_frontend_directory(), Path('/srv/frontend'))


class SPAStaticFilesTests(IsolatedAsyncioTestCase):
    def setUp(self):
        self._tmp = TemporaryDirectory()
        base = Path(self._tmp.name)
        self.root = base / 'public'
        self.root.mkdir()
        (self.root / 'index.html').write_text('<html>spa</html>')
        (self.root / 'assets').mkdir()
        (self.root / 'assets' / 'app.js').write_text('console.log(1)')
        (base / 'secret.txt').write_text('secret')
        self.files = SPAStaticFiles(directory=self.root, html=True)

    def tearDown(self):
        self._tmp.cleanup()

    async def _get(self, path, *, accept='text/html', method='GET'):
        scope = _http_scope(method=method, path='/' + path, accept=accept)
        return await self.files.get_response(path, scope)

    def _assert_index(self, response):
        self.assertEqual(response.status_code, 200)
        self.assertEqual(Path(response.path).name, 'index.html')

    async def test_existing_asset_is_served(self):
        response = await self._get('assets/app.js', accept='*/*')

        self.assertEqual(Path(response.path).name, 'app.js')

    async def test_extensionless_route_falls_back_to_index(self):
        self._assert_index(await self._get('dashboard'))

    async def test_missing_asset_is_a_404(self):
        with self.assertRaises(StarletteHTTPException) as raised:
            await self._get('assets/missing.js', accept='*/*')

        self.assertEqual(raised.exception.status_code, 404)

    async def test_dotted_route_falls_back_to_index_for_browsers(self):
        # SPA routes may contain dots (user names, file ids, versions); a
        # browser navigation still expects the shell.
        self._assert_index(await self._get('users/jane.doe'))

    async def test_path_traversal_never_escapes_the_static_root(self):
        with self.assertRaises(StarletteHTTPException) as raised:
            await self._get('../secret.txt', accept='*/*')

        self.assertEqual(raised.exception.status_code, 404)
        # Browser navigation degrades to the shell, never to the file outside
        # the root, with or without an extension.
        self._assert_index(await self._get('../secret.txt'))
        self._assert_index(await self._get('../secret'))

    async def test_non_get_methods_are_rejected(self):
        with self.assertRaises(StarletteHTTPException) as raised:
            await self._get('dashboard', method='POST')

        self.assertEqual(raised.exception.status_code, 405)

    async def test_custom_404_page_is_kept_for_missing_assets(self):
        (self.root / '404.html').write_text('<html>missing</html>')

        response = await self._get('assets/missing.js', accept='*/*')

        self.assertEqual(response.status_code, 404)
        self.assertEqual(Path(response.path).name, '404.html')


class CorsOriginRegexTests(TestCase):
    ALLOWED = (
        'http://localhost:3000',
        'https://127.0.0.1',
        'http://192.168.1.20:8080',
        'http://10.1.2.3',
        'http://172.16.0.1',
        'http://172.31.255.255',
        'https://host.tail1234.ts.net',
        'https://app.strem.io',
        'https://strem.io',
        'https://app.stremio.com',
        'https://plexio.stream',
        'https://cdn.plexio.stream',
    )
    REJECTED = (
        'https://evilstrem.io',
        'https://evilplexio.stream',
        'https://notstremio.com',
        'https://strem.io.evil.com',
        'https://localhost.evil.com',
    )

    def test_allows_known_clients_and_rejects_lookalike_domains(self):
        pattern = re.compile(settings.cors_origin_regex)

        for origin in self.ALLOWED:
            self.assertIsNotNone(pattern.fullmatch(origin), origin)
        for origin in self.REJECTED:
            self.assertIsNone(pattern.fullmatch(origin), origin)


class AllowedHostListTests(TestCase):
    def test_normalizes_case_whitespace_and_empty_entries(self):
        with patch.object(settings, 'allowed_hosts', ' Example.COM , ,*.TS.net, '):
            self.assertEqual(
                settings.allowed_host_list, ['example.com', '*.ts.net']
            )

    def test_unset_and_blank_values_yield_no_hosts(self):
        for value in (None, '', ' , , '):
            with self.subTest(value=value), patch.object(
                settings, 'allowed_hosts', value
            ):
                self.assertEqual(settings.allowed_host_list, [])


class BaseUrlValidationTests(TestCase):
    def test_accepts_values_that_build_public_urls(self):
        for value in (
            'https://plexio.example.com',
            'http://localhost:8080/',
            'https://example.com/plexio',
            '',
            None,
        ):
            with self.subTest(value=value):
                self.assertEqual(Settings(base_url=value).base_url, value)

    def test_rejects_values_that_cannot_build_public_urls(self):
        for value in (
            'example.com',
            'ftp://example.com',
            'https://user:pass@example.com',
            'https://example.com?x=1',
            'https://example.com#fragment',
        ):
            with self.subTest(value=value), self.assertRaises(ValidationError):
                Settings(base_url=value)
