from typing import Any

from aiohttp import ClientSession
from fastapi import HTTPException, status
from yarl import URL

from plexio.plex.transport import (
    PlexConnectionError,
    PlexDecodeError,
    PlexStatusError,
    PlexTimeoutError,
    fetch_json,
)
from plexio.settings import settings

PLEX_API_URL = 'https://plex.tv/api/v2'
PLEX_HEADERS = {
    'Accept': 'application/json',
    'X-Plex-Product': 'Plexio',
    'X-Plex-Version': '1.0.0',
}


async def plex_request(
    http: ClientSession,
    method: str,
    path: str,
    *,
    headers: dict[str, str],
    params: dict[str, str | int] | None = None,
) -> Any:
    try:
        return await fetch_json(
            http,
            method,
            f'{PLEX_API_URL}{path}',
            headers={**PLEX_HEADERS, **headers},
            params=params,
            timeout=settings.plex_requests_timeout,
            allow_redirects=False,
        )
    except PlexStatusError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f'Plex API returned HTTP {exc.status}',
        ) from exc
    except (PlexConnectionError, PlexTimeoutError, PlexDecodeError) as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail='Unable to reach the Plex API',
        ) from exc


async def fetch_plex_resources(
    http: ClientSession,
    token: str,
    client_identifier: str,
) -> list[dict]:
    resources = await plex_request(
        http,
        'GET',
        '/resources',
        headers={
            'X-Plex-Client-Identifier': client_identifier,
            'X-Plex-Token': token,
        },
        params={'includeHttps': 1, 'includeRelay': 1},
    )
    return resources if isinstance(resources, list) else []


def is_authorized_connection(
    resources: list[dict],
    *,
    server_name: str,
    url: URL,
    server_token: str,
) -> bool:
    requested = str(url).rstrip('/')
    for resource in resources:
        if not isinstance(resource, dict):
            continue
        if resource.get('name') != server_name or 'server' not in str(
            resource.get('provides', '')
        ).split(','):
            continue
        resource_token = resource.get('accessToken')
        if resource_token and resource_token != server_token:
            continue
        for connection in resource.get('connections') or []:
            if not isinstance(connection, dict):
                continue
            try:
                candidate = URL(connection.get('uri') or '')
            except (TypeError, ValueError):
                continue
            if str(candidate).rstrip('/') == requested:
                return True
    return False
