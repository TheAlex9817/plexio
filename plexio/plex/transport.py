"""One HTTP/JSON transport for every Plex call.

Each caller used to open its own aiohttp response, set a timeout and map
ClientError/Timeout/JSON errors by hand. This centralizes the low-level work
and raises typed errors; callers keep their own user-facing mapping so the
public messages and status codes do not change.
"""

import json

import aiohttp
from aiohttp import ClientSession
from yarl import URL


class PlexTransportError(Exception):
    """Base for low-level Plex transport failures."""


class PlexUnauthorizedError(PlexTransportError):
    """Plex answered 401/403 for the supplied credentials."""


class PlexTimeoutError(PlexTransportError):
    pass


class PlexConnectionError(PlexTransportError):
    """The original aiohttp error is kept as ``__cause__``."""


class PlexStatusError(PlexTransportError):
    def __init__(self, status: int) -> None:
        super().__init__(status)
        self.status = status


class PlexDecodeError(PlexTransportError):
    def __init__(self, payload: bytes = b'') -> None:
        super().__init__('invalid JSON')
        self.payload = payload


async def _request(
    client: ClientSession,
    method: str,
    url: str | URL,
    *,
    headers: dict | None = None,
    params: dict | None = None,
    timeout: float | None = None,
    allow_redirects: bool = True,
) -> tuple[int, bytes]:
    kwargs = {'allow_redirects': allow_redirects}
    # aiohttp reads an explicit timeout=None as "no timeout", which would
    # override the session default; leave it out so the default applies.
    if timeout is not None:
        kwargs['timeout'] = timeout
    if headers is not None:
        kwargs['headers'] = headers
    if params is not None:
        kwargs['params'] = params
    try:
        async with client.request(method, url, **kwargs) as response:
            return response.status, await response.read()
    except TimeoutError as exc:
        raise PlexTimeoutError from exc
    except aiohttp.ClientError as exc:
        raise PlexConnectionError from exc


async def fetch_status(
    client: ClientSession,
    method: str,
    url: str | URL,
    *,
    headers: dict | None = None,
    params: dict | None = None,
    timeout: float | None = None,
    allow_redirects: bool = True,
) -> int:
    """Return the response status without parsing the body."""
    status, _ = await _request(
        client,
        method,
        url,
        headers=headers,
        params=params,
        timeout=timeout,
        allow_redirects=allow_redirects,
    )
    return status


async def fetch_json(
    client: ClientSession,
    method: str,
    url: str | URL,
    *,
    headers: dict | None = None,
    params: dict | None = None,
    timeout: float | None = None,
    allow_redirects: bool = True,
):
    """Request JSON from Plex, raising typed transport errors.

    Any non-2xx status raises :class:`PlexStatusError` after the body is
    drained, so the connection is released. Redirects are followed by default;
    with ``allow_redirects=False`` a 3xx is an error, not a body to parse.
    """
    status, body = await _request(
        client,
        method,
        url,
        headers=headers,
        params=params,
        timeout=timeout,
        allow_redirects=allow_redirects,
    )
    if not 200 <= status < 300:
        raise PlexStatusError(status)
    try:
        # 'replace' keeps invalid bytes visible instead of deleting them,
        # which could merge or truncate data inside a JSON string.
        return json.loads(body.decode(errors='replace'))
    except json.JSONDecodeError as exc:
        raise PlexDecodeError(body) from exc
