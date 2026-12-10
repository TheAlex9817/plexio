from typing import Annotated

from fastapi import Depends

from plexio import __version__
from plexio.dependencies import get_addon_configuration
from plexio.models import PLEX_TO_STREMIO_MEDIA_TYPE
from plexio.models.addon import AddonConfiguration
from plexio.models.stremio import (
    StremioCatalogManifest,
    StremioManifest,
    StremioMediaType,
)
from plexio.plex.media_server_api import SORT_OPTIONS
from plexio.routers.addon.common import make_router

router = make_router()


@router.get('/manifest.json', response_model_exclude_none=True)
@router.get('/{session_id}/manifest.json', response_model_exclude_none=True)
@router.get(
    '/{installation_id}/{base64_cfg}/manifest.json', response_model_exclude_none=True
)
async def get_manifest(
    configuration: Annotated[
        AddonConfiguration | None,
        Depends(get_addon_configuration),
    ],
    installation_id: str | None = None,
    session_id: str | None = None,
) -> StremioManifest:
    catalogs = []
    description = 'Play movies and series from plex.tv.'
    name = 'Plexio'

    if configuration is not None:
        has_movie = any(
            PLEX_TO_STREMIO_MEDIA_TYPE.get(section.type) == StremioMediaType.movie
            for section in configuration.sections
        )
        has_series = any(
            PLEX_TO_STREMIO_MEDIA_TYPE.get(section.type) == StremioMediaType.series
            for section in configuration.sections
        )
        hub_extra = [{'name': 'skip', 'isRequired': False}]
        sv = configuration.server_name

        def add_catalog(catalog_id, media_type, name, extra):
            catalogs.append(
                StremioCatalogManifest(
                    id=catalog_id,
                    type=media_type,
                    name=name,
                    extra=extra,
                )
            )

        for catalog_id, label in (
            ('plexio-ondeck', 'Continue Watching'),
            ('plexio-recent', 'Recently Added'),
        ):
            for media_type, type_label, enabled in (
                (StremioMediaType.movie, 'Movies', has_movie),
                (StremioMediaType.series, 'Shows', has_series),
            ):
                if enabled:
                    add_catalog(
                        catalog_id,
                        media_type,
                        f'{label} - {type_label} | {sv}',
                        hub_extra,
                    )
        for section in configuration.sections:
            add_catalog(
                section.key,
                PLEX_TO_STREMIO_MEDIA_TYPE[section.type],
                f'{section.title} | {configuration.server_name}',
                [
                    {'name': 'skip', 'isRequired': False},
                    {'name': 'search', 'isRequired': False},
                    {'name': 'sort', 'options': list(SORT_OPTIONS.keys())},
                ],
            )
        for collection in configuration.configured_collections:
            section_title = next(
                (
                    section.title
                    for section in configuration.sections
                    if section.key == collection.section_key
                ),
                None,
            )
            if section_title is None:
                # Configs are validated against their sections, so this only
                # happens when a stored config references a library that has
                # since been removed. Skipping the one dead collection keeps
                # every other catalog (and the addon itself) working.
                continue
            add_catalog(
                collection.catalog_id,
                PLEX_TO_STREMIO_MEDIA_TYPE[collection.type],
                f'Collection: {collection.title} ({section_title}) | {sv}',
                [{'name': 'skip', 'isRequired': False}],
            )

        name += f' ({configuration.server_name})'
        description += f' Your installation ID: {installation_id or session_id}'

    return StremioManifest(
        id='com.stremio.plexio',
        version=__version__,
        description=description,
        name=name,
        resources=[
            'stream',
            'catalog',
            {
                'name': 'meta',
                'types': ['movie', 'series'],
                'idPrefixes': ['plexio'],
            },
            {
                'name': 'subtitles',
                'types': ['movie', 'series'],
                'idPrefixes': ['tt', 'plexio'],
            },
        ],
        types=[StremioMediaType.movie, StremioMediaType.series],
        catalogs=catalogs,
        idPrefixes=['tt', 'plexio'],
        behaviorHints={
            'configurable': True,
            'configurationRequired': configuration is None,
        },
    )
