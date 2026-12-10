"""Shared helpers for the addon router package."""

import logging

from fastapi import APIRouter, Depends, HTTPException, Request, status
from yarl import URL

from plexio.dependencies import set_sentry_user
from plexio.models import PLEX_TO_STREMIO_MEDIA_TYPE
from plexio.models.addon import AddonConfiguration
from plexio.plex.playback import b64decode_path
from plexio.settings import settings

logger = logging.getLogger(__name__)

RECENT_SORT = 'Date Added (desc)'


def make_router() -> APIRouter:
    """Sub-router carrying the addon-wide dependencies.

    Dependencies must be attached where routes are defined: in this FastAPI
    build they do not propagate through nested ``include_router`` calls.
    """
    return APIRouter(dependencies=[Depends(set_sentry_user)])


def _public_base_url(request: Request) -> str:
    """Resolve the externally reachable base URL for playback proxy links."""
    if settings.base_url:
        candidate = settings.base_url
    else:
        headers = request.headers if settings.trust_proxy_headers else {}
        scheme = (
            headers.get('x-forwarded-proto') or request.url.scheme
        ).split(',', 1)[0].strip()
        # raw_authority keeps IPv6 brackets and drops default ports.
        host = (
            headers.get('x-forwarded-host') or request.url.raw_authority
        ).split(',', 1)[0].strip()
        candidate = f'{scheme}://{host}'

    try:
        public_url = URL(candidate)
    except (TypeError, ValueError):
        public_url = URL()
    if (
        public_url.scheme not in {'http', 'https'}
        or not public_url.host
        or public_url.user is not None
        or public_url.query_string
        or public_url.fragment
    ):
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail='Unable to determine the public Plexio URL',
        )
    return str(public_url).rstrip('/')


def _uses_playback_proxy(configuration: AddonConfiguration) -> bool:
    return (
        configuration.report_playback
        and configuration.proxy_streams
        and not settings.disable_stream_proxy
    )


def _uses_playback_keepalive(configuration: AddonConfiguration) -> bool:
    """Report playback to Plex without moving any media through Plexio.

    Plex reaps a session it never sees as playing, so a plain Direct Play URL
    gets dropped part-way through on servers that limit paused sessions. This
    mode keeps the timeline going while the player talks to Plex directly.

    ``disable_stream_proxy`` deliberately does not apply here: it bans media
    through the playback proxy, and keepalive moves none. Operators set it to
    save bandwidth, which must not also delete playback reporting.
    """
    return configuration.report_playback and not configuration.proxy_streams


def _sections_of_type(configuration, stremio_type):
    return [
        s
        for s in configuration.sections
        if PLEX_TO_STREMIO_MEDIA_TYPE.get(s.type) == stremio_type
    ]


def _decode_part_key(part_b64: str) -> str:
    """Decode a playback part path, rejecting anything but an absolute path."""
    try:
        part_key = b64decode_path(part_b64)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail='Invalid playback path',
        ) from exc
    if not part_key.startswith('/'):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail='Invalid playback path',
        )
    return part_key
