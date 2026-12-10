"""Plex media metadata models and stream description helpers."""

from datetime import datetime
from enum import Enum

from pydantic import BaseModel, ConfigDict, Field, field_validator

from plexio.models.plex.labels import (
    HIGH_BITRATE_THRESHOLD_KBPS,
    HIGH_SIZE_THRESHOLD_BYTES,
    VIDEO_CODEC_LABELS,
    _CODEC_RANK,
    _CONTAINER_RANK,
    _audio_labels,
    _bitrate_label,
    _codec_label,
    _dynamic_range_label,
    _media_height,
    _number,
    _resolution_label,
    _size_label,
)
from plexio.models.utils import (
    get_flag_emoji,
    guid_to_plexio_id,
    rating_key_to_plexio_id,
    to_camel,
)


class PlexMediaType(str, Enum):
    show = 'show'
    movie = 'movie'
    episode = 'episode'


class PlexLibrarySection(BaseModel):
    key: str = Field(min_length=1, max_length=128)
    title: str = Field(min_length=1, max_length=255)
    type: PlexMediaType


def _plex_url(configuration, path):
    if not path:
        return None
    return str(
        configuration.streaming_url
        / str(path).lstrip('/')
        % {'X-Plex-Token': configuration.access_token},
    )


def _basename(path):
    """File name from a part path, including Plex servers running on Windows."""
    return str(path).replace('\\', '/').rsplit('/', 1)[-1]


def _video_stream(streams):
    return next(
        (stream for stream in streams if stream.get('streamType') == 1),
        {},
    )


def _external_subtitles(subtitle_streams, base_url, access_token):
    subtitles = []
    for stream in subtitle_streams:
        key = stream.get('key')
        if not key or stream.get('id') is None:
            continue
        lang = stream.get('displayTitle') or stream.get('language') or 'Unknown'
        url = str(base_url / key.lstrip('/') % {'X-Plex-Token': access_token})
        subtitles.append({'id': str(stream['id']), 'lang': lang, 'url': url})
    return subtitles


def _is_subtitle_stream(stream):
    # streamType is 3 for subtitles; accept an int or a stringified value and
    # tolerate malformed entries instead of crashing the whole response.
    return (
        isinstance(stream, dict)
        and str(stream.get('streamType')) == '3'
        and bool(stream.get('key'))
    )


def collect_subtitles(media_list, base_url, access_token):
    """Subtitle tracks of the first media item that has any.

    Reuses ``_external_subtitles`` so the ``subtitles`` resource and the inline
    ``stream.subtitles`` stay identical."""
    for meta in media_list:
        for version in meta.media or []:
            if not isinstance(version, dict):
                continue
            for part in version.get('Part') or []:
                if not isinstance(part, dict):
                    continue
                streams = [
                    s for s in (part.get('Stream') or []) if _is_subtitle_stream(s)
                ]
                if streams:
                    seen = set()
                    deduped = []
                    for item in _external_subtitles(
                        streams, base_url, access_token
                    ):
                        if item['id'] in seen:
                            continue
                        seen.add(item['id'])
                        deduped.append(item)
                    return deduped
    return []


def _tag_names(tags):
    names = []
    for tag in tags or []:
        name = tag.get('tag') if isinstance(tag, dict) else tag
        if name:
            names.append(str(name))
    return names


def _playback_priority(indexed_media):
    """Prefer broadly compatible, moderate-size versions for faster startup."""
    original_index, media = indexed_media
    part = (media.get('Part') or [{}])[0]
    video_stream = _video_stream(part.get('Stream') or [])
    codec = str(media.get('videoCodec') or video_stream.get('codec') or '').casefold()
    codec_rank = _CODEC_RANK.get(codec, 4)
    container = str(media.get('container') or part.get('container') or '').casefold()
    container_rank = _CONTAINER_RANK.get(container, 2)
    bitrate = _number(media.get('bitrate') or part.get('bitrate'))
    size = _number(part.get('size'))
    is_heavy = bitrate > HIGH_BITRATE_THRESHOLD_KBPS or size > HIGH_SIZE_THRESHOLD_BYTES
    height = _media_height(media)
    return (
        is_heavy,
        codec_rank,
        container_rank,
        -height,
        bitrate or float('inf'),
        original_index,
    )


def _source_details(media, part, streams):
    video_stream = _video_stream(streams or [])
    details = (
        _codec_label(
            media.get('videoCodec') or video_stream.get('codec'),
            VIDEO_CODEC_LABELS,
        ),
        _dynamic_range_label(media, video_stream),
        _audio_labels(media, streams),
        _bitrate_label(media, part),
    )
    return ' · '.join(detail for detail in details if detail)


def _stream_description(
    *,
    filename,
    quality,
    source_details,
    audio_languages,
    subtitle_languages,
    video_size,
):
    lines = [filename, quality]
    if source_details:
        lines.append(f'Source: {source_details}')
    media_notes = []
    if audio_languages:
        media_notes.append(f'Audio: {"/".join(sorted(audio_languages))}')
    if subtitle_languages:
        media_notes.append(f'Subtitles: {"/".join(sorted(subtitle_languages))}')
    size = _size_label(video_size)
    if size:
        media_notes.append(size)
    if media_notes:
        lines.append(' · '.join(media_notes))
    return '\n'.join(lines)


class PlexMediaMeta(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel)

    guid: str
    type: PlexMediaType
    title: str
    added_at: int = 0

    rating_key: str | None = None
    key: str | None = None
    studio: str | None = None
    title_sort: str | None = None
    library_section_title: str | None = None
    # Explicit alias: the generator would produce "librarySectionid" and never
    # match Plex's "librarySectionID", leaving the field always empty.
    library_sectionID: str | None = Field(default=None, alias='librarySectionID')
    library_section_key: str | None = None

    @field_validator('library_sectionID', mode='before')
    @classmethod
    def _coerce_section_id(cls, value):
        # Plex sends librarySectionID as an integer; keep the field a string.
        return None if value is None else str(value)
    content_rating: str | None = None
    summary: str = ''
    rating: float | None = None
    audience_rating: float | None = None
    year: int | None = None
    tagline: str | None = None
    thumb: str | None = None
    art: str | None = None
    duration: int | None = None
    originally_available_at: str | None = None
    updated_at: int | None = None
    audience_rating_image: str | None = None
    has_premium_primary_extra: str | None = None
    rating_image: str | None = None
    media: list = Field(alias='Media', default_factory=list)
    genre: list = Field(alias='Genre', default_factory=list)
    country: list = Field(alias='Country', default_factory=list)
    guids: list = Field(alias='Guid', default_factory=list)
    ratings: list = Field(alias='Ratings', default_factory=list)
    director: list = Field(alias='Director', default_factory=list)
    writer: list = Field(alias='Writer', default_factory=list)
    role: list = Field(alias='Role', default_factory=list)
    producer: list = Field(alias='Producer', default_factory=list)

    def get_year(self):
        if self.year:
            return str(self.year)
        try:
            return datetime.fromtimestamp(self.added_at).strftime('%Y')
        except (ValueError, OSError, OverflowError):
            return '1970'

    def _stremio_meta_fields(self, configuration):
        from plexio.models import PLEX_TO_STREMIO_MEDIA_TYPE

        return {
            'type': PLEX_TO_STREMIO_MEDIA_TYPE[self.type],
            'name': self.title,
            'releaseInfo': self.get_year(),
            'imdbRating': self.audience_rating,
            'description': self.summary,
            'poster': _plex_url(configuration, self.thumb),
            'genres': _tag_names(self.genre),
        }

    def _stremio_id(self):
        if self.rating_key:
            return rating_key_to_plexio_id(self.rating_key)
        return guid_to_plexio_id(self.guid)

    def to_stremio_meta(self, configuration):
        from plexio.models.stremio import StremioMeta

        return StremioMeta(
            id=self._stremio_id(),
            background=_plex_url(configuration, self.art or self.thumb),
            **self._stremio_meta_fields(configuration),
        )

    def to_stremio_meta_review(self, configuration):
        from plexio.models.stremio import StremioMetaPreview

        # Prefer IMDb when Plex has a valid IMDb GUID. This lets Fusion and
        # other metadata addons provide their normal metadata while Plexio
        # continues to resolve streams through its IMDb matching path.
        stremio_id = next(
            (
                guid.get('id', '')[7:]
                for guid in self.guids
                if guid.get('id', '').startswith('imdb://')
            ),
            None,
        )

        # Personal, unmatched and custom-agent media without IMDb metadata
        # use a Plex-native rating-key ID and Plexio's own metadata endpoint.
        if not stremio_id:
            has_guid_id = self.rating_key or '://' in self.guid
            stremio_id = self._stremio_id() if has_guid_id else self.guid

        return StremioMetaPreview(
            id=stremio_id,
            **self._stremio_meta_fields(configuration),
        )

    def get_stremio_streams(self, configuration, play_prefix=None):
        import base64

        from plexio.models.plex.labels import RESOLUTION_QUALITY_PARAMS
        from plexio.models.stremio import StremioStream

        streams = []
        name = f'{configuration.server_name} {self.library_section_title}'
        for i, media in sorted(enumerate(self.media), key=_playback_priority):
            parts = media.get('Part') or []
            if not parts:
                continue
            part = parts[0]
            part_key = part['key']
            filename = _basename(part['file'])
            video_size = part.get('size')
            part_streams = part.get('Stream') or []
            resolution = _resolution_label(media)
            resolution_suffix = f' {resolution}' if resolution else ''
            source_details = _source_details(media, part, part_streams)

            audio_languages = set()
            subtitles_languages = set()
            subtitle_streams = []
            for part_stream in part_streams:
                stream_type = part_stream.get('streamType')
                if stream_type == 2:
                    audio_languages.add(
                        get_flag_emoji(part_stream.get('languageTag', 'Unknown')),
                    )
                elif stream_type == 3:
                    subtitles_languages.add(
                        get_flag_emoji(part_stream.get('languageTag', 'Unknown')),
                    )
                    if part_stream.get('key'):
                        subtitle_streams.append(part_stream)

            def make_stream(
                url,
                quality_description,
                stream_base,
                external_url=None,
                description=None,
            ):
                if description is None:
                    description = _stream_description(
                        filename=filename,
                        quality=quality_description,
                        source_details=source_details,
                        audio_languages=audio_languages,
                        subtitle_languages=subtitles_languages,
                        video_size=video_size,
                    )
                return StremioStream(
                    name=name,
                    description=description,
                    url=url,
                    externalUrl=external_url,
                    subtitles=_external_subtitles(
                        subtitle_streams,
                        stream_base,
                        configuration.access_token,
                    )
                    if stream_base is not None
                    else None,
                    behaviorHints={
                        'bingeGroup': quality_description,
                        'filename': filename,
                        'videoSize': video_size,
                    }
                    if url is not None
                    else None,
                )

            if getattr(configuration, 'include_direct_play', True):
                connections = getattr(
                    configuration,
                    'direct_play_connections',
                    [(configuration.streaming_url, None)],
                )
                for connection_index, (stream_base, connection_kind) in enumerate(
                    connections
                ):
                    kind = getattr(connection_kind, 'value', 'remote')
                    kind_label = kind.capitalize()
                    if play_prefix:
                        if connection_index > 0:
                            break
                        rk = self.key.rsplit('/', 1)[-1]
                        pk = (
                            base64.urlsafe_b64encode(part_key.encode())
                            .rstrip(b'=')
                            .decode()
                        )
                        direct_play_url = (
                            f'{play_prefix}/{rk}/'
                            f'{self.duration or media.get("duration") or 0}/{pk}'
                        )
                        connection_label = f'Selected {kind_label}'
                    else:
                        direct_play_url = str(
                            stream_base
                            / part_key[1:]
                            % {'X-Plex-Token': configuration.access_token},
                        )
                        connection_label = (
                            f'Primary {kind_label}'
                            if connection_index == 0
                            else f'Alternate {kind_label}'
                        )
                    quality_description = (
                        f'Direct Play{resolution_suffix} · {connection_label}'
                    )
                    streams.append(
                        make_stream(direct_play_url, quality_description, stream_base)
                    )

            transcode_url = (
                configuration.streaming_url
                / 'video/:/transcode/universal/start.m3u8'
                % {
                    'path': self.key,
                    'mediaIndex': i,
                    'protocol': 'hls',
                    'fastSeek': 1,
                    'copyts': 1,
                    'autoAdjustQuality': 0,
                    'X-Plex-Platform': 'Chrome',
                    'X-Plex-Token': configuration.access_token,
                }
            )
            if configuration.include_transcode_original:
                quality_description = f'Transcode{resolution_suffix} · Original'
                streams.append(
                    make_stream(
                        str(transcode_url % {'videoQuality': 100}),
                        quality_description,
                        configuration.streaming_url,
                    )
                )

            if configuration.include_transcode_down:
                for quality in configuration.transcode_down_qualities:
                    quality_params = RESOLUTION_QUALITY_PARAMS[quality]
                    if _number(media.get('width')) <= quality_params['min_width']:
                        continue
                    quality_description = f'Transcode {quality_params["name"]}'
                    if resolution:
                        quality_description += f' · Source {resolution}'
                    streams.append(
                        make_stream(
                            str(transcode_url % quality_params['plex_args']),
                            quality_description,
                            configuration.streaming_url,
                        )
                    )

            if configuration.include_plex_tv and self.guid.startswith('plex:'):
                streams.append(
                    make_stream(
                        None,
                        'Open on plex.tv (external)',
                        None,
                        external_url=(
                            'https://app.plex.tv/#!/provider/tv.plex.provider.metadata/'
                            f'details?key=/library/metadata/{self.guid.split("/")[-1]}'
                        ),
                        description='Open on plex.tv (external)',
                    )
                )

        return streams
