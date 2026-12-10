from typing import Annotated

from aiohttp import ClientSession
from fastapi import Depends
from redis.asyncio.client import Redis

from plexio.dependencies import (
    get_addon_configuration,
    get_cache,
    get_http_client,
)
from plexio.models.addon import AddonConfiguration
from plexio.models.plex import collect_subtitles
from plexio.models.stremio import StremioMediaType
from plexio.routers.addon.common import make_router
from plexio.routers.addon.stream import _resolve_stream_media
from plexio.stream_cache import configuration_cache_namespace

router = make_router()


@router.get(
    '/{session_id}/subtitles/{stremio_type}/{media_id:path}.json',
    response_model_exclude_none=True,
)
@router.get(
    '/{installation_id}/{base64_cfg}/subtitles/{stremio_type}/{media_id:path}.json',
    response_model_exclude_none=True,
)
async def get_subtitles(
    http: Annotated[ClientSession, Depends(get_http_client)],
    cache: Annotated[Redis, Depends(get_cache)],
    configuration: Annotated[AddonConfiguration, Depends(get_addon_configuration)],
    stremio_type: StremioMediaType,
    media_id: str,
) -> dict:
    namespace = configuration_cache_namespace(configuration)
    media = await _resolve_stream_media(
        http=http,
        cache=cache,
        configuration=configuration,
        namespace=namespace,
        stremio_type=stremio_type,
        media_id=media_id,
    )
    # No resolvable media (or media without subtitle tracks) is an empty
    # resource, not an error: Stremio renders the player either way.
    subtitles = collect_subtitles(
        media,
        configuration.streaming_url,
        configuration.access_token,
    )
    return {'subtitles': subtitles}
