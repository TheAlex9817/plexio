"""Stremio addon routes, split by resource.

The aggregate ``router`` preserves the original registration order
(manifest, catalog, meta, stream, play, keepalive) so FastAPI path matching is
unchanged. Names are re-exported here so existing imports and test patch
targets keep working.
"""

from fastapi import APIRouter

from plexio.routers.addon import (
    catalog,
    manifest,
    meta,
    playback,
    stream,
    subtitles,
)
from plexio.routers.addon.catalog import (
    _map_on_deck,
    _recently_added,
    get_catalog,
)
from plexio.routers.addon.common import (
    RECENT_SORT,
    _decode_part_key,
    _public_base_url,
    _sections_of_type,
    _uses_playback_keepalive,
    _uses_playback_proxy,
    logger,
)
from plexio.routers.addon.manifest import get_manifest
from plexio.routers.addon.meta import get_meta
from plexio.routers.addon.playback import get_keepalive, get_play
from plexio.routers.addon.stream import (
    _resolve_rating_key_stream_media,
    _resolve_stream_media,
    get_stream,
)

router = APIRouter()
for _subrouter in (
    manifest.router,
    catalog.router,
    meta.router,
    stream.router,
    subtitles.router,
    playback.router,
):
    router.include_router(_subrouter)

__all__ = [
    'router',
    'get_manifest',
    'get_catalog',
    'get_meta',
    'get_stream',
    'get_play',
    'get_keepalive',
    '_map_on_deck',
    '_recently_added',
    '_resolve_stream_media',
    '_resolve_rating_key_stream_media',
    '_public_base_url',
    '_sections_of_type',
    '_uses_playback_proxy',
    '_uses_playback_keepalive',
    '_decode_part_key',
    'RECENT_SORT',
    'logger',
]
