import asyncio
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch, AsyncMock

from yarl import URL

from plexio.plex.media_server_api import get_on_deck, get_section_media, get_collection_media


class TestMediaServerDeep(IsolatedAsyncioTestCase):
    async def test_get_on_deck_missing_media_container(self):
        with patch('plexio.plex.media_server_api.get_json', new_callable=AsyncMock) as gj:
            gj.return_value = {}
            result = await get_on_deck(client=object(), url=URL('https://x'), token='t')
            self.assertEqual(result, [])

    async def test_get_section_media_missing_container(self):
        with patch('plexio.plex.media_server_api.get_json', new_callable=AsyncMock) as gj:
            gj.return_value = {}
            result = await get_section_media(
                client=object(), url=URL('https://x'), token='t',
                section_id='1', skip=0, search='', sort='Title',
            )
            self.assertEqual(result, [])

    async def test_get_collection_media_missing_container(self):
        with patch('plexio.plex.media_server_api.get_json', new_callable=AsyncMock) as gj:
            gj.return_value = {}
            result = await get_collection_media(
                client=object(), url=URL('https://x'), token='t',
                rating_key='1', skip=0,
            )
            self.assertEqual(result, [])
