from datetime import datetime
from types import SimpleNamespace
from unittest import TestCase
from yarl import URL

from plexio.models.plex import PlexMediaMeta, PlexMediaType
from plexio.models.plex import _resolution_label, _size_label, _codec_label, _playback_priority


class TestPlexDeep(TestCase):
    def test_resolution_label_known_aliases(self):
        self.assertEqual(_resolution_label({'videoResolution': '4k'}), '4K')
        self.assertEqual(_resolution_label({'videoResolution': '2160p'}), '4K')
        self.assertEqual(_resolution_label({'videoResolution': 'sd'}), 'SD')

    def test_resolution_label_digit_and_suffix(self):
        self.assertEqual(_resolution_label({'videoResolution': '1080'}), '1080p')
        self.assertEqual(_resolution_label({'videoResolution': '1080p'}), '1080p')

    def test_resolution_label_from_height(self):
        self.assertEqual(_resolution_label({'videoResolution': '', 'height': 2160}), '4K')
        self.assertEqual(_resolution_label({'videoResolution': '', 'height': 1080}), '1080p')
        self.assertIsNone(_resolution_label({'videoResolution': '', 'height': 0}))

    def test_size_label(self):
        self.assertIsNone(_size_label(0))
        self.assertEqual(_size_label(512), '512 B')
        self.assertEqual(_size_label(1024), '1.0 KB')

    def test_codec_label(self):
        self.assertEqual(_codec_label('h264', {'h264': 'H.264'}), 'H.264')
        self.assertIsNone(_codec_label(None, {}))
        self.assertIsNone(_codec_label('   ', {}))
        self.assertEqual(_codec_label('unknown', {}), 'UNKNOWN')

    def test_external_subtitles_skips_none_key(self):
        from plexio.models.plex import _external_subtitles
        from yarl import URL
        streams = [{'id': 1, 'displayTitle': 'en', 'key': None}]
        result = _external_subtitles(streams, URL('https://x'), 'tok')
        self.assertEqual(result, [])

    def test_episode_meta_to_stremio_video_meta_handles_bad_added_at(self):
        from plexio.models.plex import PlexEpisodeMeta
        from types import SimpleNamespace
        from yarl import URL
        m = PlexEpisodeMeta(guid='g', title='t', index=1, parent_index=1, addedAt=10**12)
        cfg = SimpleNamespace(streaming_url=URL('https://x'), access_token='t')
        meta = m.to_stremio_video_meta(cfg)
        self.assertIsInstance(meta.released, str)

    def test_playback_priority_returns_tuple(self):
        indexed = (0, {'Part': [{'size': 100, 'Stream': []}], 'videoCodec': 'h264'})
        result = _playback_priority(indexed)
        self.assertIsInstance(result, tuple)
        self.assertEqual(len(result), 6)

    def test_get_year_handles_out_of_range_added_at(self):
        m = PlexMediaMeta(guid='g', type=PlexMediaType.movie, title='t', addedAt=10**12)
        # Must not raise; should fall back gracefully.
        result = m.get_year()
        self.assertIsInstance(result, str)
        self.assertTrue(result.isdigit())

    def test_to_stremio_meta_review_release_info_no_none(self):
        m = PlexMediaMeta(guid='g', type=PlexMediaType.movie, title='t', year=None, addedAt=10**9)
        meta = m.to_stremio_meta_review(SimpleNamespace(streaming_url=URL('https://x'), access_token='t'))
        self.assertNotEqual(meta.release_info, 'None')
        self.assertTrue(meta.release_info is None or meta.release_info.isdigit() or meta.release_info == '')
