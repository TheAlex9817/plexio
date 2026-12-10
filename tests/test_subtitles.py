from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from yarl import URL

from plexio.models.plex import PlexMediaMeta
from plexio.models.stremio import StremioMediaType
from plexio.routers.addon.manifest import get_manifest
from plexio.routers.addon.subtitles import get_subtitles


def configuration():
    return SimpleNamespace(
        discovery_url=URL('https://plex.example.test:32400'),
        streaming_url=URL('https://plex.example.test:32400'),
        access_token='secret',
        server_name='Home',
        sections=[],
        configured_collections=[],
    )


def media_with_subtitles():
    return PlexMediaMeta(
        guid='local://movie/1',
        type='movie',
        title='Example',
        ratingKey='1',
        key='/library/metadata/1',
        Media=[
            {
                'Part': [
                    {
                        'file': '/media/Example.mkv',
                        'key': '/library/parts/1/file.mkv',
                        'Stream': [
                            {'streamType': 3, 'id': 11, 'displayTitle': 'English',
                             'languageTag': 'en', 'key': '/library/streams/11'},
                            {'streamType': 2, 'id': 12, 'displayTitle': 'Audio'},
                        ],
                    }
                ],
            }
        ],
    )


class SubtitlesResourceTests(IsolatedAsyncioTestCase):
    async def test_manifest_declares_subtitles_resource(self):
        manifest = await get_manifest(configuration=configuration())
        names = [r['name'] for r in manifest.resources if isinstance(r, dict)]
        self.assertIn('subtitles', names)

    @patch('plexio.routers.addon.subtitles._resolve_stream_media', new_callable=AsyncMock)
    async def test_subtitles_returns_plex_subtitle_tracks(self, resolve):
        resolve.return_value = [media_with_subtitles()]

        result = await get_subtitles(
            http=object(),
            cache=None,
            configuration=configuration(),
            stremio_type=StremioMediaType.movie,
            media_id='plexio:rk-1',
        )

        self.assertEqual(len(result['subtitles']), 1)
        subtitle = result['subtitles'][0]
        self.assertEqual(subtitle['lang'], 'English')
        self.assertIn('/library/streams/11', subtitle['url'])

    @patch('plexio.routers.addon.subtitles._resolve_stream_media', new_callable=AsyncMock)
    async def test_subtitles_empty_when_no_tracks(self, resolve):
        item = media_with_subtitles()
        item.media[0]['Part'][0]['Stream'] = []
        resolve.return_value = [item]

        result = await get_subtitles(
            http=object(),
            cache=None,
            configuration=configuration(),
            stremio_type=StremioMediaType.movie,
            media_id='plexio:rk-1',
        )
        self.assertEqual(result['subtitles'], [])
