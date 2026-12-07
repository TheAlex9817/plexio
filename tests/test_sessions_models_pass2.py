import asyncio
import json
import os
import tempfile
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import patch

import aiosqlite
from cryptography.fernet import Fernet
from yarl import URL

from plexio.models.addon import (
    AddonConfiguration,
    PlexConnectionKind,
    validate_plex_url,
)
from plexio.models.stremio import (
    StremioMetaPreview,
    StremioPosterShape,
    StremioStream,
)
from plexio.sessions import (
    _CREATE_TABLE,
    SessionCapacityError,
    SessionStore,
    _config_hash,
    _init_fernet,
)

INVALID_URL_MESSAGE = 'Plex URL must be an HTTP(S) origin without credentials'

CONFIG = {
    'accessToken': 'secret',
    'discoveryUrl': 'https://discovery.plex.direct:32400',
    'streamingUrl': 'https://primary.plex.direct:32400',
    'serverName': 'Home',
    'sections': [{'key': '1', 'title': 'Movies', 'type': 'movie'}],
}


def addon_configuration(**overrides):
    values = dict(CONFIG)
    values.update(overrides)
    return values


class SessionStoreEdgeCaseTests(IsolatedAsyncioTestCase):
    async def open_store(self, max_sessions=100):
        db = await aiosqlite.connect(':memory:')
        await db.execute(_CREATE_TABLE)
        await db.commit()
        self.addAsyncCleanup(db.close)
        fernet = Fernet(Fernet.generate_key())
        return db, fernet, SessionStore(db, fernet, max_sessions=max_sessions)

    async def test_get_config_does_not_mutate_an_undecodable_row(self):
        db, fernet, store = await self.open_store()
        payload = fernet.encrypt(json.dumps({'accessToken': 'secret'}).encode()).decode()
        await db.execute(
            'INSERT INTO sessions (session_id, config_json, created_at) '
            "VALUES ('broken', ?, 'created')",
            (payload,),
        )
        await db.commit()

        self.assertIsNone(await store.get_config('broken'))

        async with db.execute(
            "SELECT config_hash, last_used_at FROM sessions WHERE session_id = 'broken'"
        ) as cur:
            self.assertEqual(await cur.fetchone(), (None, None))

    async def test_get_config_returns_none_for_a_binary_row(self):
        db, _fernet, store = await self.open_store()
        await db.execute(
            'INSERT INTO sessions (session_id, config_json, created_at) '
            "VALUES ('binary', ?, 'created')",
            (b'\x00\xffnot-json',),
        )
        await db.commit()

        self.assertIsNone(await store.get_config('binary'))

    async def test_get_config_returns_valid_config_and_marks_it_used(self):
        db, _fernet, store = await self.open_store()
        session_id = await store.create(CONFIG)

        model = await store.get_config(session_id)

        self.assertEqual(model.server_name, 'Home')
        async with db.execute(
            'SELECT last_used_at, config_hash FROM sessions WHERE session_id = ?',
            (session_id,),
        ) as cur:
            last_used_at, config_hash = await cur.fetchone()
        self.assertIsNotNone(last_used_at)
        self.assertEqual(config_hash, _config_hash(CONFIG))

    async def test_get_config_migrates_a_legacy_plaintext_row(self):
        db, fernet, store = await self.open_store()
        plain = json.dumps(CONFIG)
        await db.execute(
            'INSERT INTO sessions (session_id, config_json, created_at) '
            "VALUES ('legacy', ?, 'created')",
            (plain,),
        )
        await db.commit()

        model = await store.get_config('legacy')

        self.assertEqual(model.server_name, 'Home')
        async with db.execute(
            "SELECT config_json, config_hash FROM sessions WHERE session_id = 'legacy'"
        ) as cur:
            stored, config_hash = await cur.fetchone()
        self.assertEqual(fernet.decrypt(stored.encode()).decode(), plain)
        self.assertEqual(config_hash, _config_hash(CONFIG))

    async def test_concurrent_creates_cannot_exceed_capacity(self):
        db, fernet, first = await self.open_store(max_sessions=1)
        second = SessionStore(db, fernet, max_sessions=1)

        results = await asyncio.gather(
            first.create(CONFIG),
            second.create(addon_configuration(serverName='Other')),
            return_exceptions=True,
        )

        self.assertEqual(
            sum(isinstance(result, SessionCapacityError) for result in results),
            1,
        )
        async with db.execute('SELECT COUNT(*) FROM sessions') as cur:
            self.assertEqual((await cur.fetchone())[0], 1)

    async def test_concurrent_identical_creates_reuse_one_session(self):
        db, fernet, first = await self.open_store()
        second = SessionStore(db, fernet)

        left, right = await asyncio.gather(first.create(CONFIG), second.create(CONFIG))

        self.assertEqual(left, right)
        async with db.execute('SELECT COUNT(*) FROM sessions') as cur:
            self.assertEqual((await cur.fetchone())[0], 1)


class FernetInitializationTests(TestCase):
    def settings(self, session_db_path, key=None):
        return SimpleNamespace(
            session_encryption_key=key,
            session_db_path=session_db_path,
        )

    def test_in_memory_database_does_not_write_a_key_file(self):
        cwd = os.getcwd()
        with tempfile.TemporaryDirectory() as tmp:
            try:
                os.chdir(tmp)
                fernet = _init_fernet(self.settings(':memory:'))
                self.assertIsInstance(fernet, Fernet)
                self.assertEqual(os.listdir(tmp), [])
            finally:
                os.chdir(cwd)

    def test_bare_database_filename_keeps_the_key_next_to_it(self):
        cwd = os.getcwd()
        with tempfile.TemporaryDirectory() as tmp:
            try:
                os.chdir(tmp)
                _init_fernet(self.settings('sessions.db'))
                self.assertTrue(os.path.exists(os.path.join(tmp, 'session.key')))
            finally:
                os.chdir(cwd)

    def test_existing_key_is_never_overwritten(self):
        with tempfile.TemporaryDirectory() as tmp:
            key_path = os.path.join(tmp, 'session.key')
            original = Fernet.generate_key()
            with open(key_path, 'wb') as key_file:
                key_file.write(original)
            settings = self.settings(os.path.join(tmp, 'sessions.db'))

            # Simulate the race window: another process created the key after
            # our existence check but before we open it.
            with patch('plexio.sessions.os.path.exists', return_value=False):
                fernet = _init_fernet(settings)

            with open(key_path, 'rb') as key_file:
                self.assertEqual(key_file.read(), original)
            token = Fernet(original).encrypt(b'secret')
            self.assertEqual(fernet.decrypt(token), b'secret')


class ValidatePlexUrlEdgeCaseTests(TestCase):
    def test_rejects_malformed_ipv6_and_out_of_range_ports_with_documented_error(self):
        for value in ('http://[::1', 'http://[::1]x', 'http://host:65536', 'http://host:-1'):
            with self.subTest(value=value), self.assertRaises(ValueError) as raised:
                validate_plex_url(value)
            self.assertEqual(str(raised.exception), INVALID_URL_MESSAGE)

    def test_rejects_percent_encoded_hosts(self):
        for value in ('http://%zz/', 'http://ho%00st', 'http://host%20x'):
            with self.subTest(value=value), self.assertRaises(ValueError) as raised:
                validate_plex_url(value)
            self.assertEqual(str(raised.exception), INVALID_URL_MESSAGE)

    def test_still_accepts_an_origin_with_a_base_path(self):
        url = validate_plex_url('https://host:32400/plex')

        self.assertEqual(str(url), 'https://host:32400/plex')


class DirectPlayConnectionTests(TestCase):
    def test_without_fallbacks_only_the_primary_connection_is_returned(self):
        model = AddonConfiguration(
            **addon_configuration(
                streamingConnections=[
                    {'url': 'https://relay.plex.direct:443', 'kind': 'relay'},
                ],
            )
        )

        self.assertEqual(
            model.direct_play_connections,
            [(URL('https://primary.plex.direct:32400'), PlexConnectionKind.remote)],
        )


class StremioFieldNameTests(TestCase):
    def test_stream_accepts_python_field_names(self):
        stream = StremioStream(
            name='Plex',
            description='Direct play',
            url='https://example.test/stream',
            behavior_hints={'filename': 'movie.mkv'},
        )

        self.assertEqual(stream.behavior_hints.filename, 'movie.mkv')

    def test_meta_preview_accepts_python_field_names(self):
        meta = StremioMetaPreview(
            id='tt1',
            type='movie',
            name='Example',
            poster_shape='square',
            release_info='2020',
            imdb_rating=7.5,
        )

        self.assertEqual(meta.poster_shape, StremioPosterShape.square)
        self.assertEqual(meta.release_info, '2020')
        self.assertEqual(meta.imdb_rating, 7.5)

    def test_serialization_keeps_the_camel_case_aliases(self):
        meta = StremioMetaPreview(
            id='tt1',
            type='movie',
            name='Example',
            poster_shape='square',
            release_info='2020',
        )

        dumped = meta.model_dump(mode='json', by_alias=True, exclude_none=True)

        self.assertEqual(dumped['posterShape'], 'square')
        self.assertEqual(dumped['releaseInfo'], '2020')
        self.assertNotIn('poster_shape', dumped)
