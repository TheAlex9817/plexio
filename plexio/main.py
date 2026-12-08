import os
from contextlib import asynccontextmanager
from pathlib import Path

import aiohttp
import sentry_sdk
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.trustedhost import TrustedHostMiddleware

from plexio.cache import init_cache
from plexio.plex.transport import (
    PlexDecodeError,
    PlexStatusError,
    PlexTimeoutError,
    PlexTransportError,
    PlexUnauthorizedError,
)
from plexio.routers.addon import router as addon_router
from plexio.routers.configuration import router as configuration_router
from plexio.routers.plex_proxy import router as plex_proxy_router
from plexio.security import RequestBodyLimitMiddleware, SecurityHeadersMiddleware
from plexio.sessions import init_sessions
from plexio.settings import settings
from plexio.static import SPAStaticFiles


def before_send(event, hint):
    """Drop expected upstream Plex failures so they never reach Sentry."""
    exc_info = (hint or {}).get('exc_info')
    if exc_info:
        exc_value = exc_info[1]
        if (
            isinstance(exc_value, StarletteHTTPException)
            and exc_value.status_code in (502, 504)
        ):
            return None
    return event


sentry_sdk.init(before_send=before_send)


@asynccontextmanager
async def lifespan(app: FastAPI):
    plex_client = aiohttp.ClientSession(
        headers={'accept': 'application/json'},
    )
    cache = sessions = None
    try:
        cache = init_cache(settings)
        sessions = await init_sessions(settings)

        yield {
            'plex_client': plex_client,
            'cache': cache,
            'sessions': sessions,
        }
    finally:
        # Run on partial initialization and on application errors too, not
        # only on a clean shutdown.
        await plex_client.close()
        if cache is not None:
            await cache.close()
        if sessions is not None:
            await sessions.close()


app = FastAPI(
    lifespan=lifespan,
)


def plex_error_response(exc: PlexTransportError) -> JSONResponse:
    """Map any escaping Plex transport error to a consistent HTTP response.

    Individual callers keep their own specific mappings; this is the safety
    net that stops a raw 500 when one slips through.
    """
    if isinstance(exc, PlexTimeoutError):
        status_code, detail, code = 504, 'Plex server timed out', 'plex-timeout'
    elif isinstance(exc, PlexStatusError):
        status_code, detail = 502, f'Plex server returned HTTP {exc.status}'
        code = f'plex-upstream-{exc.status}'
    elif isinstance(exc, PlexDecodeError):
        status_code, detail, code = (
            502,
            'Plex server returned an invalid response',
            'plex-bad-response',
        )
    elif isinstance(exc, PlexUnauthorizedError):
        status_code, detail, code = (
            502,
            'Plex rejected the credentials',
            'plex-auth-expired',
        )
    else:
        status_code, detail, code = (
            502,
            'Unable to reach the Plex server',
            'plex-unreachable',
        )
    return JSONResponse(
        status_code=status_code,
        content={'detail': detail, 'code': code},
        headers={'X-Plexio-Error': code},
    )


@app.exception_handler(PlexTransportError)
async def _handle_plex_error(_request, exc):
    return plex_error_response(exc)

# Starlette applies the most recently added middleware outermost. Keep the
# security headers on every response, CORS outside the middlewares that
# short-circuit so browsers can read their errors, and the host check before
# the request body is buffered.
app.add_middleware(
    RequestBodyLimitMiddleware,
    max_body_size=settings.max_request_body_size,
)
if settings.allowed_host_list:
    app.add_middleware(
        TrustedHostMiddleware,
        allowed_hosts=settings.allowed_host_list,
    )
app.add_middleware(
    CORSMiddleware,
    allow_origin_regex=settings.cors_origin_regex,
    allow_credentials=True,
    allow_methods=['*'],
    allow_headers=['*'],
)
app.add_middleware(SecurityHeadersMiddleware)

app.include_router(addon_router)
app.include_router(configuration_router)
app.include_router(plex_proxy_router)


def _frontend_directory() -> Path:
    # An empty variable must not resolve to the current directory, which
    # would mount the whole working tree at '/'.
    configured = os.getenv('PLEXIO_FRONTEND_DIR')
    return Path(configured) if configured else Path('frontend/dist')


frontend_dir = _frontend_directory()
if frontend_dir.is_dir():
    app.mount('/', SPAStaticFiles(directory=frontend_dir, html=True), name='frontend')
