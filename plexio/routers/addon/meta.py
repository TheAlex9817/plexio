from typing import Annotated

from aiohttp import ClientSession
from fastapi import Depends, HTTPException, status

from plexio.dependencies import get_addon_configuration, get_http_client
from plexio.models import PLEX_TO_STREMIO_MEDIA_TYPE
from plexio.models.addon import AddonConfiguration
from plexio.models.stremio import StremioMediaType, StremioMetaResponse
from plexio.models.utils import (
    is_rating_key_plexio_id,
    plexio_id_to_guid,
    plexio_id_to_rating_key,
)
from plexio.plex.media_server_api import (
    get_all_episodes,
    get_media,
    get_media_by_rating_key,
)
from plexio.routers.addon.common import make_router

router = make_router()


@router.get(
    '/{session_id}/meta/{stremio_type}/{plex_id:path}.json',
    response_model_exclude_none=True,
)
@router.get(
    '/{installation_id}/{base64_cfg}/meta/{stremio_type}/{plex_id:path}.json',
    response_model_exclude_none=True,
)
async def get_meta(
    http: Annotated[ClientSession, Depends(get_http_client)],
    configuration: Annotated[AddonConfiguration, Depends(get_addon_configuration)],
    stremio_type: StremioMediaType,
    plex_id: str,
) -> StremioMetaResponse:
    if not plex_id.startswith('plexio:'):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)

    if is_rating_key_plexio_id(plex_id):
        rating_key = plexio_id_to_rating_key(plex_id)
        if ':' in rating_key:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
        media = await get_media_by_rating_key(
            client=http,
            url=configuration.discovery_url,
            token=configuration.access_token,
            rating_key=rating_key,
        )
    else:
        # Backward compatibility for previously generated plexio:<base64-guid>
        # links.
        try:
            guid = plexio_id_to_guid(plex_id)
        except ValueError:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND) from None
        media = await get_media(
            client=http,
            url=configuration.discovery_url,
            token=configuration.access_token,
            guid=guid,
            get_only_first=True,
        )
    if not media:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
    media = media[0]
    # The requested type is part of the resource id; answering with another
    # type hands Stremio a meta it will render against the wrong shape.
    if PLEX_TO_STREMIO_MEDIA_TYPE.get(media.type) != stremio_type:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)

    meta = media.to_stremio_meta(configuration)

    if stremio_type == StremioMediaType.series and media.key:
        episodes = await get_all_episodes(
            client=http,
            url=configuration.discovery_url,
            token=configuration.access_token,
            key=media.key,
        )
        meta.videos = [e.to_stremio_video_meta(configuration) for e in episodes]
    return StremioMetaResponse(meta=meta)
