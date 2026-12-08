import asyncio
import hashlib
from http import HTTPStatus

from aiohttp import ClientSession
from yarl import URL

from plexio.models.plex import (
    PlexEpisodeMeta,
    PlexMediaMeta,
    PlexMediaType,
)
from plexio.models.utils import normalized_url
from plexio.plex.transport import PlexConnectionError, PlexTimeoutError, fetch_status
from plexio.plex.utils import PlexUnauthorizedError, get_json
from plexio.settings import settings
from plexio.stream_cache import cache_get, cache_set, cached_model_list, resource_cache_key

def _metadata(payload):
    if not isinstance(payload, dict):
        return []
    container = payload.get('MediaContainer')
    if not isinstance(container, dict):
        return []
    value = container.get('Metadata', [])
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]


SORT_OPTIONS = {
    'Title': 'title',
    'Title (desc)': 'title:desc',
    'Year': 'year',
    'Year (desc)': 'year:desc',
    'Release Date': 'originallyAvailableAt',
    'Release Date (desc)': 'originallyAvailableAt:desc',
    'Critic Rating': 'rating',
    'Critic Rating (desc)': 'rating:desc',
    'Audience Rating': 'audienceRating',
    'Audience Rating (desc)': 'audienceRating:desc',
    'Rating': 'userRating',
    'Rating (desc)': 'userRating:desc',
    'Content Rating': 'contentRating',
    'Content Rating (desc)': 'contentRating:desc',
    'Duration': 'duration',
    'Duration (desc)': 'duration:desc',
    'Progress': 'viewOffset',
    'Progress (desc)': 'viewOffset:desc',
    'Plays': 'viewCount',
    'Plays (desc)': 'viewCount:desc',
    'Date Added': 'addedAt',
    'Date Added (desc)': 'addedAt:desc',
    'Date Viewed': 'lastViewedAt',
    'Date Viewed (desc)': 'lastViewedAt:desc',
    'ResolutionSelected': 'mediaHeight',
    'ResolutionSelected (desc)': 'mediaHeight:desc',
    'Bitrate': 'mediaBitrate',
    'Bitrate (desc)': 'mediaBitrate:desc',
    'Randomly': 'random',
}


async def check_server_connection(
    *,
    client: ClientSession,
    url: URL,
    token: str,
) -> bool:
    try:
        status_code = await fetch_status(
            client,
            'GET',
            url,
            params={
                'X-Plex-Token': token,
            },
            timeout=settings.plex_requests_timeout,
            allow_redirects=False,
        )
    except (PlexTimeoutError, PlexConnectionError):
        return False
    return status_code == HTTPStatus.OK


async def server_status(
    *,
    client: ClientSession,
    url: URL,
    token: str,
) -> tuple[bool, bool]:
    """Return ``(reachable, authorized)`` for a Plex connection.

    Reachability means the server answered at all; authorization means the
    supplied token was accepted. A 401/403 is reachable but unauthorized, which
    lets the UI ask the user to reconnect Plex instead of showing a generic
    failure.
    """
    try:
        status_code = await fetch_status(
            client,
            'GET',
            url,
            params={'X-Plex-Token': token},
            timeout=settings.plex_requests_timeout,
            allow_redirects=False,
        )
    except (PlexTimeoutError, PlexConnectionError):
        return False, False
    if status_code in (HTTPStatus.UNAUTHORIZED, HTTPStatus.FORBIDDEN):
        return True, False
    return True, status_code == HTTPStatus.OK


async def get_section_media(
    *,
    client: ClientSession,
    url: URL,
    token: str,
    section_id: str,
    skip: int,
    search: str,
    sort: str,
) -> list[PlexMediaMeta]:
    params = {
        'includeGuids': 1,
        'X-Plex-Container-Start': skip,
        'X-Plex-Container-Size': 100,
        'X-Plex-Token': token,
    }
    if search:
        params['title'] = search
    if sort in SORT_OPTIONS:
        params['sort'] = SORT_OPTIONS[sort]
    json = await get_json(
        client=client,
        url=url / 'library/sections' / section_id / 'all',
        params=params,
    )
    metadata = _metadata(json)
    return [PlexMediaMeta(**meta) for meta in metadata]


async def get_collection_media(
    *,
    client: ClientSession,
    url: URL,
    token: str,
    rating_key: str,
    skip: int,
) -> list[PlexMediaMeta]:
    json = await get_json(
        client=client,
        url=url / 'library/collections' / rating_key / 'items',
        params={
            'includeGuids': 1,
            'X-Plex-Container-Start': skip,
            'X-Plex-Container-Size': 100,
            'X-Plex-Token': token,
        },
    )
    metadata = _metadata(json)
    media = []
    seen = set()
    for item in metadata:
        if item.get('type') not in {'movie', 'show'}:
            continue
        identity = str(item.get('ratingKey') or item.get('guid') or '')
        if not identity or identity in seen:
            continue
        seen.add(identity)
        media.append(PlexMediaMeta(**item))
    return media


async def get_on_deck(
    *,
    client: ClientSession,
    url: URL,
    token: str,
) -> list[dict]:
    """Return raw On Deck (continue watching / next up) items from Plex.

    A mix of in-progress movies and next-up/in-progress episodes; the caller
    maps them to Stremio catalog metas (episodes -> their parent series)."""
    json = await get_json(
        client=client,
        url=url / 'library/onDeck',
        params={
            'includeGuids': 1,
            'X-Plex-Token': token,
        },
    )
    return _metadata(json)


def _server_cache_namespace(url: URL, token: str) -> str:
    canonical_url = normalized_url(URL(url))
    return hashlib.sha256(f'{canonical_url}\0{token or ""}'.encode()).hexdigest()


async def _fetch_media_by_rating_key(
    *,
    client: ClientSession,
    url: URL,
    token: str,
    rating_key: str,
) -> list[PlexMediaMeta]:
    json = await get_json(
        client=client,
        url=url / 'library/metadata' / rating_key,
        params={
            'X-Plex-Token': token,
            'includeElements': 'Stream',
            'includeGuids': 1,
        },
    )
    metadata = _metadata(json)
    return [
        PlexMediaMeta(**item)
        for item in metadata
        if item.get('type') in ('show', 'movie', 'episode')
    ]


async def get_media_by_rating_key(
    *,
    client: ClientSession,
    url: URL,
    token: str,
    rating_key: str,
    cache=None,
    cache_namespace: str | None = None,
) -> list[PlexMediaMeta]:
    namespace = cache_namespace or _server_cache_namespace(url, token)
    key = resource_cache_key(namespace, 'media-rating-key', str(rating_key))
    media, _ = await cached_model_list(
        cache=cache,
        key=key,
        model=PlexMediaMeta,
        loader=lambda: _fetch_media_by_rating_key(
            client=client,
            url=url,
            token=token,
            rating_key=rating_key,
        ),
        ttl=settings.plex_metadata_cache_ttl,
    )
    return media


async def get_media(
    *,
    client: ClientSession,
    url: URL,
    token: str,
    guid: str,
    get_only_first=False,
    cache=None,
    cache_namespace: str | None = None,
) -> list[PlexMediaMeta]:
    async def load() -> list[PlexMediaMeta]:
        json = await get_json(
            client=client,
            url=url / 'library/all',
            params={
                'guid': guid,
                'X-Plex-Token': token,
            },
        )
        sections = [
            section
            for section in _metadata(json)
            if section.get('type') in ('show', 'movie', 'episode')
            and section.get('ratingKey')
        ]
        if get_only_first:
            sections = sections[:1]
        groups = await asyncio.gather(
            *(
                _fetch_media_by_rating_key(
                    client=client,
                    url=url,
                    token=token,
                    rating_key=section['ratingKey'],
                )
                for section in sections
            )
        )
        return [media for group in groups for media in group]

    namespace = cache_namespace or _server_cache_namespace(url, token)
    key = resource_cache_key(
        namespace,
        'media-guid-first' if get_only_first else 'media-guid',
        guid,
    )
    media, _ = await cached_model_list(
        cache=cache,
        key=key,
        model=PlexMediaMeta,
        loader=load,
        ttl=settings.plex_metadata_cache_ttl,
    )
    return media


async def get_all_episodes(
    *,
    client: ClientSession,
    url: URL,
    token: str,
    key: str,
    cache=None,
    cache_namespace: str | None = None,
) -> list[PlexEpisodeMeta]:
    if not key:
        return []

    async def load() -> list[PlexEpisodeMeta]:
        json = await get_json(
            client=client,
            url=str(url / key.lstrip('/')).replace('/children', '/allLeaves'),
            params={
                'X-Plex-Token': token,
            },
        )
        metadata = _metadata(json)
        episodes = []
        for i, meta in enumerate(metadata):
            meta.setdefault('index', i)
            episodes.append(PlexEpisodeMeta(**meta))
        return episodes

    namespace = cache_namespace or _server_cache_namespace(url, token)
    cache_key = resource_cache_key(namespace, 'episodes', key)
    episodes, _ = await cached_model_list(
        cache=cache,
        key=cache_key,
        model=PlexEpisodeMeta,
        loader=load,
        ttl=settings.plex_metadata_cache_ttl,
    )
    return episodes


def imdb_agent_guid(imdb_id: str) -> str:
    return f'com.plexapp.agents.imdb://{imdb_id}?lang=en'


async def imdb_to_plex_id(
    *,
    client: ClientSession,
    imdb_id: str,
    media_type: PlexMediaType,
    token: str,
) -> str | None:
    try:
        json = await get_json(
            client=client,
            url='https://metadata.provider.plex.tv/library/metadata/matches',
            params={
                'X-Plex-Token': settings.plex_matching_token or token,
                'type': 1 if media_type is PlexMediaType.movie else 2,
                'title': f'imdb-{imdb_id}',
                'guid': imdb_agent_guid(imdb_id),
            },
        )
    except PlexUnauthorizedError:
        # Shared-server tokens and some deployments cannot call Plex's cloud
        # metadata matcher. Callers fall back to a direct library GUID lookup.
        return None
    media_container = json.get('MediaContainer', {}) if isinstance(json, dict) else {}
    if not isinstance(media_container, dict):
        return None
    metadata = _metadata(json)
    if media_container.get('totalSize') and metadata:
        return metadata[0].get('guid')
    return None


async def _resolve_imdb_guid_from_library(
    *,
    client: ClientSession,
    url: URL,
    token: str,
    imdb_id: str,
    cache=None,
    cache_namespace: str | None = None,
) -> str | None:
    candidate = imdb_agent_guid(imdb_id)
    media = await get_media(
        client=client,
        url=url,
        token=token,
        guid=candidate,
        get_only_first=True,
        cache=cache,
        cache_namespace=cache_namespace,
    )
    if media:
        return candidate
    return None


async def get_episode_guid(
    *,
    client: ClientSession,
    url: URL,
    token: str,
    show_guid: str,
    season: str,
    episode: str,
    cache=None,
    cache_namespace: str | None = None,
) -> str:
    all_episodes = await get_all_episodes(
        client=client,
        url=url,
        token=token,
        key=show_guid,
        cache=cache,
        cache_namespace=cache_namespace,
    )
    for metadata in all_episodes:
        if str(metadata.parent_index) == season and str(metadata.index) == episode:
            return metadata.guid
    return None


async def stremio_to_plex_id(
    *,
    client: ClientSession,
    url: URL,
    token: str,
    cache,
    stremio_id: str,
    media_type: PlexMediaType,
    cache_namespace: str | None = None,
) -> str | None:
    namespace = cache_namespace or _server_cache_namespace(url, token)
    match_key = resource_cache_key(namespace, 'match', stremio_id)
    cached_plex_id = await cache_get(cache, match_key)
    if cached_plex_id:
        return cached_plex_id

    if media_type == PlexMediaType.show:
        id_season_episode = stremio_id.split(':')
        if len(id_season_episode) != 3 or not all(id_season_episode):
            return None
        imdb_id, season, episode = id_season_episode
    else:
        imdb_id = stremio_id
    if not imdb_id:
        return None

    plex_id = await imdb_to_plex_id(
        client=client,
        imdb_id=imdb_id,
        media_type=media_type,
        token=token,
    )
    if not plex_id:
        plex_id = await _resolve_imdb_guid_from_library(
            client=client,
            url=url,
            token=token,
            imdb_id=imdb_id,
            cache=cache,
            cache_namespace=namespace,
        )
    if not plex_id:
        return None

    if media_type == PlexMediaType.show:
        media = await get_media(
            client=client,
            url=url,
            token=token,
            guid=plex_id,
            cache=cache,
            cache_namespace=namespace,
        )
        for meta in media:
            plex_id = await get_episode_guid(
                client=client,
                url=url,
                token=token,
                show_guid=meta.key,
                season=season,
                episode=episode,
                cache=cache,
                cache_namespace=namespace,
            )
            if plex_id:
                break
        else:
            return None

    if plex_id:
        await cache_set(
            cache,
            match_key,
            plex_id,
            ttl=settings.plex_match_cache_ttl,
        )
    return plex_id
