import asyncio
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException
from yarl import URL

from plexio.models.addon import AddonConfiguration
from plexio.models.plex import PlexMediaMeta
from plexio.models.stremio import StremioMediaType
from plexio.routers.addon import (
    _map_on_deck,
    _public_base_url,
    _recently_added,
    _resolve_stream_media,
    get_catalog,
    get_keepalive,
    get_manifest,
    get_play,
)
from plexio.settings import settings


def configuration(**overrides):
    values = {
        'accessToken': 'secret',
        'discoveryUrl': 'https://plex.example.test',
        'streamingUrl': 'https://plex.example.test',
        'serverName': 'Home',
        'sections': [
            {'key': '1', 'title': 'Movies', 'type': 'movie'},
            {'key': '2', 'title': 'Shows', 'type': 'show'},
        ],
    }
    values.update(overrides)
    return AddonConfiguration(**values)


def media(rating_key='7', media_type='movie', added_at=0):
    return PlexMediaMeta(
        guid=f'local://{media_type}/{rating_key}',
        type=media_type,
        title='Example',
        ratingKey=rating_key,
        addedAt=added_at,
    )


class PublicBaseUrlTests(TestCase):
    def request(self, url, headers=None):
        return SimpleNamespace(headers=headers or {}, url=URL(url))

    def test_ipv6_request_origin_is_supported(self):
        with (
            patch.object(settings, 'trust_proxy_headers', False),
            patch.object(settings, 'base_url', None),
        ):
            self.assertEqual(
                _public_base_url(self.request('http://[::1]:8000/x')),
                'http://[::1]:8000',
            )


class CatalogExtraTests(IsolatedAsyncioTestCase):
    @patch('plexio.routers.addon.catalog.get_section_media', new_callable=AsyncMock)
    async def test_search_keeps_ampersand_and_still_parses_following_extras(
        self, fetch
    ):
        fetch.return_value = []

        await get_catalog(
            http=object(),
            configuration=configuration(),
            stremio_type=StremioMediaType.movie,
            catalog_id='1',
            extra='search=Tom & Jerry&skip=20',
        )

        self.assertEqual(fetch.await_args.kwargs['search'], 'Tom & Jerry')
        self.assertEqual(fetch.await_args.kwargs['skip'], 20)


class MapOnDeckTests(IsolatedAsyncioTestCase):
    @patch('plexio.routers.addon.catalog.get_media', new_callable=AsyncMock)
    async def test_unresolved_show_uses_on_deck_fallback(self, get_media):
        get_media.return_value = []
        items = [
            {
                'librarySectionID': '2',
                'type': 'episode',
                'grandparentGuid': 'plex://show/1',
                'grandparentTitle': 'Show',
                'addedAt': 10,
            }
        ]

        result = await _map_on_deck(
            http=object(),
            items=items,
            configuration=configuration(),
            stremio_type=StremioMediaType.series,
        )

        self.assertEqual(len(result), 1)
        self.assertEqual(result[0].name, 'Show')

    @patch('plexio.routers.addon.catalog.get_media', new_callable=AsyncMock)
    async def test_null_optional_on_deck_fields_use_defaults(self, get_media):
        get_media.return_value = []
        items = [
            {
                'librarySectionID': '2',
                'type': 'episode',
                'grandparentGuid': 'plex://show/1',
                'grandparentTitle': None,
                'addedAt': None,
            }
        ]

        result = await _map_on_deck(
            http=object(),
            items=items,
            configuration=configuration(),
            stremio_type=StremioMediaType.series,
        )

        self.assertEqual(len(result), 1)


class RecentlyAddedTests(IsolatedAsyncioTestCase):
    @patch('plexio.routers.addon.catalog.get_section_media', new_callable=AsyncMock)
    async def test_sections_are_fetched_concurrently(self, fetch):
        active = 0
        maximum_active = 0

        async def fake_get_section_media(**_kwargs):
            nonlocal active, maximum_active
            active += 1
            maximum_active = max(maximum_active, active)
            await asyncio.sleep(0)
            active -= 1
            return []

        fetch.side_effect = fake_get_section_media
        two_movie_sections = configuration(
            sections=[
                {'key': '1', 'title': 'Movies A', 'type': 'movie'},
                {'key': '3', 'title': 'Movies B', 'type': 'movie'},
            ]
        )

        await _recently_added(
            http=object(),
            configuration=two_movie_sections,
            stremio_type=StremioMediaType.movie,
            skip=0,
        )

        self.assertEqual(maximum_active, 2)

    @patch('plexio.routers.addon.catalog.get_section_media', new_callable=AsyncMock)
    async def test_merges_sections_by_date_added_and_caps_at_100(self, fetch):
        first = [media(rating_key=str(i), added_at=i) for i in range(60)]
        second = [
            media(rating_key=str(100 + i), media_type='show', added_at=100 + i)
            for i in range(60)
        ]
        fetch.side_effect = [first, second]
        two_movie_sections = configuration(
            sections=[
                {'key': '1', 'title': 'Movies A', 'type': 'movie'},
                {'key': '3', 'title': 'Movies B', 'type': 'movie'},
            ]
        )

        result = await _recently_added(
            http=object(),
            configuration=two_movie_sections,
            stremio_type=StremioMediaType.movie,
            skip=0,
        )

        self.assertEqual(len(result), 100)
        self.assertEqual(result[0].id, 'plexio:rk-159')


class ManifestCatalogOrderTests(IsolatedAsyncioTestCase):
    async def test_catalog_order_matches_previous_manifest_layout(self):
        manifest = await get_manifest(configuration(), session_id='session')

        self.assertEqual(
            [(catalog.id, catalog.type) for catalog in manifest.catalogs],
            [
                ('plexio-ondeck', StremioMediaType.movie),
                ('plexio-ondeck', StremioMediaType.series),
                ('plexio-recent', StremioMediaType.movie),
                ('plexio-recent', StremioMediaType.series),
                ('1', StremioMediaType.movie),
                ('2', StremioMediaType.series),
            ],
        )


class ErrorPathTests(IsolatedAsyncioTestCase):
    async def test_malformed_plexio_stream_id_is_not_found(self):
        with self.assertRaises(HTTPException) as raised:
            await _resolve_stream_media(
                http=object(),
                cache=None,
                configuration=configuration(),
                namespace='namespace',
                stremio_type=StremioMediaType.movie,
                media_id='plexio:!!',
            )

        self.assertEqual(raised.exception.status_code, 404)

    async def test_play_route_is_not_found_when_proxy_is_disabled(self):
        with self.assertRaises(HTTPException) as raised:
            await get_play(
                request=SimpleNamespace(),
                http=object(),
                configuration=SimpleNamespace(
                    report_playback=True,
                    proxy_streams=False,
                ),
                rating_key='123',
                duration=1000,
                part_b64='L2xpYnJhcnkvcGFydHMvMS9maWxlLm1rdg',
            )

        self.assertEqual(raised.exception.status_code, 404)

    async def test_keepalive_route_is_not_found_when_reporting_is_disabled(self):
        with self.assertRaises(HTTPException) as raised:
            await get_keepalive(
                request=SimpleNamespace(method='GET'),
                http=object(),
                configuration=SimpleNamespace(
                    report_playback=False,
                    proxy_streams=False,
                ),
                rating_key='123',
                duration=1000,
                part_b64='L2xpYnJhcnkvcGFydHMvMS9maWxlLm1rdg',
            )

        self.assertEqual(raised.exception.status_code, 404)
