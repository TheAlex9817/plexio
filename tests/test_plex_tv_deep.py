from unittest import TestCase

from yarl import URL

from plexio.plex.plex_tv import is_authorized_connection


class TestPlexTvDeep(TestCase):
    def test_non_dict_resources_do_not_crash(self):
        # Plex API may return unexpected shapes; must not raise AttributeError.
        for resources in ([None], ['str'], [123], [{}]):
            with self.subTest(resources=resources):
                self.assertFalse(
                    is_authorized_connection(
                        resources,
                        server_name='srv',
                        url=URL('http://x'),
                        server_token='t',
                    )
                )

    def test_matching_server_connection(self):
        resources = [
            {
                'name': 'srv',
                'provides': 'server',
                'accessToken': 'tok',
                'connections': [{'uri': 'https://plex.example:32400'}],
            }
        ]
        self.assertTrue(
            is_authorized_connection(
                resources,
                server_name='srv',
                url=URL('https://plex.example:32400'),
                server_token='tok',
            )
        )

    def test_non_dict_connections_do_not_crash(self):
        resources = [
            {'name': 'srv', 'provides': 'server', 'connections': [None, 'x', 123]}
        ]
        self.assertFalse(
            is_authorized_connection(
                resources,
                server_name='srv',
                url=URL('http://x'),
                server_token='t',
            )
        )

    def test_token_mismatch_rejects(self):
        resources = [
            {
                'name': 'srv',
                'provides': 'server',
                'accessToken': 'other',
                'connections': [{'uri': 'https://plex.example'}],
            }
        ]
        self.assertFalse(
            is_authorized_connection(
                resources,
                server_name='srv',
                url=URL('https://plex.example'),
                server_token='tok',
            )
        )
