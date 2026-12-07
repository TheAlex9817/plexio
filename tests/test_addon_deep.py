import asyncio
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch, AsyncMock

from plexio.models.stremio import StremioMediaType
from plexio.routers.addon import _map_on_deck


class TestAddonDeep(IsolatedAsyncioTestCase):
    async def test_sections_of_type_filters(self):
        from plexio.routers.addon import _sections_of_type
        sections = [
            SimpleNamespace(key='1', type='movie'),
            SimpleNamespace(key='2', type='show'),
        ]
        cfg = SimpleNamespace(sections=sections)
        result = _sections_of_type(cfg, StremioMediaType.movie)
        self.assertEqual([s.key for s in result], ['1'])

    async def test_sections_of_type_empty(self):
        from plexio.routers.addon import _sections_of_type
        cfg = SimpleNamespace(sections=[])
        self.assertEqual(_sections_of_type(cfg, StremioMediaType.movie), [])

    async def test_map_on_deck_fetches_shows_concurrently(self):
        active = 0
        maximum_active = 0

        async def fake_get_media(*, client, url, token, guid, get_only_first=False):
            nonlocal active, maximum_active
            active += 1
            maximum_active = max(maximum_active, active)
            await asyncio.sleep(0)
            active -= 1
            return [SimpleNamespace(
                to_stremio_meta_review=lambda cfg: SimpleNamespace(name=guid),
            )]

        items = [
            {'librarySectionID': '1', 'type': 'episode', 'grandparentGuid': f'plex://show/{i}'}
            for i in range(3)
        ]
        configuration = SimpleNamespace(
            sections=[],
            discovery_url='https://plex.example',
            access_token='tok',
        )
        with patch('plexio.routers.addon.catalog.get_media', side_effect=fake_get_media):
            result = await _map_on_deck(
                http=object(),
                items=items,
                configuration=configuration,
                stremio_type=StremioMediaType.series,
            )
        self.assertEqual(maximum_active, 3)
        self.assertEqual(len(result), 3)
