from itertools import chain
from time import perf_counter
from typing import Annotated

from aiohttp import ClientSession
from fastapi import Depends, HTTPException, Request, Response, status
from redis.asyncio.client import Redis

from plexio.dependencies import (
    get_addon_configuration,
    get_cache,
    get_http_client,
)
from plexio.models import STREMIO_TO_PLEX_MEDIA_TYPE
from plexio.models.addon import AddonConfiguration
from plexio.models.plex import PlexMediaMeta
from plexio.models.stremio import StremioMediaType, StremioStreamsResponse
from plexio.models.utils import (
    is_rating_key_plexio_id,
    plexio_id_to_guid,
    plexio_id_to_rating_key,
)
from plexio.plex.media_server_api import (
    get_all_episodes,
    get_media,
    get_media_by_rating_key,
    stremio_to_plex_id,
)
from plexio.routers.addon.common import (
    make_router,
    _public_base_url,
    _uses_playback_keepalive,
    _uses_playback_proxy,
    logger,
)
from plexio.settings import settings
from plexio.stream_cache import (
    cache_get,
    cache_set,
    configuration_cache_namespace,
    deserialize_stream_response,
    resource_cache_key,
    serialize_stream_response,
)

router = make_router()


def _scope_and_dedupe(media, configuration):
    """Limit results to configured library sections and drop duplicates.

    A movie present in both a selected and an unselected library (for example a
    4K section the user did not pick) used to produce duplicate streams. When an
    item's section is unknown we keep it rather than guess."""
    keys = {
        str(section.key)
        for section in (getattr(configuration, 'sections', None) or [])
        if getattr(section, 'key', None)
    }
    scoped = []
    seen = set()
    for meta in media:
        if keys:
            section = str(
                getattr(meta, 'library_sectionID', None)
                or getattr(meta, 'library_section_key', None)
                or ''
            )
            if section and section not in keys:
                continue
        identity = getattr(meta, 'guid', None) or getattr(meta, 'rating_key', None)
        if identity is not None and identity in seen:
            continue
        if identity is not None:
            seen.add(identity)
        scoped.append(meta)
    return scoped


async def _resolve_rating_key_stream_media(
    *,
    http,
    cache,
    configuration,
    namespace: str,
    stremio_type: StremioMediaType,
    rating_key_value: str,
) -> list[PlexMediaMeta]:
    parts = rating_key_value.split(':')
    if len(parts) != 1 and not (
        stremio_type == StremioMediaType.series and len(parts) == 3
    ):
        return []
    if len(parts) == 1:
        return await get_media_by_rating_key(
            client=http,
            url=configuration.discovery_url,
            token=configuration.access_token,
            rating_key=rating_key_value,
            cache=cache,
            cache_namespace=namespace,
        )

    show_rating_key, season, episode = parts
    shows = await get_media_by_rating_key(
        client=http,
        url=configuration.discovery_url,
        token=configuration.access_token,
        rating_key=show_rating_key,
        cache=cache,
        cache_namespace=namespace,
    )
    if not shows or not getattr(shows[0], 'key', None):
        return []
    episodes = await get_all_episodes(
        client=http,
        url=configuration.discovery_url,
        token=configuration.access_token,
        key=shows[0].key,
        cache=cache,
        cache_namespace=namespace,
    )
    episode_rating_key = next(
        (
            item.rating_key
            for item in episodes
            if str(item.parent_index) == season and str(item.index) == episode
        ),
        None,
    )
    if not episode_rating_key:
        return []
    return await get_media_by_rating_key(
        client=http,
        url=configuration.discovery_url,
        token=configuration.access_token,
        rating_key=episode_rating_key,
        cache=cache,
        cache_namespace=namespace,
    )


async def _resolve_stream_media(
    *,
    http,
    cache,
    configuration,
    namespace: str,
    stremio_type: StremioMediaType,
    media_id: str,
) -> list[PlexMediaMeta]:
    if not media_id:
        return []
    if media_id.startswith('tt'):
        plex_id = await stremio_to_plex_id(
            client=http,
            url=configuration.discovery_url,
            token=configuration.access_token,
            cache=cache,
            stremio_id=media_id,
            media_type=STREMIO_TO_PLEX_MEDIA_TYPE[stremio_type],
            cache_namespace=namespace,
        )
        if not plex_id:
            return []
        media_id = plex_id
    elif is_rating_key_plexio_id(media_id):
        return await _resolve_rating_key_stream_media(
            http=http,
            cache=cache,
            configuration=configuration,
            namespace=namespace,
            stremio_type=stremio_type,
            rating_key_value=plexio_id_to_rating_key(media_id),
        )
    elif media_id.startswith('plexio:'):
        try:
            media_id = plexio_id_to_guid(media_id)
        except ValueError:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND) from None

    media = await get_media(
        client=http,
        url=configuration.discovery_url,
        token=configuration.access_token,
        guid=media_id,
        cache=cache,
        cache_namespace=namespace,
    )
    return _scope_and_dedupe(media, configuration)


@router.get(
    '/{session_id}/stream/{stremio_type}/{media_id:path}.json',
    response_model_exclude_none=True,
)
@router.get(
    '/{installation_id}/{base64_cfg}/stream/{stremio_type}/{media_id:path}.json',
    response_model_exclude_none=True,
)
async def get_stream(
    request: Request,
    response: Response,
    http: Annotated[ClientSession, Depends(get_http_client)],
    cache: Annotated[Redis, Depends(get_cache)],
    configuration: Annotated[AddonConfiguration, Depends(get_addon_configuration)],
    stremio_type: StremioMediaType,
    media_id: str,
) -> StremioStreamsResponse:
    started = perf_counter()
    namespace = configuration_cache_namespace(configuration)
    uses_proxy = _uses_playback_proxy(configuration)
    uses_keepalive = _uses_playback_keepalive(configuration)
    config_path = ''
    play_prefix = None
    if uses_proxy or uses_keepalive:
        config_path = request.url.path.split('/stream/')[0]
        route = 'play' if uses_proxy else 'keepalive'
        try:
            play_prefix = f'{_public_base_url(request)}{config_path}/{route}'
        except HTTPException:
            # Reporting needs a public URL. If one cannot be resolved, never
            # fail the stream: fall back to a plain Direct Play URL and let the
            # session go unreported instead of going dark.
            logger.warning(
                'Playback reporting disabled for this response: no public URL'
            )
            play_prefix = None
    stream_key = resource_cache_key(
        namespace,
        'stream',
        f'{stremio_type.value}:{media_id}:{config_path}:{play_prefix or ""}',
    )

    cache_started = perf_counter()
    cached = await cache_get(cache, stream_key) if settings.stream_cache_ttl else None
    cache_ms = (perf_counter() - cache_started) * 1000
    if cached is not None:
        try:
            result = deserialize_stream_response(
                cached,
                configuration.access_token,
            )
        except ValueError:
            logger.warning('Ignoring invalid cached stream response')
        else:
            total_ms = (perf_counter() - started) * 1000
            response.headers['X-Plexio-Cache'] = 'HIT'
            response.headers['Server-Timing'] = (
                f'cache;dur={cache_ms:.1f}, total;dur={total_ms:.1f}'
            )
            logger.info(
                'Stream response type=%s cache=hit streams=%d total_ms=%.1f',
                stremio_type.value,
                len(result.streams),
                total_ms,
            )
            return result

    lookup_started = perf_counter()
    media = await _resolve_stream_media(
        http=http,
        cache=cache,
        configuration=configuration,
        namespace=namespace,
        stremio_type=stremio_type,
        media_id=media_id,
    )
    lookup_ms = (perf_counter() - lookup_started) * 1000

    build_started = perf_counter()
    result = StremioStreamsResponse(
        streams=chain.from_iterable(
            meta.get_stremio_streams(configuration, play_prefix) for meta in media
        ),
    )
    build_ms = (perf_counter() - build_started) * 1000

    cache_write_started = perf_counter()
    await cache_set(
        cache,
        stream_key,
        serialize_stream_response(result, configuration.access_token),
        ttl=settings.stream_cache_ttl,
    )
    cache_ms += (perf_counter() - cache_write_started) * 1000
    total_ms = (perf_counter() - started) * 1000
    response.headers['X-Plexio-Cache'] = 'MISS'
    response.headers['Server-Timing'] = (
        f'cache;dur={cache_ms:.1f}, plex;dur={lookup_ms:.1f}, '
        f'build;dur={build_ms:.1f}, total;dur={total_ms:.1f}'
    )
    logger.info(
        'Stream response type=%s cache=miss streams=%d total_ms=%.1f',
        stremio_type.value,
        len(result.streams),
        total_ms,
    )
    return result
