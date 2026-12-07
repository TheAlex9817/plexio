import json
from unittest import TestCase

from pydantic import ValidationError
from yarl import URL

from plexio.models.addon import (
    AddonConfiguration,
    PlexConnectionKind,
    PlexStreamingConnection,
    validate_plex_url,
)

INVALID_URL_MESSAGE = 'Plex URL must be an HTTP(S) origin without credentials'


def configuration(**overrides):
    values = {
        'accessToken': 'secret',
        'discoveryUrl': 'https://discovery.plex.direct:32400',
        'streamingUrl': 'https://primary.plex.direct:32400',
        'serverName': 'Home',
        'sections': [{'key': '1', 'title': 'Movies', 'type': 'movie'}],
    }
    values.update(overrides)
    return values


class ValidatePlexUrlTests(TestCase):
    def test_rejects_whitespace_and_control_characters_in_host(self):
        for value in ('http://h ost:32400', 'http://host\x00:32400'):
            with self.subTest(value=value):
                with self.assertRaises(ValueError) as raised:
                    validate_plex_url(value)
                self.assertEqual(str(raised.exception), INVALID_URL_MESSAGE)

    def test_rejects_port_zero(self):
        with self.assertRaises(ValueError) as raised:
            validate_plex_url('http://host:0')
        self.assertEqual(str(raised.exception), INVALID_URL_MESSAGE)

    def test_reports_malformed_idna_host_with_the_documented_error(self):
        with self.assertRaises(ValueError) as raised:
            validate_plex_url('http://xn--')
        self.assertEqual(str(raised.exception), INVALID_URL_MESSAGE)

    def test_accepts_valid_origins(self):
        for value in (
            'https://192.168.1.2:32400',
            'http://[::1]:32400',
            'https://example.plex.direct',
            'https://\u00e9.example',
        ):
            with self.subTest(value=value):
                self.assertIsInstance(validate_plex_url(value), URL)


class PlexStreamingConnectionTests(TestCase):
    def test_url_uses_the_same_validation(self):
        for value in ('http://h ost', 'http://host:0', 'ftp://host'):
            with self.subTest(value=value), self.assertRaises(ValidationError):
                PlexStreamingConnection(url=value)

    def test_valid_connection_defaults_to_remote(self):
        connection = PlexStreamingConnection(url='https://relay.plex.direct:443')
        self.assertEqual(connection.kind, PlexConnectionKind.remote)
        self.assertEqual(connection.url, URL('https://relay.plex.direct:443'))


class AddonConfigurationStorageTests(TestCase):
    def test_to_storage_dict_normalizes_origins_and_connections(self):
        model = AddonConfiguration(
            **configuration(
                discoveryUrl='https://discovery.plex.direct:32400/',
                streamingUrl='https://primary.plex.direct:32400/',
                streamingConnections=[
                    {'url': 'https://relay.plex.direct:443/', 'kind': 'relay'},
                ],
            )
        )

        stored = model.to_storage_dict()

        self.assertEqual(
            stored['discoveryUrl'],
            'https://discovery.plex.direct:32400',
        )
        self.assertEqual(
            stored['streamingUrl'],
            'https://primary.plex.direct:32400',
        )
        self.assertEqual(
            stored['streamingConnections'],
            [{'url': 'https://relay.plex.direct', 'kind': 'relay'}],
        )

    def test_to_storage_dict_round_trips_significant_trailing_slashes(self):
        model = AddonConfiguration(
            **configuration(streamingUrl='https://primary.plex.direct//'),
        )

        restored = AddonConfiguration(
            **json.loads(json.dumps(model.to_storage_dict())),
        )

        self.assertEqual(restored.streaming_url, model.streaming_url)

    def test_configured_collections_respects_the_opt_in(self):
        collections = [
            {
                'ratingKey': '42',
                'sectionKey': '1',
                'title': 'Favourites',
                'type': 'movie',
            }
        ]
        enabled = AddonConfiguration(
            **configuration(includeCollections=True, collections=collections),
        )
        disabled = AddonConfiguration(
            **configuration(includeCollections=False, collections=collections),
        )

        self.assertEqual(
            [collection.catalog_id for collection in enabled.configured_collections],
            ['plexio-collection-1-42'],
        )
        self.assertEqual(disabled.configured_collections, [])

    def test_collection_must_match_configured_section_and_be_unique(self):
        wrong_section = [
            {
                'ratingKey': '42',
                'sectionKey': '2',
                'title': 'Wrong section',
                'type': 'movie',
            }
        ]
        duplicate = [
            {
                'ratingKey': '42',
                'sectionKey': '1',
                'title': 'Favourites',
                'type': 'movie',
            }
        ] * 2

        for collections in (wrong_section, duplicate):
            with self.subTest(collections=collections), self.assertRaises(
                ValidationError,
            ):
                AddonConfiguration(
                    **configuration(collections=collections),
                )


class DirectPlayConnectionTests(TestCase):
    def test_deduplicates_equivalent_origins_first_seen_wins(self):
        model = AddonConfiguration(
            **configuration(
                streamingUrl='https://primary.plex.direct:32400',
                streamingConnectionKind='remote',
                includeConnectionFallbacks=True,
                streamingConnections=[
                    {'url': 'https://primary.plex.direct:32400/', 'kind': 'relay'},
                    {'url': 'https://relay.plex.direct:443', 'kind': 'relay'},
                ],
            )
        )

        self.assertEqual(
            model.direct_play_connections,
            [
                (
                    URL('https://primary.plex.direct:32400'),
                    PlexConnectionKind.remote,
                ),
                (URL('https://relay.plex.direct'), PlexConnectionKind.relay),
            ],
        )

    def test_deduplicates_base_urls_with_equivalent_join_paths(self):
        model = AddonConfiguration(
            **configuration(
                streamingUrl='https://primary.plex.direct/plex',
                includeConnectionFallbacks=True,
                streamingConnections=[
                    {'url': 'https://primary.plex.direct/plex/', 'kind': 'relay'},
                ],
            )
        )

        self.assertEqual(len(model.direct_play_connections), 1)

    def test_preserves_significant_repeated_trailing_slashes(self):
        model = AddonConfiguration(
            **configuration(
                streamingUrl='https://primary.plex.direct//',
                includeConnectionFallbacks=True,
                streamingConnections=[
                    {'url': 'https://primary.plex.direct', 'kind': 'relay'},
                ],
            )
        )

        connections = model.direct_play_connections

        self.assertEqual(len(connections), 2)
        self.assertEqual(
            [str(url / 'library/parts/1') for url, _ in connections],
            [
                'https://primary.plex.direct//library/parts/1',
                'https://primary.plex.direct/library/parts/1',
            ],
        )
