"""Plex metadata models, split into labels, media and episode modules.

Everything is re-exported here so ``plexio.models.plex.<name>`` keeps working
for existing importers and test patch targets.
"""

from plexio.models.plex.episode import PlexEpisodeMeta
from plexio.models.plex.labels import (
    AUDIO_CODEC_LABELS,
    HIGH_BITRATE_THRESHOLD_KBPS,
    HIGH_SIZE_THRESHOLD_BYTES,
    RESOLUTION_QUALITY_PARAMS,
    VIDEO_CODEC_LABELS,
    Resolution,
    _audio_labels,
    _bitrate_label,
    _channel_label,
    _codec_label,
    _dynamic_range_label,
    _is_truthy,
    _number,
    _resolution_label,
    _size_label,
)
from plexio.models.plex.media import (
    PlexLibrarySection,
    PlexMediaMeta,
    PlexMediaType,
    collect_subtitles,
    _external_subtitles,
    _playback_priority,
    _plex_url,
    _source_details,
    _stream_description,
)

__all__ = [
    'Resolution',
    'RESOLUTION_QUALITY_PARAMS',
    'VIDEO_CODEC_LABELS',
    'AUDIO_CODEC_LABELS',
    'HIGH_BITRATE_THRESHOLD_KBPS',
    'HIGH_SIZE_THRESHOLD_BYTES',
    'PlexMediaType',
    'PlexLibrarySection',
    'PlexMediaMeta',
    'PlexEpisodeMeta',
    '_codec_label',
    '_resolution_label',
    '_is_truthy',
    '_dynamic_range_label',
    '_channel_label',
    '_audio_labels',
    '_bitrate_label',
    '_number',
    '_size_label',
    '_playback_priority',
    '_source_details',
    '_stream_description',
    '_external_subtitles',
    'collect_subtitles',
    '_plex_url',
]
