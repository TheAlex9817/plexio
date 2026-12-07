from types import SimpleNamespace
from unittest import TestCase

from yarl import URL

from plexio.models.addon import PlexConnectionKind
from plexio.models.plex import (
    PlexMediaMeta,
    Resolution,
    _external_subtitles,
    _playback_priority,
    _plex_url,
    _resolution_label,
)


def configuration(**overrides):
    values = {
        'server_name': 'Home',
        'streaming_url': URL('https://primary.plex.direct:32400'),
        'direct_play_connections': [
            (URL('https://primary.plex.direct:32400'), PlexConnectionKind.remote),
        ],
        'access_token': 'secret',
        'include_direct_play': True,
        'include_transcode_original': False,
        'include_transcode_down': False,
        'transcode_down_qualities': [],
        'include_plex_tv': False,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def media(**overrides):
    values = {
        'guid': 'local://movie/1',
        'type': 'movie',
        'title': 'Example',
        'ratingKey': '1',
        'key': '/library/metadata/1',
        'librarySectionTitle': 'Movies',
        'Media': [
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
    }
    values.update(overrides)
    return PlexMediaMeta(**values)


class ExternalSubtitleTests(TestCase):
    def test_skips_streams_without_key_id_or_title(self):
        streams = [
            {'key': '/library/streams/7'},
            {'id': 8, 'key': '/library/streams/8'},
            {'id': 9, 'displayTitle': 'English', 'key': '/library/streams/9'},
        ]

        result = _external_subtitles(streams, URL('https://plex.example.test'), 'tok')

        self.assertEqual([s['id'] for s in result], ['8', '9'])
        self.assertEqual([s['lang'] for s in result], ['Unknown', 'English'])
        self.assertEqual(
            result[1]['url'],
            'https://plex.example.test/library/streams/9?X-Plex-Token=tok',
        )


class StreamBuildingEdgeCaseTests(TestCase):
    def test_null_stream_list_does_not_crash(self):
        item = media()
        item.media[0]['Part'][0]['Stream'] = None

        streams = item.get_stremio_streams(configuration())

        self.assertEqual(len(streams), 1)

    def test_stream_without_stream_type_is_ignored(self):
        item = media()
        item.media[0]['Part'][0]['Stream'] = [{'codec': 'aac', 'channels': 2}]

        streams = item.get_stremio_streams(configuration())

        self.assertEqual(len(streams), 1)
        self.assertNotIn('Audio:', streams[0].description)

    def test_transcode_down_accepts_numeric_string_width(self):
        item = media()
        item.media[0]['width'] = '1920'

        streams = item.get_stremio_streams(
            configuration(
                include_transcode_down=True,
                transcode_down_qualities=[Resolution.R720],
            )
        )

        self.assertTrue(any('Transcode 720p' in s.description for s in streams))


class PlaybackPriorityTests(TestCase):
    def test_resolution_alias_ranks_uhd_above_hd_without_height(self):
        uhd = (
            0,
            {
                'videoResolution': '2160p',
                'videoCodec': 'h264',
                'container': 'mp4',
                'bitrate': 15_000,
                'Part': [{'Stream': []}],
            },
        )
        hd = (
            1,
            {
                'videoResolution': '1080p',
                'videoCodec': 'h264',
                'container': 'mp4',
                'bitrate': 5_000,
                'Part': [{'Stream': []}],
            },
        )

        self.assertLess(_playback_priority(uhd), _playback_priority(hd))

    def test_resolution_label_accepts_numeric_string_height(self):
        self.assertEqual(_resolution_label({'height': '1080.0'}), '1080p')
        self.assertEqual(_resolution_label({'height': '2160.5'}), '4K')


class GenreTagTests(TestCase):
    def test_genre_entries_without_tag_are_skipped(self):
        item = media(Genre=[{'tag': 'Drama'}, {'id': 2}, 'Comedy'])
        config = configuration()

        self.assertEqual(
            item.to_stremio_meta_review(config).genres,
            ['Drama', 'Comedy'],
        )
        self.assertEqual(item.to_stremio_meta(config).genres, ['Drama', 'Comedy'])


class PlexUrlTests(TestCase):
    def test_path_without_leading_slash_is_not_mangled(self):
        self.assertEqual(
            _plex_url(configuration(), 'library/metadata/1/thumb'),
            'https://primary.plex.direct:32400/library/metadata/1/thumb'
            '?X-Plex-Token=secret',
        )
