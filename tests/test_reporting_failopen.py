from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from fastapi import Response
from yarl import URL

from plexio.cache import MemoryCache
from plexio.models.plex import PlexMediaMeta
from plexio.models.stremio import StremioMediaType
from plexio.routers.addon.stream import get_stream

CONFIGURATION = SimpleNamespace(
    discovery_url=URL('https://plex.example.test:32400'),
    streaming_url=URL('https://plex.example.test:32400'),
    access_token='secret',
    server_name='Home',
    library_section_title='Movies',
    include_direct_play=True,
    include_transcode_original=False,
    include_transcode_down=False,
    transcode_down_qualities=[],
    include_plex_tv=False,
    report_playback=True,
    proxy_streams=True,
)


def media():
    return PlexMediaMeta(
        guid='local://movie/1',
        type='movie',
        title='Example',
        ratingKey='1',
        key='/library/metadata/1',
        Media=[
            {
                'videoResolution': '1080',
                'width': 1920,
                'Part': [
                    {'file': '/media/Example.mkv', 'key': '/library/parts/1/file.mkv',
                     'size': 1234, 'Stream': []}
                ],
            }
        ],
    )


class ReportingFailOpenTests(IsolatedAsyncioTestCase):
    @patch('plexio.routers.addon.stream._public_base_url')
    @patch('plexio.routers.addon.stream.get_media_by_rating_key', new_callable=AsyncMock)
    async def test_stream_still_served_when_public_url_fails(self, get_by_rating_key, base_url):
        from fastapi import HTTPException

        base_url.side_effect = HTTPException(status_code=500, detail='no url')
        get_by_rating_key.return_value = [media()]

        response = await get_stream(
            request=SimpleNamespace(url=SimpleNamespace(path='/s/stream')),
            response=Response(),
            http=object(),
            cache=MemoryCache(),
            configuration=CONFIGURATION,
            stremio_type=StremioMediaType.movie,
            media_id='plexio:rk-1',
        )

        # Streams must keep serving; reporting degrades to a plain direct URL.
        self.assertEqual(len(response.streams), 1)
        self.assertIn('/library/parts/1/file.mkv', response.streams[0].url)
        self.assertNotIn('/play/', response.streams[0].url)
