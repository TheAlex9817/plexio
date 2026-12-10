"""Plex episode metadata."""

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from plexio.models.plex.media import _plex_url
from plexio.models.utils import guid_to_plexio_id, rating_key_to_plexio_id, to_camel


class PlexEpisodeMeta(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel)

    guid: str
    title: str
    index: int
    parent_index: int = 0
    added_at: int = 0

    type: str | None = None
    rating_key: str | None = None
    key: str | None = None
    parent_rating_key: str | None = None
    grandparent_rating_key: str | None = None
    studio: str | None = None
    grandparent_key: str | None = None
    parent_key: str | None = None
    grandparent_title: str | None = None
    parent_title: str | None = None
    content_rating: str | None = None
    summary: str = ''
    year: int | None = None
    thumb: str | None = None
    art: str | None = None
    parent_thumb: str | None = None
    grandparent_thumb: str | None = None
    grandparent_art: str | None = None
    grandparent_theme: str | None = None
    duration: int | None = None
    originally_available_at: str | None = None
    updated_at: int | None = None
    # Explicit alias: Plex sends "Media", which to_camel would miss.
    media: list = Field(alias='Media', default_factory=list)

    def to_stremio_video_meta(self, configuration):
        from plexio.models.stremio import StremioVideoMeta

        if self.originally_available_at:
            released = f'{self.originally_available_at}T00:00:00.000Z'
        else:
            try:
                released = datetime.fromtimestamp(self.added_at).strftime(
                    '%Y-%m-%dT%H:%M:%S.%fZ',
                )
            except (ValueError, OSError, OverflowError):
                released = '1970-01-01T00:00:00.000000Z'

        return StremioVideoMeta(
            id=(
                rating_key_to_plexio_id(self.rating_key)
                if self.rating_key
                else guid_to_plexio_id(self.guid)
            ),
            title=self.title,
            released=released,
            thumbnail=_plex_url(configuration, self.thumb),
            episode=self.index,
            season=self.parent_index,
            overview=self.summary,
        )
