import base64
import json

from plexio.plex.playback import (
    b64decode_path,
    _playback_state,
    _total_and_start,
    _position_ms,
)


from unittest import TestCase


class TestPlaybackDeep(TestCase):
    def test_b64decode_roundtrip(self):
        original = '/library/parts/1/file.mkv'
        encoded = base64.urlsafe_b64encode(original.encode()).rstrip(b'=').decode()
        assert b64decode_path(encoded) == original

    def test_playback_state_progress(self):
        body = json.dumps({'MediaContainer': {'playbackState': 'playing'}}).encode()
        assert _playback_state(body) == 'playing'

    def test_playback_state_invalid(self):
        assert _playback_state(b'not json') is None
        assert _playback_state(b'{}') is None

    def test_total_and_start_content_range(self):
        resp = type('R', (), {'headers': {'Content-Range': 'bytes 0-99/200'}})()
        assert _total_and_start(resp) == (200, 0)

    def test_total_and_start_content_length(self):
        resp = type('R', (), {'headers': {'Content-Length': '50'}})()
        assert _total_and_start(resp) == (50, 0)

    def test_total_and_start_empty(self):
        resp = type('R', (), {'headers': {}})()
        assert _total_and_start(resp) == (None, 0)

    def test_position_ms_zero_duration(self):
        assert _position_ms(total=100, start=0, duration_ms=0, started_at=0, now=5) == 0

    def test_position_ms_elapsed(self):
        v = _position_ms(total=100, start=0, duration_ms=1000, started_at=0, now=0.5)
        assert 400 <= v <= 600
