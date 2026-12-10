from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from yarl import URL

from plexio.models.plex import PlexMediaMeta
from plexio.models.stremio import StremioMediaType
from plexio.routers.addon.catalog import _recently_added
from plexio.routers.addon.stream import _scope_and_dedupe


def _meta(guid, section):
    return PlexMediaMeta.model_validate(
        {
            'guid': guid,
            'type': 'movie',
            'title': guid,
            'ratingKey': guid.split('/')[-1],
            'librarySectionID': section,
        }
    )


def _config(section_keys):
    return SimpleNamespace(
        discovery_url=URL('https://plex.example.test:32400'),
        access_token='secret',
        sections=[SimpleNamespace(key=k, type='movie') for k in section_keys],
        streaming_url=URL('https://plex.example.test:32400'),
    )


class ScopeDedupeTests(IsolatedAsyncioTestCase):
    def test_library_section_id_accepts_integer(self):
        # Real Plex sends librarySectionID as an int; it must not raise.
        meta = PlexMediaMeta.model_validate(
            {'guid': 'm/1', 'type': 'movie', 'title': 'x', 'librarySectionID': 1}
        )
        self.assertEqual(meta.library_sectionID, '1')

    def test_filters_unselected_sections(self):
        media = [_meta('m/1', '1'), _meta('m/2', '2')]
        result = _scope_and_dedupe(media, _config(['1']))
        self.assertEqual([m.guid for m in result], ['m/1'])

    def test_dedupes_same_title_across_sections(self):
        media = [_meta('m/1', '1'), _meta('m/1', '1')]
        result = _scope_and_dedupe(media, _config(['1']))
        self.assertEqual(len(result), 1)

    def test_keeps_items_with_unknown_section(self):
        media = [PlexMediaMeta(guid='m/9', type='movie', title='x', ratingKey='9')]
        result = _scope_and_dedupe(media, _config(['1']))
        self.assertEqual(len(result), 1)

    def test_no_configured_sections_keeps_all(self):
        media = [_meta('m/1', '1'), _meta('m/2', '2')]
        result = _scope_and_dedupe(media, _config([]))
        self.assertEqual(len(result), 2)

    @patch('plexio.routers.addon.catalog.get_section_media', new_callable=AsyncMock)
    async def test_recently_added_dedupes_across_sections(self, get_section):
        dup = _meta('m/1', '1')
        dup2 = _meta('m/1', '2')
        get_section.side_effect = [[dup], [dup2]]
        config = _config(['1', '2'])
        config.configured_collections = []

        metas = await _recently_added(object(), config, StremioMediaType.movie, 0)
        self.assertEqual(len(metas), 1)
