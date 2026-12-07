import re
from typing import Annotated

from aiohttp import ClientSession
from fastapi import (
    APIRouter,
    Depends,
    Header,
    HTTPException,
    Path,
    Query,
    Request,
    status,
)
from yarl import URL

from plexio.dependencies import get_http_client
from plexio.plex.plex_tv import (
    fetch_plex_resources,
    plex_request as _plex_request,
)
from plexio.settings import settings

router = APIRouter(prefix='/api/v1')

# Hosts safe for an Origin header: punycode IDNs and IPv6 literals included.
_HOST_RE = re.compile(r'[A-Za-z0-9._~:-]+')

ClientIdentifier = Annotated[
    str,
    Header(alias='X-Plex-Client-Identifier', min_length=1, max_length=255),
]


def _first_header_value(value: str | None) -> str:
    """Return the first non-empty element of a comma-separated header."""
    parts = (value or '').split(',')
    return next((part.strip() for part in parts if part.strip()), '')


def _request_origin(request: Request) -> str:
    """Return the public browser origin Plex should bind to a new PIN."""
    headers = request.headers
    candidates = [headers.get('origin'), headers.get('referer'), settings.base_url]
    if settings.trust_proxy_headers:
        proto = _first_header_value(headers.get('x-forwarded-proto'))
        host = _first_header_value(headers.get('x-forwarded-host'))
        if proto or host:
            candidates.append(
                f'{proto or request.url.scheme}://'
                f'{host or request.url.raw_authority}'
            )
    candidates.append(str(request.url))

    for candidate in candidates:
        try:
            origin = URL(candidate).origin()
        except (TypeError, ValueError):
            continue
        raw_host = origin.raw_host or ''
        if origin.scheme in {'http', 'https'} and _HOST_RE.fullmatch(raw_host):
            return str(origin)

    raise HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail='Unable to determine a valid public origin',
    )


@router.post('/plex-pin')
async def create_plex_pin(
    request: Request,
    http: Annotated[ClientSession, Depends(get_http_client)],
    client_identifier: ClientIdentifier,
):
    return await _plex_request(
        http,
        'POST',
        '/pins',
        headers={
            'X-Plex-Client-Identifier': client_identifier,
            # Plex validates the Auth App forwardUrl hostname against the
            # origin recorded when the PIN is created.
            'Origin': _request_origin(request),
        },
        params={'strong': 'true'},
    )


@router.get('/plex-token/{pin_id}')
async def get_plex_token(
    http: Annotated[ClientSession, Depends(get_http_client)],
    pin_id: Annotated[int, Path(gt=0)],
    client_identifier: ClientIdentifier,
    code: str = Query(..., min_length=1, max_length=255),
):
    return await _plex_request(
        http,
        'GET',
        f'/pins/{pin_id}',
        headers={'X-Plex-Client-Identifier': client_identifier},
        params={'code': code},
    )


@router.get('/plex-resources')
async def get_plex_resources(
    http: Annotated[ClientSession, Depends(get_http_client)],
    client_identifier: ClientIdentifier,
    token: Annotated[str, Header(alias='X-Plex-Token', min_length=1, max_length=4096)],
    include_https: int = Query(1, alias='includeHttps', ge=0, le=1),
    include_relay: int = Query(1, alias='includeRelay', ge=0, le=1),
):
    if include_https == 1 and include_relay == 1:
        return await fetch_plex_resources(http, token, client_identifier)
    return await _plex_request(
        http,
        'GET',
        '/resources',
        headers={
            'X-Plex-Client-Identifier': client_identifier,
            'X-Plex-Token': token,
        },
        params={'includeHttps': include_https, 'includeRelay': include_relay},
    )
