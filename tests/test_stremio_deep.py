from unittest import TestCase

from plexio.models.stremio import (
    StremioCatalogManifest,
    StremioManifest,
    StremioMediaType,
    StremioMeta,
    StremioMetaLinkCategory,
    StremioMetaPreview,
    StremioPosterShape,
    StremioStream,
    StremioVideoMeta,
)


class StremioStreamAliasTests(TestCase):
    def test_stream_validation_keeps_canonical_torrent_fields(self):
        stream = StremioStream.model_validate(
            {
                'name': 'Torrent',
                'description': '1080p',
                'infoHash': 'abc123',
                'fileIdx': 0,
            }
        )

        self.assertEqual(stream.infoHash, 'abc123')
        self.assertEqual(stream.fileIdx, 0)

    def test_stream_serialization_uses_canonical_torrent_field_names(self):
        stream = StremioStream.model_validate(
            {
                'name': 'YouTube',
                'description': 'Trailer',
                'ytId': 'dQw4w9WgXcQ',
            }
        )

        self.assertEqual(
            stream.model_dump(by_alias=True, exclude_none=True),
            {'name': 'YouTube', 'description': 'Trailer', 'ytId': 'dQw4w9WgXcQ'},
        )


class StremioPreservedBehaviorTests(TestCase):
    def test_stream_keeps_existing_camel_case_aliases(self):
        stream = StremioStream(
            name='Plex',
            description='Direct play',
            url='https://example.test/stream',
            externalUrl='https://example.test/external',
            behaviorHints={'bingeGroup': '1080p', 'filename': 'movie.mkv'},
        )

        dumped = stream.model_dump(by_alias=True, exclude_none=True)

        self.assertEqual(dumped['url'], 'https://example.test/stream')
        self.assertEqual(dumped['externalUrl'], 'https://example.test/external')
        self.assertEqual(dumped['behaviorHints']['bingeGroup'], '1080p')
        self.assertEqual(dumped['behaviorHints']['filename'], 'movie.mkv')
        self.assertNotIn('ytid', dumped)
        self.assertNotIn('infohash', dumped)
        self.assertNotIn('fileidx', dumped)

    def test_manifest_alias_names_are_unchanged(self):
        manifest = StremioManifest(
            id='com.stremio.plexio',
            version='1.0.0',
            description='Play from Plex',
            name='Plexio',
            resources=['stream', {'name': 'meta', 'idPrefixes': ['plexio']}],
            types=[StremioMediaType.movie],
            catalogs=[],
            idPrefixes=['tt', 'plexio'],
            behaviorHints={'configurable': True},
        )

        dumped = manifest.model_dump(by_alias=True, exclude_none=True)

        self.assertEqual(
            set(dumped),
            {
                'id',
                'version',
                'description',
                'name',
                'resources',
                'types',
                'catalogs',
                'idPrefixes',
                'behaviorHints',
            },
        )

    def test_meta_preview_alias_names_are_unchanged(self):
        meta = StremioMetaPreview(
            id='tt1',
            type='movie',
            name='Example',
            posterShape='square',
            releaseInfo='2020',
            imdbRating=7.5,
        )

        dumped = meta.model_dump(mode='json', by_alias=True, exclude_none=True)

        self.assertEqual(dumped['posterShape'], 'square')
        self.assertEqual(dumped['releaseInfo'], '2020')
        self.assertEqual(dumped['imdbRating'], 7.5)

    def test_catalog_manifest_accepts_protocol_keys(self):
        catalog = StremioCatalogManifest.model_validate(
            {
                'id': 'plexio-recent',
                'name': 'Recently Added',
                'type': 'movie',
                'extra': [{'name': 'skip', 'isRequired': False}],
            }
        )

        self.assertEqual(catalog.type, StremioMediaType.movie)
        self.assertEqual(catalog.extra, [{'name': 'skip', 'isRequired': False}])

    def test_video_meta_accepts_canonical_trailer_objects(self):
        video = StremioVideoMeta.model_validate(
            {
                'id': 'v1',
                'title': 'Episode',
                'released': '2020-01-01T00:00:00.000Z',
                'trailers': [
                    {'source': 'https://example.test/trailer.mp4', 'type': 'Trailer'}
                ],
            }
        )

        self.assertEqual(video.trailers[0].source, 'https://example.test/trailer.mp4')
        self.assertEqual(video.trailers[0].type, 'Trailer')

    def test_list_defaults_are_not_shared_between_instances(self):
        first = StremioVideoMeta(id='1', title='First', released='r')
        second = StremioVideoMeta(id='2', title='Second', released='r')

        first.streams.append(StremioStream(name='n', description='d', url='u'))

        self.assertEqual(second.streams, [])
        self.assertIsNot(first.streams, second.streams)
        self.assertIsNot(first.trailers, second.trailers)

    def test_enum_values_keep_protocol_strings(self):
        self.assertEqual([m.value for m in StremioMediaType], ['series', 'movie'])
        self.assertEqual(
            [p.value for p in StremioPosterShape],
            ['square', 'poster', 'landscape'],
        )
        self.assertEqual(
            [c.value for c in StremioMetaLinkCategory],
            ['actor', 'director', 'writer'],
        )
        self.assertEqual(StremioMeta(id='m', type='movie', name='n').type, 'movie')
