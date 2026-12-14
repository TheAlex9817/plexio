import base64
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException, Response
from yarl import URL

from plexio.cache import MemoryCache
from plexio.models.addon import PlexConnectionKind
from plexio.models.plex import PlexLibrarySection, PlexMediaMeta, PlexMediaType
from plexio.models.stremio import StremioMediaType
from plexio.routers.addon import (
    _public_base_url,
    _resolve_rating_key_stream_media,
    _resolve_stream_media,
    get_catalog,
    get_keepalive,
    get_meta,
    get_play,
    get_stream,
)
from plexio.settings import settings

CONFIGURATION = SimpleNamespace(
    discovery_url=URL('https://plex.example.test'),
    streaming_url=URL('https://plex.example.test'),
    access_token='secret',
    sections=[],
    configured_collections=[],
)


def b64(value: str) -> str:
    return base64.urlsafe_b64encode(value.encode()).rstrip(b'=').decode()


def streamable_media(rating_key='123', media_type='movie', duration=None):
    return PlexMediaMeta(
        guid=f'local://{media_type}/{rating_key}',
        type=media_type,
        title='Personal media',
        ratingKey=rating_key,
        key=f'/library/metadata/{rating_key}',
        librarySectionTitle='Personal',
        duration=duration,
        Media=[
            {
                'Part': [
                    {
                        'file': '/media/personal.mkv',
                        'key': '/library/parts/1/file.mkv',
                        'size': 1024,
                    }
                ],
                'videoResolution': '1080',
                'width': 1920,
            }
        ],
    )


def stream_configuration(**overrides):
    values = {
        'server_name': 'Test server',
        'streaming_url': URL('https://plex.example.test:32400'),
        'discovery_url': URL('https://plex.example.test:32400'),
        'access_token': 'secret',
        'include_direct_play': True,
        'include_transcode_original': False,
        'include_transcode_down': False,
        'transcode_down_qualities': [],
        'include_plex_tv': False,
        'report_playback': True,
        'proxy_streams': True,
        'direct_play_connections': [
            (URL('https://plex.example.test:32400'), PlexConnectionKind.remote)
        ],
        'sections': [],
        'configured_collections': [],
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def stream_request(host):
    return SimpleNamespace(
        headers={
            'x-forwarded-proto': 'https',
            'x-forwarded-host': host,
        },
        url=URL('http://internal/session/stream/movie/plexio:rk-123.json'),
    )


class PublicBaseUrlTests(TestCase):
    def request(self, url, headers=None):
        return SimpleNamespace(headers=headers or {}, url=URL(url))

    def test_uses_forwarded_origin_with_multiple_values(self):
        request = self.request(
            'http://internal/x',
            {
                'x-forwarded-proto': 'https, http',
                'x-forwarded-host': 'public.example.test, internal',
            },
        )

        with (
            patch.object(settings, 'trust_proxy_headers', True),
            patch.object(settings, 'base_url', None),
        ):
            self.assertEqual(_public_base_url(request), 'https://public.example.test')

    def test_missing_host_is_an_error(self):
        with (
            patch.object(settings, 'trust_proxy_headers', False),
            patch.object(settings, 'base_url', None),
        ):
            with self.assertRaises(HTTPException) as raised:
                _public_base_url(self.request('http://'))

        self.assertEqual(raised.exception.status_code, 500)

    def test_rejects_non_http_base_url(self):
        with patch.object(settings, 'base_url', 'ftp://example.test'):
            with self.assertRaises(HTTPException) as raised:
                _public_base_url(self.request('http://internal/x'))

        self.assertEqual(raised.exception.status_code, 500)


class CatalogRouteTests(IsolatedAsyncioTestCase):
    def configuration(self):
        values = vars(CONFIGURATION).copy()
        values['sections'] = [
            PlexLibrarySection(key='1', title='Movies', type=PlexMediaType.movie)
        ]
        return SimpleNamespace(**values)

    @patch('plexio.plex.media_server_api.get_json', new_callable=AsyncMock)
    async def test_unknown_sort_falls_back_to_default(self, get_json):
        get_json.return_value = {'MediaContainer': {'Metadata': []}}

        result = await get_catalog(
            http=object(),
            configuration=self.configuration(),
            stremio_type=StremioMediaType.movie,
            catalog_id='1',
            extra='sort=NotARealSort',
        )

        self.assertEqual(result.metas, [])
        self.assertEqual(get_json.await_args.kwargs['params']['sort'], 'title')

    @patch('plexio.plex.media_server_api.get_json', new_callable=AsyncMock)
    async def test_unknown_section_is_not_found(self, get_json):
        get_json.return_value = {'MediaContainer': {'Metadata': []}}

        with self.assertRaises(HTTPException) as raised:
            await get_catalog(
                http=object(),
                configuration=self.configuration(),
                stremio_type=StremioMediaType.movie,
                catalog_id='2',
                extra='',
            )

        self.assertEqual(raised.exception.status_code, 404)
        get_json.assert_not_awaited()


class MetaRouteTests(IsolatedAsyncioTestCase):
    @patch('plexio.routers.addon.meta.get_media_by_rating_key', new_callable=AsyncMock)
    async def test_episode_media_type_is_not_found(self, get_by_rating_key):
        get_by_rating_key.return_value = [
            PlexMediaMeta(
                guid='local://episode/9',
                type='episode',
                title='Episode',
                ratingKey='9',
            )
        ]

        with self.assertRaises(HTTPException) as raised:
            await get_meta(
                http=object(),
                configuration=CONFIGURATION,
                stremio_type=StremioMediaType.series,
                plex_id='plexio:rk-9',
            )

        self.assertEqual(raised.exception.status_code, 404)

    @patch('plexio.routers.addon.meta.get_media_by_rating_key', new_callable=AsyncMock)
    async def test_composite_rating_key_is_not_found(self, get_by_rating_key):
        get_by_rating_key.return_value = [
            PlexMediaMeta(
                guid='local://movie/100',
                type='movie',
                title='Movie',
                ratingKey='100',
            )
        ]

        with self.assertRaises(HTTPException) as raised:
            await get_meta(
                http=object(),
                configuration=CONFIGURATION,
                stremio_type=StremioMediaType.series,
                plex_id='plexio:rk-100:2:3',
            )

        self.assertEqual(raised.exception.status_code, 404)
        get_by_rating_key.assert_not_awaited()


class ResolveMediaTests(IsolatedAsyncioTestCase):
    @patch('plexio.routers.addon.stream.get_media', new_callable=AsyncMock)
    async def test_empty_media_id_does_not_query_plex(self, get_media):
        result = await _resolve_stream_media(
            http=object(),
            cache=None,
            configuration=CONFIGURATION,
            namespace='namespace',
            stremio_type=StremioMediaType.movie,
            media_id='',
        )

        self.assertEqual(result, [])
        get_media.assert_not_awaited()

    @patch('plexio.routers.addon.stream.get_media_by_rating_key', new_callable=AsyncMock)
    async def test_movie_composite_rating_key_does_not_query_plex(
        self, get_by_rating_key
    ):
        get_by_rating_key.return_value = []

        result = await _resolve_rating_key_stream_media(
            http=object(),
            cache=None,
            configuration=CONFIGURATION,
            namespace='namespace',
            stremio_type=StremioMediaType.movie,
            rating_key_value='100:2:3',
        )

        self.assertEqual(result, [])
        get_by_rating_key.assert_not_awaited()


class StreamRouteTests(IsolatedAsyncioTestCase):
    @patch('plexio.routers.addon.stream.get_media_by_rating_key', new_callable=AsyncMock)
    async def test_play_prefix_is_not_reused_across_public_hosts(
        self, get_by_rating_key
    ):
        get_by_rating_key.return_value = [streamable_media(duration=120_000)]
        cache = MemoryCache()

        with (
            patch.object(settings, 'trust_proxy_headers', True),
            patch.object(settings, 'base_url', None),
            patch.object(settings, 'stream_cache_ttl', 300),
        ):
            first = await get_stream(
                request=stream_request('first.example.test'),
                response=Response(),
                http=object(),
                cache=cache,
                configuration=stream_configuration(),
                stremio_type=StremioMediaType.movie,
                media_id='plexio:rk-123',
            )
            second = await get_stream(
                request=stream_request('second.example.test'),
                response=Response(),
                http=object(),
                cache=cache,
                configuration=stream_configuration(),
                stremio_type=StremioMediaType.movie,
                media_id='plexio:rk-123',
            )

        self.assertTrue(
            first.streams[0].url.startswith(
                'https://first.example.test/session/play/123/120000/'
            )
        )
        self.assertTrue(
            second.streams[0].url.startswith(
                'https://second.example.test/session/play/123/120000/'
            )
        )

    @patch('plexio.routers.addon.stream.cache_get', new_callable=AsyncMock)
    @patch('plexio.routers.addon.stream.get_media_by_rating_key', new_callable=AsyncMock)
    async def test_invalid_cache_entry_falls_back_to_lookup(
        self, get_by_rating_key, cache_get
    ):
        cache_get.return_value = 'not-json'
        get_by_rating_key.return_value = [streamable_media()]

        with patch.object(settings, 'stream_cache_ttl', 300):
            result = await get_stream(
                request=SimpleNamespace(),
                response=Response(),
                http=object(),
                cache=MemoryCache(),
                configuration=stream_configuration(report_playback=False),
                stremio_type=StremioMediaType.movie,
                media_id='plexio:rk-123',
            )

        self.assertEqual(len(result.streams), 1)
        get_by_rating_key.assert_awaited_once()


class PlaybackRouteTests(IsolatedAsyncioTestCase):
    @patch('plexio.routers.addon.playback.proxy_playback', new_callable=AsyncMock)
    async def test_play_decodes_valid_part_path(self, proxy_playback):
        proxy_playback.return_value = Response()

        await get_play(
            request=SimpleNamespace(),
            http=object(),
            configuration=SimpleNamespace(report_playback=True, proxy_streams=True),
            rating_key='123',
            duration=1000,
            part_b64=b64('/library/parts/1/file.mkv'),
        )

        self.assertEqual(
            proxy_playback.await_args.kwargs['part_key'],
            '/library/parts/1/file.mkv',
        )

    @patch('plexio.routers.addon.playback.proxy_playback', new_callable=AsyncMock)
    async def test_play_rejects_part_path_without_leading_slash(
        self, proxy_playback
    ):
        with self.assertRaises(HTTPException) as raised:
            await get_play(
                request=SimpleNamespace(),
                http=object(),
                configuration=SimpleNamespace(
                    report_playback=True, proxy_streams=True
                ),
                rating_key='123',
                duration=1000,
                part_b64=b64('library/parts/1/file.mkv'),
            )

        self.assertEqual(raised.exception.status_code, 400)
        proxy_playback.assert_not_awaited()

    @patch('plexio.routers.addon.playback.proxy_playback', new_callable=AsyncMock)
    async def test_play_rejects_undecodable_part_path(self, proxy_playback):
        with self.assertRaises(HTTPException) as raised:
            await get_play(
                request=SimpleNamespace(),
                http=object(),
                configuration=SimpleNamespace(
                    report_playback=True, proxy_streams=True
                ),
                rating_key='123',
                duration=1000,
                part_b64='//4',
            )

        self.assertEqual(raised.exception.status_code, 400)
        proxy_playback.assert_not_awaited()

    @patch('plexio.routers.addon.playback.start_keepalive')
    async def test_keepalive_rejects_part_path_without_leading_slash(
        self, start_keepalive
    ):
        with self.assertRaises(HTTPException) as raised:
            await get_keepalive(
                request=SimpleNamespace(method='GET', headers={}, client=None),
                http=object(),
                configuration=SimpleNamespace(
                    report_playback=True, proxy_streams=False
                ),
                rating_key='123',
                duration=1000,
                part_b64=b64('library/parts/1/file.mkv'),
            )

        self.assertEqual(raised.exception.status_code, 400)
        start_keepalive.assert_not_called()

    @patch('plexio.routers.addon.playback.start_keepalive')
    async def test_keepalive_decodes_valid_part_path(self, start_keepalive):
        await get_keepalive(
            request=SimpleNamespace(method='GET', headers={}, client=None),
            http=object(),
            configuration=SimpleNamespace(
                report_playback=True, proxy_streams=False
            ),
            rating_key='123',
            duration=1000,
            part_b64=b64('/library/parts/1/file.mkv'),
        )

        self.assertEqual(
            start_keepalive.call_args.kwargs['part_key'],
            '/library/parts/1/file.mkv',
        )
        self.assertTrue(start_keepalive.call_args.kwargs['start_reporting'])

    @patch('plexio.routers.addon.playback.start_keepalive')
    async def test_keepalive_head_probe_does_not_start_reporting(
        self, start_keepalive
    ):
        await get_keepalive(
            request=SimpleNamespace(method='HEAD', headers={}, client=None),
            http=object(),
            configuration=SimpleNamespace(
                report_playback=True, proxy_streams=False
            ),
            rating_key='123',
            duration=1000,
            part_b64=b64('/library/parts/1/file.mkv'),
        )

        self.assertFalse(start_keepalive.call_args.kwargs['start_reporting'])
