"""Plex JSON shape regressions: alias mangling, coercion and None handling.

Every payload here mirrors what a real Plex Media Server returns, including its
capitalized array keys (``Media``) and the ``str``/``int`` variance of
``librarySectionID``.
"""

from types import SimpleNamespace
from unittest import TestCase

from yarl import URL

from plexio.models.addon import PlexConnectionKind
from plexio.models.plex import PlexEpisodeMeta, PlexMediaMeta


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


def movie(part_file, **overrides):
    values = {
        'guid': 'plex://movie/1',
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
                        'file': part_file,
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


class EpisodeMediaAliasTests(TestCase):
    def test_episode_media_parses_plex_capitalized_media_key(self):
        # to_camel('media') is 'media', so Plex's 'Media' was silently dropped.
        episode = PlexEpisodeMeta(
            guid='plex://episode/1',
            title='Pilot',
            index=1,
            parentIndex=1,
            Media=[{'Part': [{'key': '/library/parts/1/file.mkv'}]}],
        )

        self.assertEqual(
            episode.media,
            [{'Part': [{'key': '/library/parts/1/file.mkv'}]}],
        )

    def test_episode_without_media_still_defaults_to_empty_list(self):
        episode = PlexEpisodeMeta(guid='plex://episode/1', title='Pilot', index=1)

        self.assertEqual(episode.media, [])


class PartPathTests(TestCase):
    def test_windows_part_path_yields_basename_filename(self):
        # Plex running on Windows reports Part.file with backslashes.
        item = movie(r'C:\Users\alex\Videos\Movies\Example (2010)\Example.mkv')

        stream = item.get_stremio_streams(configuration())[0]

        self.assertEqual(stream.behavior_hints.filename, 'Example.mkv')
        self.assertEqual(stream.description.splitlines()[0], 'Example.mkv')

    def test_posix_part_path_still_yields_basename_filename(self):
        item = movie('/media/Movies/Example.mkv')

        stream = item.get_stremio_streams(configuration())[0]

        self.assertEqual(stream.behavior_hints.filename, 'Example.mkv')


class LibrarySectionIDCoercionTests(TestCase):
    def test_integer_and_string_section_ids_both_parse(self):
        base = {'guid': 'plex://movie/1', 'type': 'movie', 'title': 'Example'}

        self.assertEqual(
            PlexMediaMeta(**base, librarySectionID=1).library_sectionID,
            '1',
        )
        self.assertEqual(
            PlexMediaMeta(**base, librarySectionID='1').library_sectionID,
            '1',
        )
        self.assertIsNone(
            PlexMediaMeta(**base, librarySectionID=None).library_sectionID
        )


from types import SimpleNamespace  # noqa: E402
from unittest import TestCase  # noqa: E402

from plexio.models.plex import PlexMediaMeta, collect_subtitles  # noqa: E402


def _sub_media(streams):
    meta = PlexMediaMeta(
        guid='local://movie/1',
        type='movie',
        title='x',
        ratingKey='1',
        Media=[{'Part': [{'file': '/f.mkv', 'key': '/p/1', 'Stream': streams}]}],
    )
    return [meta]


class CollectSubtitlesShapeTests(TestCase):
    def test_null_stream_list_does_not_crash(self):
        result = collect_subtitles(_sub_media(None), URL('https://x'), 't')
        self.assertEqual(result, [])

    def test_string_stream_type_is_accepted(self):
        media = _sub_media(
            [{'streamType': '3', 'id': 1, 'displayTitle': 'en', 'key': '/s/1'}]
        )
        self.assertEqual(len(collect_subtitles(media, URL('https://x'), 't')), 1)

    def test_duplicate_subtitle_ids_are_deduped(self):
        media = _sub_media(
            [
                {'streamType': 3, 'id': 1, 'displayTitle': 'en', 'key': '/s/1'},
                {'streamType': 3, 'id': 1, 'displayTitle': 'en', 'key': '/s/1'},
            ]
        )
        self.assertEqual(len(collect_subtitles(media, URL('https://x'), 't')), 1)
