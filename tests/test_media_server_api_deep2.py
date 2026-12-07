from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from aiohttp import ServerDisconnectedError
from yarl import URL

from plexio.cache import MemoryCache
from plexio.models.plex import PlexEpisodeMeta, PlexMediaType
from plexio.plex.media_server_api import (
    _server_cache_namespace,
    check_server_connection,
    get_all_episodes,
    get_collection_media,
    get_episode_guid,
    get_media,
    get_section_media,
    imdb_to_plex_id,
    stremio_to_plex_id,
)

URL_ = URL('https://plex.example.test')
GET_JSON = 'plexio.plex.media_server_api.get_json'


def movie(rating_key='1', **overrides):
    payload = {
        'guid': f'local://movie/{rating_key}',
        'type': 'movie',
        'title': f'Movie {rating_key}',
        'ratingKey': rating_key,
    }
    payload.update(overrides)
    return payload


class _ConnectionResponse:
    def __init__(self, status=200):
        self.status = status

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, traceback):
        return False

    async def read(self):
        return b''


class _ConnectionClient:
    def __init__(self, *, response=None, error=None):
        self.response = response
        self.error = error

    def get(self, _url, **_kwargs):
        if self.error is not None:
            raise self.error
        return self.response

    def request(self, _method, _url, **kwargs):
        return self.get(_url, **kwargs)


class _GetOnlyCache:
    async def get(self, _key):
        return None


class CheckServerConnectionTests(IsolatedAsyncioTestCase):
    async def test_connection_probe_treats_disconnect_as_unreachable(self):
        client = _ConnectionClient(error=ServerDisconnectedError())

        result = await check_server_connection(client=client, url=URL_, token='t')

        self.assertFalse(result)

    async def test_connection_probe_treats_non_ok_status_as_unreachable(self):
        client = _ConnectionClient(response=_ConnectionResponse(status=401))

        result = await check_server_connection(client=client, url=URL_, token='t')

        self.assertFalse(result)


class SectionMediaTests(IsolatedAsyncioTestCase):
    @patch(GET_JSON, new_callable=AsyncMock)
    async def test_unknown_sort_is_ignored_instead_of_raising(self, fetch):
        fetch.return_value = {'MediaContainer': {'Metadata': []}}

        result = await get_section_media(
            client=object(),
            url=URL_,
            token='t',
            section_id='1',
            skip=0,
            search='',
            sort='Not a Plex sort',
        )

        self.assertEqual(result, [])
        self.assertNotIn('sort', fetch.await_args.kwargs['params'])

    @patch(GET_JSON, new_callable=AsyncMock)
    async def test_known_sort_still_maps_to_plex_value(self, fetch):
        fetch.return_value = {'MediaContainer': {'Metadata': []}}

        await get_section_media(
            client=object(),
            url=URL_,
            token='t',
            section_id='1',
            skip=0,
            search='',
            sort='Title (desc)',
        )

        self.assertEqual(fetch.await_args.kwargs['params']['sort'], 'title:desc')


class CollectionMediaTests(IsolatedAsyncioTestCase):
    @patch(GET_JSON, new_callable=AsyncMock)
    async def test_non_dict_metadata_entries_are_skipped(self, fetch):
        fetch.return_value = {
            'MediaContainer': {'Metadata': [None, 'junk', movie('7')]},
        }

        media = await get_collection_media(
            client=object(),
            url=URL_,
            token='t',
            rating_key='42',
            skip=0,
        )

        self.assertEqual([item.rating_key for item in media], ['7'])


class GetMediaTests(IsolatedAsyncioTestCase):
    @patch(GET_JSON, new_callable=AsyncMock)
    async def test_section_without_rating_key_is_skipped(self, fetch):
        fetch.side_effect = [
            {
                'MediaContainer': {
                    'Metadata': [
                        {'type': 'movie'},
                        {'type': 'movie', 'ratingKey': '2'},
                    ]
                }
            },
            {'MediaContainer': {'Metadata': [movie('2')]}},
        ]

        media = await get_media(
            client=object(),
            url=URL_,
            token='t',
            guid='plex://movie/2',
        )

        self.assertEqual([item.rating_key for item in media], ['2'])
        self.assertEqual(fetch.await_count, 2)
        self.assertEqual(
            fetch.await_args_list[1].kwargs['url'].path,
            '/library/metadata/2',
        )

    @patch(GET_JSON, new_callable=AsyncMock)
    async def test_empty_section_list_returns_no_media(self, fetch):
        fetch.return_value = {'MediaContainer': {'Metadata': []}}

        media = await get_media(
            client=object(),
            url=URL_,
            token='t',
            guid='plex://movie/1',
        )

        self.assertEqual(media, [])
        self.assertEqual(fetch.await_count, 1)


class AllEpisodesTests(IsolatedAsyncioTestCase):
    @patch(GET_JSON, new_callable=AsyncMock)
    async def test_key_without_leading_slash_is_not_truncated(self, fetch):
        fetch.return_value = {'MediaContainer': {'Metadata': []}}

        await get_all_episodes(
            client=object(),
            url=URL_,
            token='t',
            key='library/metadata/10/children',
        )

        self.assertEqual(
            fetch.await_args.kwargs['url'],
            'https://plex.example.test/library/metadata/10/allLeaves',
        )

    @patch(GET_JSON, new_callable=AsyncMock)
    async def test_empty_key_returns_no_episodes_without_fetching(self, fetch):
        episodes = await get_all_episodes(
            client=object(),
            url=URL_,
            token='t',
            key='',
        )

        self.assertEqual(episodes, [])
        fetch.assert_not_awaited()

    @patch(GET_JSON, new_callable=AsyncMock)
    async def test_missing_index_falls_back_to_position(self, fetch):
        fetch.return_value = {
            'MediaContainer': {
                'Metadata': [
                    {'guid': 'local://episode/1', 'title': 'One'},
                    {'guid': 'local://episode/2', 'title': 'Two'},
                ]
            }
        }

        episodes = await get_all_episodes(
            client=object(),
            url=URL_,
            token='t',
            key='/library/metadata/10/children',
        )

        self.assertEqual([episode.index for episode in episodes], [0, 1])


class ImdbToPlexIdTests(IsolatedAsyncioTestCase):
    @patch(GET_JSON, new_callable=AsyncMock)
    async def test_metadata_that_is_not_a_list_returns_none(self, fetch):
        fetch.return_value = {
            'MediaContainer': {'totalSize': 1, 'Metadata': {'guid': 'plex://movie/1'}},
        }

        result = await imdb_to_plex_id(
            client=object(),
            imdb_id='tt1',
            media_type=PlexMediaType.movie,
            token='t',
        )

        self.assertIsNone(result)

    @patch(GET_JSON, new_callable=AsyncMock)
    async def test_non_dict_metadata_entries_are_skipped(self, fetch):
        fetch.return_value = {
            'MediaContainer': {
                'totalSize': 1,
                'Metadata': [None, {'guid': 'plex://movie/1'}],
            },
        }

        result = await imdb_to_plex_id(
            client=object(),
            imdb_id='tt1',
            media_type=PlexMediaType.movie,
            token='t',
        )

        self.assertEqual(result, 'plex://movie/1')

    @patch(GET_JSON, new_callable=AsyncMock)
    async def test_zero_total_size_is_not_a_match(self, fetch):
        fetch.return_value = {
            'MediaContainer': {'totalSize': 0, 'Metadata': [{'guid': 'x'}]},
        }

        result = await imdb_to_plex_id(
            client=object(),
            imdb_id='tt1',
            media_type=PlexMediaType.movie,
            token='t',
        )

        self.assertIsNone(result)


class GetEpisodeGuidTests(IsolatedAsyncioTestCase):
    @patch('plexio.plex.media_server_api.get_all_episodes', new_callable=AsyncMock)
    async def test_matching_season_and_episode_returns_guid(self, episodes):
        episodes.return_value = [
            PlexEpisodeMeta(
                guid='local://episode/1',
                title='One',
                index=3,
                parentIndex=2,
            )
        ]

        result = await get_episode_guid(
            client=object(),
            url=URL_,
            token='t',
            show_guid='/library/metadata/10/children',
            season='2',
            episode='3',
        )

        self.assertEqual(result, 'local://episode/1')

    @patch('plexio.plex.media_server_api.get_all_episodes', new_callable=AsyncMock)
    async def test_no_matching_episode_returns_none(self, episodes):
        episodes.return_value = [
            PlexEpisodeMeta(
                guid='local://episode/1',
                title='One',
                index=3,
                parentIndex=2,
            )
        ]

        result = await get_episode_guid(
            client=object(),
            url=URL_,
            token='t',
            show_guid='/library/metadata/10/children',
            season='2',
            episode='4',
        )

        self.assertIsNone(result)

    @patch(GET_JSON, new_callable=AsyncMock)
    async def test_missing_show_key_returns_none_without_fetching(self, fetch):
        result = await get_episode_guid(
            client=object(),
            url=URL_,
            token='t',
            show_guid=None,
            season='2',
            episode='3',
        )

        self.assertIsNone(result)
        fetch.assert_not_awaited()


class StremioToPlexIdTests(IsolatedAsyncioTestCase):
    @patch('plexio.plex.media_server_api.imdb_to_plex_id', new_callable=AsyncMock)
    async def test_works_without_a_cache(self, match):
        match.return_value = 'plex://movie/1'

        result = await stremio_to_plex_id(
            client=object(),
            url=URL_,
            token='t',
            cache=None,
            stremio_id='tt1',
            media_type=PlexMediaType.movie,
        )

        self.assertEqual(result, 'plex://movie/1')

    @patch('plexio.plex.media_server_api.imdb_to_plex_id', new_callable=AsyncMock)
    async def test_cache_without_set_method_is_tolerated(self, match):
        match.return_value = 'plex://movie/1'

        result = await stremio_to_plex_id(
            client=object(),
            url=URL_,
            token='t',
            cache=_GetOnlyCache(),
            stremio_id='tt1',
            media_type=PlexMediaType.movie,
        )

        self.assertEqual(result, 'plex://movie/1')

    @patch('plexio.plex.media_server_api.get_media', new_callable=AsyncMock)
    @patch('plexio.plex.media_server_api.imdb_to_plex_id', new_callable=AsyncMock)
    async def test_show_id_with_empty_season_is_rejected(self, match, media):
        match.return_value = 'plex://show/1'

        result = await stremio_to_plex_id(
            client=object(),
            url=URL_,
            token='t',
            cache=MemoryCache(),
            stremio_id='tt1::2',
            media_type=PlexMediaType.show,
        )

        self.assertIsNone(result)
        match.assert_not_awaited()
        media.assert_not_awaited()

    @patch('plexio.plex.media_server_api.imdb_to_plex_id', new_callable=AsyncMock)
    async def test_resolved_id_is_cached_and_reused(self, match):
        match.return_value = 'plex://movie/1'
        cache = MemoryCache()

        first = await stremio_to_plex_id(
            client=object(),
            url=URL_,
            token='t',
            cache=cache,
            stremio_id='tt1',
            media_type=PlexMediaType.movie,
        )
        second = await stremio_to_plex_id(
            client=object(),
            url=URL_,
            token='t',
            cache=cache,
            stremio_id='tt1',
            media_type=PlexMediaType.movie,
        )

        self.assertEqual(first, 'plex://movie/1')
        self.assertEqual(second, 'plex://movie/1')
        match.assert_awaited_once()


class ServerCacheNamespaceTests(IsolatedAsyncioTestCase):
    def test_equivalent_urls_share_a_namespace(self):
        self.assertEqual(
            _server_cache_namespace(URL('https://plex.example.test'), 't'),
            _server_cache_namespace(URL('https://plex.example.test/'), 't'),
        )

    def test_different_servers_and_tokens_get_different_namespaces(self):
        base = _server_cache_namespace(URL('https://a.example.test'), 't')
        other_server = _server_cache_namespace(URL('https://b.example.test'), 't')
        other_token = _server_cache_namespace(URL('https://a.example.test'), 'u')

        self.assertEqual(len(base), 64)
        self.assertEqual(len({base, other_server, other_token}), 3)
