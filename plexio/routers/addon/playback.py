from typing import Annotated

import logging

from aiohttp import ClientSession
from fastapi import Depends, HTTPException, Request, status

from plexio.dependencies import get_addon_configuration, get_http_client
from plexio.models.addon import AddonConfiguration
from plexio.plex.playback import proxy_playback, start_keepalive
from plexio.routers.addon.common import (
    make_router,
    _decode_part_key,
    _uses_playback_keepalive,
    _uses_playback_proxy,
)

router = make_router()

logger = logging.getLogger(__name__)


@router.api_route(
    '/{session_id}/play/{rating_key}/{duration}/{part_b64}',
    methods=['GET', 'HEAD'],
)
@router.api_route(
    '/{installation_id}/{base64_cfg}/play/{rating_key}/{duration}/{part_b64}',
    methods=['GET', 'HEAD'],
)
async def get_play(
    request: Request,
    http: Annotated[ClientSession, Depends(get_http_client)],
    configuration: Annotated[AddonConfiguration, Depends(get_addon_configuration)],
    rating_key: str,
    duration: int,
    part_b64: str,
    session_id: str | None = None,
    installation_id: str | None = None,
):
    if configuration is None or not _uses_playback_proxy(configuration):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
    return await proxy_playback(
        request,
        client=http,
        configuration=configuration,
        rating_key=rating_key,
        duration_ms=duration,
        part_key=_decode_part_key(part_b64),
        identifier=session_id or installation_id or 'plexio',
    )


@router.api_route(
    '/{session_id}/keepalive/{rating_key}/{duration}/{part_b64}',
    methods=['GET', 'HEAD'],
)
@router.api_route(
    '/{installation_id}/{base64_cfg}/keepalive/{rating_key}/{duration}/{part_b64}',
    methods=['GET', 'HEAD'],
)
async def get_keepalive(
    request: Request,
    http: Annotated[ClientSession, Depends(get_http_client)],
    configuration: Annotated[AddonConfiguration, Depends(get_addon_configuration)],
    rating_key: str,
    duration: int,
    part_b64: str,
    session_id: str | None = None,
    installation_id: str | None = None,
):
    if configuration is None or not _uses_playback_keepalive(configuration):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
    logger.warning(
        'keepalive request: %s ua=%r range=%r client=%s',
        request.method,
        request.headers.get('user-agent'),
        request.headers.get('range'),
        request.client.host if request.client else None,
    )
    return start_keepalive(
        client=http,
        configuration=configuration,
        rating_key=rating_key,
        duration_ms=duration,
        part_key=_decode_part_key(part_b64),
        identifier=session_id or installation_id or 'plexio',
        start_reporting=request.method != 'HEAD',
    )
