from aiohttp import ServerDisconnectedError
from fastapi import HTTPException
from sentry_sdk import configure_scope

from plexio.plex.transport import (
    PlexConnectionError,
    PlexDecodeError,
    PlexStatusError,
    PlexTimeoutError,
    PlexUnauthorizedError,
    fetch_json,
)
from plexio.settings import settings

__all__ = ['PlexUnauthorizedError', 'get_json']


async def get_json(client, url, params=None):
    try:
        return await fetch_json(
            client,
            'GET',
            url,
            params=params,
            timeout=settings.plex_requests_timeout,
        )
    except PlexStatusError as exc:
        # log unauthorized to sentry
        if exc.status in (401, 403):
            raise PlexUnauthorizedError from None
        raise HTTPException(
            status_code=502,
            detail='Received error from plex server',
        ) from exc
    except PlexDecodeError as exc:
        with configure_scope() as scope:
            scope.add_attachment(bytes=exc.payload, filename='attachment.txt')
        raise HTTPException(
            status_code=502,
            detail='Plex server returned an invalid response',
        ) from exc
    except PlexConnectionError as exc:
        cause = exc.__cause__
        if isinstance(cause, ServerDisconnectedError):
            raise HTTPException(
                status_code=502,
                detail='Plex server disconnected error',
            ) from cause
        raise HTTPException(
            status_code=502,
            detail='Plex server connection error',
        ) from cause
    except PlexTimeoutError as exc:
        raise HTTPException(
            status_code=504,
            detail='Plex server timeout error',
        ) from exc
