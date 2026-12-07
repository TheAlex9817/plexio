"""Human-readable labels derived from Plex media and stream metadata."""

from enum import Enum


class Resolution(str, Enum):
    R480 = '480p'
    R720 = '720p'
    R1080 = '1080p'


RESOLUTION_QUALITY_PARAMS = {
    Resolution.R1080: {
        'name': '1080p',
        'min_width': 1920,
        'plex_args': {
            'videoQuality': 100,
            'maxVideoBitrate': 10,
            'videoResolution': '1920x1080',
        },
    },
    Resolution.R720: {
        'name': '720p',
        'min_width': 1280,
        'plex_args': {
            'videoQuality': 100,
            'maxVideoBitrate': 6.5,
            'videoResolution': '1280x720',
        },
    },
    Resolution.R480: {
        'name': '480p',
        'min_width': 640,
        'plex_args': {
            'videoQuality': 100,
            'maxVideoBitrate': 3.5,
            'videoResolution': '640×480',
        },
    },
}


VIDEO_CODEC_LABELS = {
    'av1': 'AV1',
    'avc': 'H.264',
    'h264': 'H.264',
    'h265': 'HEVC',
    'hevc': 'HEVC',
    'mpeg2video': 'MPEG-2',
    'mpeg4': 'MPEG-4',
    'vc1': 'VC-1',
    'vp9': 'VP9',
}

AUDIO_CODEC_LABELS = {
    'aac': 'AAC',
    'ac3': 'AC-3',
    'alac': 'ALAC',
    'dca': 'DTS',
    'dca-ma': 'DTS-HD MA',
    'dts': 'DTS',
    'eac3': 'E-AC-3',
    'flac': 'FLAC',
    'mp3': 'MP3',
    'opus': 'Opus',
    'truehd': 'TrueHD',
}

HIGH_BITRATE_THRESHOLD_KBPS = 40_000
HIGH_SIZE_THRESHOLD_BYTES = 40 * 1024**3

_CODEC_RANK = {'h264': 0, 'avc': 0, 'hevc': 1, 'h265': 1, 'vp9': 2, 'av1': 3}
_CONTAINER_RANK = {'mp4': 0, 'm4v': 0, 'mkv': 1}


def _codec_label(codec, aliases):
    value = str(codec).strip() if codec is not None else ''
    if not value:
        return None
    return aliases.get(value.casefold(), value.upper())


_RESOLUTION_ALIASES = {
    '4k': '4K',
    '2160': '4K',
    '2160p': '4K',
    '2k': '2K',
    'sd': 'SD',
}


def _number(value, default=0):
    if value is None:
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _media_height(media):
    """Best-effort pixel height from an explicit height or a resolution string."""
    height = _number(media.get('height'))
    if height:
        return int(height)
    resolution = str(media.get('videoResolution') or '').strip().casefold()
    if not resolution:
        return 0
    if resolution.endswith(('p', 'i')):
        resolution = resolution[:-1]
    if resolution == '4k':
        return 2160
    if resolution == 'sd':
        return 480
    return int(resolution) if resolution.isdigit() else 0


def _resolution_label(media):
    value = str(media.get('videoResolution') or '').strip().casefold()
    if value in _RESOLUTION_ALIASES:
        return _RESOLUTION_ALIASES[value]
    if value.isdigit():
        return f'{value}p'
    if value[:-1].isdigit() and value[-1:] in {'p', 'i'}:
        return value
    if value:
        return value.upper()

    height = _media_height(media)
    if height >= 2000:
        return '4K'
    if height:
        return f'{height}p'
    return None


def _is_truthy(value):
    return value is True or str(value).strip().casefold() in {'1', 'true', 'yes'}


def _dynamic_range_label(media, video_stream):
    display_values = (
        media.get('videoDynamicRange'),
        video_stream.get('displayTitle'),
        video_stream.get('extendedDisplayTitle'),
        video_stream.get('colorTrc'),
    )
    display = ' '.join(str(value) for value in display_values if value).casefold()
    labels = []
    if _is_truthy(video_stream.get('DOVIPresent')) or any(
        marker in display for marker in ('dolby vision', 'dovi')
    ):
        labels.append('Dolby Vision')
    if any(marker in display for marker in ('hdr10+', 'hdr10plus')):
        labels.append('HDR10+')
    elif any(marker in display for marker in ('hdr10', 'smpte2084', 'pq')):
        labels.append('HDR10')
    elif 'hlg' in display or 'arib-std-b67' in display:
        labels.append('HLG')
    elif 'hdr' in display:
        labels.append('HDR')
    return ' / '.join(labels) or None


def _channel_label(stream):
    layout = stream.get('audioChannelLayout') or stream.get('channelLayout')
    if layout:
        return str(layout).upper()
    try:
        channels = int(stream.get('channels') or 0)
    except (TypeError, ValueError):
        return None
    return {1: '1.0', 2: '2.0', 6: '5.1', 8: '7.1'}.get(
        channels,
        f'{channels}ch' if channels else None,
    )


def _audio_labels(media, streams):
    labels = []
    for stream in streams:
        if stream.get('streamType') != 2:
            continue
        codec = _codec_label(stream.get('codec'), AUDIO_CODEC_LABELS)
        channel = _channel_label(stream)
        label = ' '.join(value for value in (codec, channel) if value)
        if label and label not in labels:
            labels.append(label)
    if not labels:
        codec = _codec_label(media.get('audioCodec'), AUDIO_CODEC_LABELS)
        if codec:
            labels.append(codec)
    return ' / '.join(labels) or None


def _bitrate_label(media, part):
    try:
        bitrate = float(media.get('bitrate') or part.get('bitrate') or 0)
    except (TypeError, ValueError):
        return None
    if bitrate <= 0:
        return None
    if bitrate >= 1000:
        value = f'{bitrate / 1000:.1f}'.rstrip('0').rstrip('.')
        return f'{value} Mbps'
    return f'{bitrate:g} Kbps'


def _size_label(value):
    try:
        size = float(value)
    except (TypeError, ValueError):
        return None
    if size <= 0:
        return None
    units = ('B', 'KB', 'MB', 'GB', 'TB')
    unit = units[0]
    for unit in units:
        if size < 1024 or unit == units[-1]:
            break
        size /= 1024
    precision = 0 if unit == 'B' else 1
    return f'{size:.{precision}f} {unit}'
