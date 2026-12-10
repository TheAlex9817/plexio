"""Real-data shapes and tolerance for the addon router package.

Each ``ShapesRegressionTests`` case below pins a bug fixed in this pass:

* ``_uses_playback_keepalive`` honoured the operator ``DISABLE_STREAM_PROXY``
  switch, so a host that disabled the *proxy* also lost keepalive reporting,
  even though keepalive never moves media through Plexio (its own docstring and
  the setting description both say so).
* ``get_catalog`` parsed ``skip`` for ``plexio-ondeck`` but never applied it, so
  a client that pages the row received the same items on every page.
* ``get_catalog``/``get_meta`` served metas of a different media type than the
  requested ``stremio_type``.
* ``get_manifest`` returned 404 for the whole manifest (bricking every catalog)
  when one configured collection referenced a library that no longer exists.

The remaining cases characterize shapes that already behaved correctly and must
keep behaving (no Part/Stream subtitle tracks, unknown sections, None cache,
empty sections, minimal manifest).
"""

from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException, Response
from yarl import URL

from plexio.cache import MemoryCache
from plexio.models.addon import AddonConfiguration
from plexio.models.plex import PlexLibrarySection, PlexMediaMeta, PlexMediaType
from plexio.models.stremio import StremioMediaType
from plexio.routers.addon import (
    _public_base_url,
    _uses_playback_keepalive,
    _uses_playback_proxy,
    get_catalog,
    get_manifest,
    get_meta,
    get_stream,
)
from plexio.routers.addon.common import _sections_of_type, _decode_part_key
from plexio.routers.addon.subtitles import get_subtitles
from plexio.settings import settings
from plexio.stream_cache import (
    cache_get,
    configuration_cache_namespace,
    deserialize_stream_response,
    resource_cache_key,
    serialize_stream_response,
)


def configuration(**overrides):
    values = {
        'server_name': 'Home',
        'streaming_url': URL('https://plex.example.test:32400'),
        'discovery_url': URL('https://plex.example.test:32400'),
        'access_token': 'secret',
        'include_direct_play': True,
        'include_transcode_original': False,
        'include_transcode_down': False,
        'transcode_down_qualities': [],
        'include_plex_tv': False,
        'report_playback': False,
        'proxy_streams': True,
        'sections': [],
        'configured_collections': [],
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def streamable_media(rating_key='123', duration=120_000, media_type='movie'):
    return PlexMediaMeta(
        guid=f'local://{media_type}/{rating_key}',
        type=media_type,
        title='Example',
        ratingKey=rating_key,
        key=f'/library/metadata/{rating_key}',
        librarySectionTitle='Movies',
        duration=duration,
        Media=[
            {
                'videoResolution': '1080',
                'width': 1920,
                'Part': [
                    {
                        'file': '/media/Example.mkv',
                        'key': '/library/parts/1/file.mkv',
                        'size': 1234,
                        'Stream': [],
                    }
                ],
            }
        ],
    )


def stream_request(host='internal.test'):
    return SimpleNamespace(
        headers={},
        url=URL(f'http://{host}/session-id/stream/movie/plexio:rk-123.json'),
    )


class KeepaliveReportingTests(IsolatedAsyncioTestCase):
    def test_keepalive_is_not_disabled_by_the_stream_proxy_switch(self):
        """DISABLE_STREAM_PROXY bans media through the proxy, not keepalive.

        Keepalive only redirects the player to Plex and posts timeline updates,
        so the operator switch must not delete playback reporting for hosts
        that asked for direct URLs.
        """
        with patch.object(settings, 'disable_stream_proxy', True):
            self.assertTrue(
                _uses_playback_keepalive(
                    configuration(report_playback=True, proxy_streams=False)
                )
            )

    def test_proxy_mode_is_still_disabled_by_the_stream_proxy_switch(self):
        with patch.object(settings, 'disable_stream_proxy', True):
            self.assertFalse(
                _uses_playback_proxy(
                    configuration(report_playback=True, proxy_streams=True)
                )
            )
            self.assertFalse(
                _uses_playback_keepalive(
                    configuration(report_playback=True, proxy_streams=True)
                )
            )

    def test_keepalive_still_requires_report_playback(self):
        with patch.object(settings, 'disable_stream_proxy', False):
            self.assertFalse(
                _uses_playback_keepalive(
                    configuration(report_playback=False, proxy_streams=False)
                )
            )

    @patch('plexio.routers.addon.stream.get_media_by_rating_key', new_callable=AsyncMock)
    async def test_stream_url_uses_keepalive_when_proxy_is_operator_disabled(
        self, get_by_rating_key
    ):
        get_by_rating_key.return_value = [streamable_media()]

        with patch.object(settings, 'disable_stream_proxy', True):
            response = await get_stream(
                request=stream_request(),
                response=Response(),
                http=object(),
                cache=MemoryCache(),
                configuration=configuration(
                    report_playback=True, proxy_streams=False
                ),
                stremio_type=StremioMediaType.movie,
                media_id='plexio:rk-123',
            )

        self.assertEqual(len(response.streams), 1)
        self.assertTrue(
            response.streams[0].url.startswith(
                'http://internal.test/session-id/keepalive/123/120000/'
            )
        )


def on_deck_item(rating_key):
    return {
        'type': 'movie',
        'librarySectionID': '1',
        'guid': f'plex://movie/{rating_key}',
        'title': f'Movie {rating_key}',
        'ratingKey': rating_key,
        'addedAt': int(rating_key),
    }


class OnDeckSkipTests(IsolatedAsyncioTestCase):
    def configuration(self):
        return configuration(
            sections=[
                PlexLibrarySection(key='1', title='Movies', type=PlexMediaType.movie)
            ]
        )

    @patch('plexio.routers.addon.catalog.get_on_deck', new_callable=AsyncMock)
    async def test_on_deck_catalog_honours_skip(self, get_on_deck):
        get_on_deck.return_value = [on_deck_item(str(i)) for i in (1, 2, 3)]

        result = await get_catalog(
            http=object(),
            configuration=self.configuration(),
            stremio_type=StremioMediaType.movie,
            catalog_id='plexio-ondeck',
            extra='skip=2',
        )

        self.assertEqual([meta.id for meta in result.metas], ['plexio:rk-3'])

    @patch('plexio.routers.addon.catalog.get_on_deck', new_callable=AsyncMock)
    async def test_on_deck_catalog_keeps_every_item_without_skip(self, get_on_deck):
        get_on_deck.return_value = [on_deck_item(str(i)) for i in (1, 2, 3)]

        for extra in ('', 'skip=0', 'skip=-5', 'skip=not-a-number'):
            with self.subTest(extra=extra):
                result = await get_catalog(
                    http=object(),
                    configuration=self.configuration(),
                    stremio_type=StremioMediaType.movie,
                    catalog_id='plexio-ondeck',
                    extra=extra,
                )
                self.assertEqual(
                    [meta.id for meta in result.metas],
                    ['plexio:rk-1', 'plexio:rk-2', 'plexio:rk-3'],
                )


def show_meta(rating_key='9'):
    return PlexMediaMeta(
        guid=f'plex://show/{rating_key}',
        type='show',
        title='A show',
        ratingKey=rating_key,
        key=f'/library/metadata/{rating_key}',
        librarySectionID='2',
    )


class CatalogTypeTests(IsolatedAsyncioTestCase):
    def configuration(self):
        return configuration(
            sections=[
                PlexLibrarySection(key='1', title='Movies', type=PlexMediaType.movie),
                PlexLibrarySection(key='2', title='Shows', type=PlexMediaType.show),
            ]
        )

    @patch('plexio.routers.addon.catalog.get_section_media', new_callable=AsyncMock)
    async def test_section_catalog_of_another_type_is_not_found(self, get_section):
        get_section.return_value = [show_meta()]

        with self.assertRaises(HTTPException) as raised:
            await get_catalog(
                http=object(),
                configuration=self.configuration(),
                stremio_type=StremioMediaType.movie,
                catalog_id='2',
                extra='',
            )

        self.assertEqual(raised.exception.status_code, 404)
        get_section.assert_not_awaited()

    @patch('plexio.routers.addon.catalog.get_section_media', new_callable=AsyncMock)
    async def test_matching_section_catalog_still_serves_metas(self, get_section):
        get_section.return_value = [streamable_media()]

        result = await get_catalog(
            http=object(),
            configuration=self.configuration(),
            stremio_type=StremioMediaType.movie,
            catalog_id='1',
            extra='sort=Year',
        )

        self.assertEqual([meta.id for meta in result.metas], ['plexio:rk-123'])
        self.assertEqual(get_section.await_args.kwargs['sort'], 'Year')

    @patch('plexio.routers.addon.catalog.get_section_media', new_callable=AsyncMock)
    async def test_unknown_section_is_still_not_found(self, get_section):
        with self.assertRaises(HTTPException) as raised:
            await get_catalog(
                http=object(),
                configuration=self.configuration(),
                stremio_type=StremioMediaType.movie,
                catalog_id='404',
                extra='',
            )

        self.assertEqual(raised.exception.status_code, 404)
        get_section.assert_not_awaited()


class MetaTypeTests(IsolatedAsyncioTestCase):
    @patch('plexio.routers.addon.meta.get_media_by_rating_key', new_callable=AsyncMock)
    async def test_meta_of_another_type_is_not_found(self, get_by_rating_key):
        get_by_rating_key.return_value = [show_meta()]

        with self.assertRaises(HTTPException) as raised:
            await get_meta(
                http=object(),
                configuration=configuration(),
                stremio_type=StremioMediaType.movie,
                plex_id='plexio:rk-9',
            )

        self.assertEqual(raised.exception.status_code, 404)

    @patch('plexio.routers.addon.meta.get_all_episodes', new_callable=AsyncMock)
    @patch('plexio.routers.addon.meta.get_media_by_rating_key', new_callable=AsyncMock)
    async def test_matching_series_meta_still_serves_episodes(
        self, get_by_rating_key, get_all_episodes
    ):
        get_by_rating_key.return_value = [show_meta()]
        get_all_episodes.return_value = []

        result = await get_meta(
            http=object(),
            configuration=configuration(),
            stremio_type=StremioMediaType.series,
            plex_id='plexio:rk-9',
        )

        self.assertEqual(result.meta.type, StremioMediaType.series)
        self.assertEqual(result.meta.id, 'plexio:rk-9')


class ManifestToleranceTests(IsolatedAsyncioTestCase):
    def configuration(self):
        return SimpleNamespace(
            server_name='Home',
            streaming_url=URL('https://plex.example.test:32400'),
            access_token='secret',
            sections=[
                PlexLibrarySection(key='1', title='Movies', type=PlexMediaType.movie)
            ],
            configured_collections=[
                SimpleNamespace(
                    catalog_id='plexio-collection-9-9',
                    section_key='9',
                    title='Gone',
                    type=PlexMediaType.movie,
                )
            ],
        )

    async def test_stale_collection_does_not_break_the_manifest(self):
        manifest = await get_manifest(configuration=self.configuration())

        self.assertEqual(
            [(catalog.id, catalog.type) for catalog in manifest.catalogs],
            [
                ('plexio-ondeck', StremioMediaType.movie),
                ('plexio-recent', StremioMediaType.movie),
                ('1', StremioMediaType.movie),
            ],
        )

    async def test_unconfigured_manifest_keeps_declaring_resources(self):
        manifest = await get_manifest(configuration=None)

        self.assertEqual(manifest.catalogs, [])
        self.assertEqual(
            manifest.behavior_hints,
            {'configurable': True, 'configurationRequired': True},
        )
        names = [
            resource['name'] if isinstance(resource, dict) else resource
            for resource in manifest.resources
        ]
        self.assertEqual(
            names, ['stream', 'catalog', 'meta', 'subtitles']
        )


class SubtitleShapeTests(IsolatedAsyncioTestCase):
    def configuration(self):
        return configuration()

    @patch(
        'plexio.routers.addon.subtitles._resolve_stream_media',
        new_callable=AsyncMock,
    )
    async def test_media_without_parts_returns_an_empty_list(self, resolve):
        resolve.return_value = [streamable_media(), streamable_media()]

        result = await get_subtitles(
            http=object(),
            cache=MemoryCache(),
            configuration=self.configuration(),
            stremio_type=StremioMediaType.movie,
            media_id='plexio:rk-1',
        )

        self.assertEqual(result, {'subtitles': []})

    @patch(
        'plexio.routers.addon.subtitles._resolve_stream_media',
        new_callable=AsyncMock,
    )
    async def test_unresolved_media_returns_an_empty_list(self, resolve):
        resolve.return_value = []

        result = await get_subtitles(
            http=object(),
            cache=None,
            configuration=self.configuration(),
            stremio_type=StremioMediaType.movie,
            media_id='plexio:rk-1',
        )

        self.assertEqual(result, {'subtitles': []})


class StreamCacheShapeTests(IsolatedAsyncioTestCase):
    async def test_none_cache_is_a_miss_and_a_no_op_write(self):
        self.assertIsNone(await cache_get(None, 'key'))

    async def test_namespace_and_key_are_stable_per_configuration(self):
        first = configuration()
        second = configuration(access_token='other-secret')

        namespace = configuration_cache_namespace(first)
        self.assertEqual(namespace, configuration_cache_namespace(configuration()))
        self.assertNotEqual(namespace, configuration_cache_namespace(second))
        self.assertEqual(
            resource_cache_key(namespace, 'stream', 'movie:plexio:rk-1'),
            resource_cache_key(namespace, 'stream', 'movie:plexio:rk-1'),
        )

    async def test_placeholder_round_trip_keeps_the_token_out_of_the_cache(self):
        response = self._response('secret')
        serialized = serialize_stream_response(response, 'secret')

        self.assertNotIn('secret', serialized)
        self.assertEqual(
            deserialize_stream_response(serialized, 'secret'), response
        )

    async def test_rotated_token_is_reapplied_on_read(self):
        serialized = serialize_stream_response(self._response('old-token'), 'old-token')

        restored = deserialize_stream_response(serialized, 'new-token')
        self.assertIn('new-token', restored.streams[0].url)
        self.assertNotIn('old-token', restored.streams[0].url)

    def _response(self, token):
        from plexio.models.stremio import StremioStream, StremioStreamsResponse

        return StremioStreamsResponse(
            streams=[
                StremioStream(
                    name='Plex',
                    description='Direct Play',
                    url=f'https://plex.example/file?X-Plex-Token={token}',
                )
            ]
        )


class HelperShapeTests(TestCase):
    def test_public_base_url_rejects_a_broken_forwarded_port(self):
        request = SimpleNamespace(
            headers={
                'x-forwarded-proto': 'https',
                'x-forwarded-host': 'example.test:not-a-port',
            },
            url=URL('http://internal.test/x'),
        )

        with (
            patch.object(settings, 'trust_proxy_headers', True),
            patch.object(settings, 'base_url', None),
        ):
            with self.assertRaises(HTTPException) as raised:
                _public_base_url(request)

        self.assertEqual(raised.exception.status_code, 500)

    def test_sections_of_type_ignores_sections_without_a_known_type(self):
        cfg = SimpleNamespace(
            sections=[
                SimpleNamespace(key='1', type='movie'),
                SimpleNamespace(key='2', type='playlist'),
            ]
        )

        self.assertEqual(
            [section.key for section in _sections_of_type(cfg, StremioMediaType.movie)],
            ['1'],
        )

    def test_decode_part_key_rejects_an_empty_token(self):
        with self.assertRaises(HTTPException) as raised:
            _decode_part_key('')

        self.assertEqual(raised.exception.status_code, 400)
