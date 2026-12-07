"""Deep edge-case coverage for plexio.routers.configuration.

Each RED test below pins a genuine crash found while hardening the Plex
library proxy against malformed upstream payloads:

* MediaContainer.Directory / .Metadata explicitly null -> TypeError iterating.
* MediaContainer.Directory / .Metadata a non-iterable scalar -> TypeError.
* A Directory entry whose ``type`` is unhashable (list/dict) -> TypeError in
  the ``in {'movie', 'show'}`` set membership test.

The remaining tests are characterization guards for behavior that already
worked and must keep working after the shared container helper is introduced.
"""

import json
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException
from yarl import URL

from plexio.routers.configuration import (
    _get_server_json,
    get_plex_collections,
    get_plex_sections,
    health,
)


class FakeResponse:
    def __init__(self, payload=None, *, status=200, error=None):
        self.payload = payload
        self.status = status
        self.error = error

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, traceback):
        return False

    async def json(self, *, content_type=None):
        if self.error:
            raise self.error
        return self.payload

    async def read(self):
        import json as _json

        if self.error is not None:
            return b'not json'
        return _json.dumps(self.payload).encode()


class FakeClient:
    def __init__(self, response=None, error=None):
        self.response = response
        self.error = error
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        if self.error:
            raise self.error
        return self.response

    def request(self, method, url, **kwargs):
        return self.get(url, **kwargs)


AUTHORIZED_URL = URL('http://us.loclx.io:7070')


class ConfigurationDeepTests(IsolatedAsyncioTestCase):
    def _client(self, payload):
        return FakeClient(FakeResponse(payload))

    async def _sections(self, payload):
        with patch(
            'plexio.routers.configuration._authorized_server_url',
            new_callable=AsyncMock,
            return_value=AUTHORIZED_URL,
        ):
            return await get_plex_sections(
                http=self._client(payload),
                url=str(AUTHORIZED_URL),
                server_name='Home',
                token='server-token',
                account_token='account-token',
                client_identifier='client-id',
            )

    async def _collections(self, payload):
        with patch(
            'plexio.routers.configuration._authorized_server_url',
            new_callable=AsyncMock,
            return_value=AUTHORIZED_URL,
        ):
            return await get_plex_collections(
                http=self._client(payload),
                url=str(AUTHORIZED_URL),
                server_name='Home',
                section_key='1',
                token='server-token',
                account_token='account-token',
                client_identifier='client-id',
            )

    # --- RED: crashes on malformed upstream payloads -----------------------

    async def test_sections_tolerates_null_directory_container(self):
        result = await self._sections({'MediaContainer': {'Directory': None}})
        self.assertEqual(result, {'sections': []})

    async def test_collections_tolerates_null_metadata_container(self):
        result = await self._collections({'MediaContainer': {'Metadata': None}})
        self.assertEqual(result, {'collections': []})

    async def test_sections_skips_entry_with_unhashable_type(self):
        result = await self._sections(
            {
                'MediaContainer': {
                    'Directory': [
                        {'key': '1', 'title': 'Broken', 'type': ['movie']},
                        {'key': '2', 'title': 'TV', 'type': 'show'},
                    ]
                }
            }
        )
        self.assertEqual(
            result,
            {'sections': [{'key': '2', 'title': 'TV', 'type': 'show'}]},
        )

    # --- RED: non-list container values -----------------------------------

    async def test_sections_tolerates_non_list_directory(self):
        for directory in ({'key': '1', 'title': 'M', 'type': 'movie'}, 'abc', 7):
            with self.subTest(directory=directory):
                result = await self._sections(
                    {'MediaContainer': {'Directory': directory}}
                )
                self.assertEqual(result, {'sections': []})

    async def test_collections_tolerates_non_list_metadata(self):
        for metadata in ({'ratingKey': '1', 'title': 'C'}, 'abc', 7):
            with self.subTest(metadata=metadata):
                result = await self._collections(
                    {'MediaContainer': {'Metadata': metadata}}
                )
                self.assertEqual(result, {'collections': []})

    # --- PRESERVE: non-dict MediaContainer already degrades gracefully ----

    async def test_sections_and_collections_tolerate_non_dict_container(self):
        for container in (None, 'str', [{'Directory': []}]):
            with self.subTest(container=container):
                payload = {'MediaContainer': container}
                self.assertEqual(await self._sections(payload), {'sections': []})
                self.assertEqual(
                    await self._collections(payload), {'collections': []}
                )

    # --- PRESERVE: _get_server_json status mapping ------------------------

    async def test_server_json_maps_rejected_credentials_to_bad_gateway(self):
        for status in (401, 403):
            with self.subTest(status=status):
                with self.assertRaises(HTTPException) as raised:
                    await _get_server_json(
                        http=FakeClient(FakeResponse({}, status=status)),
                        url=URL('https://plex.example.test/library/sections'),
                        server_token='secret',
                    )
                self.assertEqual(raised.exception.status_code, 502)
                self.assertNotIn('secret', raised.exception.detail)

    async def test_server_json_rejects_invalid_json(self):
        with self.assertRaises(HTTPException) as raised:
            await _get_server_json(
                http=FakeClient(
                    FakeResponse(error=json.JSONDecodeError('x', '', 0))
                ),
                url=URL('https://plex.example.test/library/sections'),
                server_token='secret',
            )
        self.assertEqual(raised.exception.status_code, 502)

    async def test_server_json_rejects_non_object_payload(self):
        with self.assertRaises(HTTPException) as raised:
            await _get_server_json(
                http=FakeClient(FakeResponse([1, 2, 3])),
                url=URL('https://plex.example.test/library/sections'),
                server_token='secret',
            )
        self.assertEqual(raised.exception.status_code, 502)

    # --- PRESERVE: health liveness ----------------------------------------

    async def test_health_reports_unreachable_session_store(self):
        class BrokenStore:
            async def ping(self):
                raise RuntimeError('down')

        request = SimpleNamespace(state=SimpleNamespace(sessions=BrokenStore()))
        with self.assertRaises(HTTPException) as raised:
            await health(request)
        self.assertEqual(raised.exception.status_code, 503)

    async def test_health_without_session_store_is_ok(self):
        request = SimpleNamespace(state=SimpleNamespace(sessions=None))
        result = await health(request)
        self.assertEqual(result['status'], 'ok')
        self.assertEqual(result['sessions'], {'enabled': False})
