"""Shape hardening for the Plex JSON -> model boundary.

Plex's JSON does not always match the declared model types. The RED tests here
pin the failures found by feeding raw Plex shapes through the API layer:

* ``ratingKey`` (and siblings) arrives as an integer in some responses. The
  models declare ``str`` and pydantic v2 no longer coerces int -> str, so every
  section, collection, episode and on-deck listing raised ``ValidationError``
  and answered HTTP 500.
* an integer ``ratingKey`` was also joined straight into the request path,
  raising ``TypeError: unsupported operand type(s) for /: 'URL' and 'int'``.
* ``index: null`` on an episode broke the whole season instead of falling back
  to its position.
* one malformed entry (missing ``guid``/``title``) broke the whole listing
  instead of being skipped.
* ``imdb_to_plex_id`` compared ``media_type`` by identity, so a plain ``str``
  (a valid ``PlexMediaType`` value) matched movies as shows.
"""

from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from yarl import URL

from plexio.plex.media_server_api import (
    get_all_episodes,
    get_collection_media,
    get_media,
    get_on_deck,
    get_section_media,
    imdb_to_plex_id,
)

URL_ = URL('https://plex.example.test')
GET_JSON = 'plexio.plex.media_server_api.get_json'


def container(items):
    return {'MediaContainer': {'Metadata': items}}


class IntegerFieldCoercionTests(IsolatedAsyncioTestCase):
    @patch(GET_JSON, new_callable=AsyncMock)
    async def test_section_media_accepts_integer_rating_key(self, fetch):
        fetch.return_value = container(
            [
                {
                    'guid': 'local://movie/42',
                    'type': 'movie',
                    'title': 'Forty Two',
                    'ratingKey': 42,
                    'key': '/library/metadata/42',
                    'librarySectionID': 3,
                }
            ]
        )

        media = await get_section_media(
            client=object(),
            url=URL_,
            token='t',
            section_id='1',
            skip=0,
            search='',
            sort='Title',
        )

        self.assertEqual([item.rating_key for item in media], ['42'])
        self.assertEqual(media[0].key, '/library/metadata/42')
        self.assertEqual(media[0].library_sectionID, '3')

    @patch(GET_JSON, new_callable=AsyncMock)
    async def test_collection_media_accepts_integer_rating_key(self, fetch):
        fetch.return_value = container(
            [
                {
                    'guid': 'local://movie/7',
                    'type': 'movie',
                    'title': 'Seven',
                    'ratingKey': 7,
                }
            ]
        )

        media = await get_collection_media(
            client=object(),
            url=URL_,
            token='t',
            rating_key='10',
            skip=0,
        )

        self.assertEqual([item.rating_key for item in media], ['7'])

    @patch(GET_JSON, new_callable=AsyncMock)
    async def test_episodes_accept_integer_rating_keys(self, fetch):
        fetch.return_value = container(
            [
                {
                    'guid': 'local://episode/9',
                    'title': 'Nine',
                    'index': 1,
                    'parentIndex': 1,
                    'ratingKey': 9,
                    'parentRatingKey': 8,
                }
            ]
        )

        episodes = await get_all_episodes(
            client=object(),
            url=URL_,
            token='t',
            key='/library/metadata/8/children',
        )

        self.assertEqual([item.rating_key for item in episodes], ['9'])
        self.assertEqual(episodes[0].parent_rating_key, '8')

    @patch(GET_JSON, new_callable=AsyncMock)
    async def test_on_deck_exposes_integer_rating_key_as_text(self, fetch):
        fetch.return_value = container(
            [
                {
                    'guid': 'local://movie/7',
                    'type': 'movie',
                    'title': 'Seven',
                    'ratingKey': 7,
                }
            ]
        )

        items = await get_on_deck(client=object(), url=URL_, token='t')

        # The catalog handler feeds these raw entries straight to PlexMediaMeta.
        self.assertEqual(items[0]['ratingKey'], '7')

    @patch(GET_JSON, new_callable=AsyncMock)
    async def test_integer_section_rating_key_is_used_in_request_path(self, fetch):
        fetch.side_effect = [
            container([{'type': 'movie', 'ratingKey': 2}]),
            container(
                [
                    {
                        'guid': 'local://movie/2',
                        'type': 'movie',
                        'title': 'Two',
                        'ratingKey': 2,
                    }
                ]
            ),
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


class NullEpisodeIndexTests(IsolatedAsyncioTestCase):
    @patch(GET_JSON, new_callable=AsyncMock)
    async def test_null_episode_index_falls_back_to_position(self, fetch):
        fetch.return_value = container(
            [
                {'guid': 'local://episode/1', 'title': 'One', 'index': None},
                {'guid': 'local://episode/2', 'title': 'Two'},
            ]
        )

        episodes = await get_all_episodes(
            client=object(),
            url=URL_,
            token='t',
            key='/library/metadata/8/children',
        )

        self.assertEqual([item.index for item in episodes], [0, 1])


class MalformedEntryTests(IsolatedAsyncioTestCase):
    @patch(GET_JSON, new_callable=AsyncMock)
    async def test_entry_missing_required_fields_is_skipped(self, fetch):
        fetch.return_value = container(
            [
                {'type': 'movie', 'ratingKey': 11},
                {
                    'guid': 'local://movie/12',
                    'type': 'movie',
                    'title': 'Twelve',
                    'ratingKey': 12,
                },
            ]
        )

        media = await get_section_media(
            client=object(),
            url=URL_,
            token='t',
            section_id='1',
            skip=0,
            search='',
            sort='',
        )

        self.assertEqual([item.rating_key for item in media], ['12'])


class MediaTypeCoercionTests(IsolatedAsyncioTestCase):
    @patch(GET_JSON, new_callable=AsyncMock)
    async def test_match_lookup_accepts_plain_string_media_type(self, fetch):
        fetch.return_value = {
            'MediaContainer': {
                'totalSize': 1,
                'Metadata': [{'guid': 'plex://movie/1'}],
            }
        }

        result = await imdb_to_plex_id(
            client=object(),
            imdb_id='tt1',
            media_type='movie',
            token='t',
        )

        self.assertEqual(result, 'plex://movie/1')
        self.assertEqual(fetch.await_args.kwargs['params']['type'], 1)
