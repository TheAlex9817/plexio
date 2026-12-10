import asyncio
import re
from typing import Annotated

from aiohttp import ClientSession
from fastapi import Depends, HTTPException, status

from plexio.dependencies import get_addon_configuration, get_http_client
from plexio.models import PLEX_TO_STREMIO_MEDIA_TYPE
from plexio.models.addon import AddonConfiguration
from plexio.models.plex import PlexMediaMeta
from plexio.models.stremio import StremioCatalog, StremioMediaType
from plexio.plex.media_server_api import (
    SORT_OPTIONS,
    get_collection_media,
    get_media,
    get_on_deck,
    get_section_media,
)
from plexio.routers.addon.common import RECENT_SORT, _sections_of_type, make_router

# Split extras only where a new key starts, so a decoded value may contain '&'
# (for example a search for "Tom & Jerry").
_EXTRA_SEPARATOR = re.compile(r'&+(?=[^&=]+=)')

router = make_router()


async def _map_on_deck(http, items, configuration, stremio_type):
    """Map raw Plex On Deck items to Stremio catalog metas of one type.

    In-progress movies map directly; on-deck episodes are mapped up to their
    parent series (deduped) so the row shows shows, not loose episodes.

    Series lookups are issued concurrently instead of sequentially, so a
    populated On Deck row does not pay N round trips one after another."""
    configured = {s.key for s in _sections_of_type(configuration, stremio_type)}

    # Collect the unique show GUIDs needing a Plex lookup, in first-seen order.
    series_items = []
    seen = set()
    for item in items:
        section = str(item.get('librarySectionID', ''))
        if configured and section not in configured:
            continue
        if not (
            stremio_type == StremioMediaType.series and item.get('type') == 'episode'
        ):
            continue
        show_guid = item.get('grandparentGuid')
        if not show_guid or show_guid in seen:
            continue
        seen.add(show_guid)
        series_items.append((show_guid, item, section))

    # Resolve all unique shows concurrently.
    resolved_by_guid = {}
    if series_items:
        results = await asyncio.gather(
            *(
                get_media(
                    client=http,
                    url=configuration.discovery_url,
                    token=configuration.access_token,
                    guid=show_guid,
                    get_only_first=True,
                )
                for show_guid, _item, _section in series_items
            )
        )
        for (show_guid, item, section), resolved in zip(series_items, results):
            resolved_by_guid[show_guid] = (
                resolved[0]
                if resolved
                else PlexMediaMeta(
                    guid=show_guid,
                    type='show',
                    title=item.get('grandparentTitle') or '',
                    thumb=item.get('grandparentThumb'),
                    librarySectionID=section,
                    addedAt=item.get('addedAt') or 0,
                )
            )

    # Emit metas in the original on-deck order.
    metas = []
    seen2 = set()
    for item in items:
        section = str(item.get('librarySectionID', ''))
        if configured and section not in configured:
            continue
        if stremio_type == StremioMediaType.movie and item.get('type') == 'movie':
            if not item.get('guid'):
                continue
            metas.append(PlexMediaMeta(**item).to_stremio_meta_review(configuration))
        elif (
            stremio_type == StremioMediaType.series
            and item.get('type') == 'episode'
        ):
            show_guid = item.get('grandparentGuid')
            if not show_guid or show_guid in seen2:
                continue
            seen2.add(show_guid)
            resolved = resolved_by_guid.get(show_guid)
            if resolved is not None:
                metas.append(resolved.to_stremio_meta_review(configuration))
    return metas


async def _recently_added(http, configuration, stremio_type, skip):
    """Recently added top-level items across configured sections of a type,
    merged and sorted by date added. Reuses the section-media call with an
    addedAt:desc sort, so it returns movies/shows, never loose episodes."""
    sections = _sections_of_type(configuration, stremio_type)
    section_results = await asyncio.gather(
        *(
            get_section_media(
                client=http,
                url=configuration.discovery_url,
                token=configuration.access_token,
                section_id=section.key,
                search='',
                skip=skip,
                sort=RECENT_SORT,
            )
            for section in sections
        )
    )
    results = [item for section in section_results for item in section]
    results.sort(key=lambda m: m.added_at, reverse=True)
    # The same title can live in more than one selected library (e.g. 4K and
    # 1080); keep the most recently added copy only.
    deduped = []
    seen = set()
    for item in results:
        identity = item.guid or item.rating_key
        if identity is not None and identity in seen:
            continue
        if identity is not None:
            seen.add(identity)
        deduped.append(item)
    return [m.to_stremio_meta_review(configuration) for m in deduped[:100]]


@router.get(
    '/{session_id}/catalog/{stremio_type}/{catalog_id}.json',
    response_model_exclude_none=True,
)
@router.get(
    '/{session_id}/catalog/{stremio_type}/{catalog_id}/{extra}.json',
    response_model_exclude_none=True,
)
@router.get(
    '/{installation_id}/{base64_cfg}/catalog/{stremio_type}/{catalog_id}.json',
    response_model_exclude_none=True,
)
@router.get(
    '/{installation_id}/{base64_cfg}/catalog/{stremio_type}/{catalog_id}/{extra}.json',
    response_model_exclude_none=True,
)
async def get_catalog(
    http: Annotated[ClientSession, Depends(get_http_client)],
    configuration: Annotated[AddonConfiguration, Depends(get_addon_configuration)],
    stremio_type: StremioMediaType,
    catalog_id: str,
    extra: str = '',
) -> StremioCatalog:
    extras = {}
    for value in _EXTRA_SEPARATOR.split(extra):
        key, separator, item = value.partition('=')
        if separator:
            extras[key] = item
    try:
        skip = max(int(extras.get('skip', 0)), 0)
    except (TypeError, ValueError):
        skip = 0
    if catalog_id == 'plexio-ondeck':
        items = await get_on_deck(
            client=http,
            url=configuration.discovery_url,
            token=configuration.access_token,
        )
        # On Deck is a single unpaged list, but the manifest still declares the
        # skip extra, so a paging client must get the next slice instead of the
        # same row again. Slice after mapping, which is what the client pages.
        metas = (await _map_on_deck(http, items, configuration, stremio_type))[
            skip : skip + 100
        ]
    elif catalog_id == 'plexio-recent':
        metas = await _recently_added(http, configuration, stremio_type, skip)
    elif catalog_id.startswith('plexio-collection-'):
        collection = next(
            (
                item
                for item in configuration.configured_collections
                if item.catalog_id == catalog_id
                and PLEX_TO_STREMIO_MEDIA_TYPE[item.type] == stremio_type
            ),
            None,
        )
        if collection is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
        media = await get_collection_media(
            client=http,
            url=configuration.discovery_url,
            token=configuration.access_token,
            rating_key=collection.rating_key,
            skip=skip,
        )
        metas = [item.to_stremio_meta_review(configuration) for item in media]
    else:
        section = next(
            (item for item in configuration.sections if item.key == catalog_id),
            None,
        )
        # A catalog id only exists for one type in the manifest, so serving the
        # other type would hand Stremio metas that do not match the catalog.
        if (
            section is None
            or PLEX_TO_STREMIO_MEDIA_TYPE.get(section.type) != stremio_type
        ):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
        sort = extras.get('sort', 'Title')
        media = await get_section_media(
            client=http,
            url=configuration.discovery_url,
            token=configuration.access_token,
            section_id=catalog_id,
            search=extras.get('search', ''),
            skip=skip,
            sort=sort if sort in SORT_OPTIONS else 'Title',
        )
        metas = [m.to_stremio_meta_review(configuration) for m in media]
    return StremioCatalog(metas=metas)
