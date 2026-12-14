"""Report playback progress to Plex, with or without proxying media.

Two modes, both active only when a configuration has report_playback enabled.
The stream handler emits a token-free /{cfg}/play/... or /{cfg}/keepalive/... URL
pointing here.

Proxy mode sends media through Plexio with Range support. Keepalive mode
redirects the player straight to Plex and only sends timeline updates, so no
video crosses Plexio at all. In both, timeline positions advance by elapsed
wall time instead of downloaded bytes. That avoids marking rapidly buffered
media as watched while still recording ongoing watch time. We do not scrobble;
Plex applies its own watched threshold.
"""

import asyncio
import base64
import json
import logging
from time import monotonic

import aiohttp
from fastapi import HTTPException, status
from fastapi.responses import RedirectResponse, Response, StreamingResponse

PLEX_PRODUCT = 'Plexio'
CHUNK = 1 << 16  # 64 KiB
PING_INTERVAL = 10.0  # seconds between Plex timeline updates
UPSTREAM_READ_TIMEOUT = 30.0  # seconds waiting for a requested media chunk
TIMELINE_TIMEOUT = 10.0  # seconds for one timeline update against a remote server
KEEPALIVE_GRACE = 600.0  # extra seconds past the runtime before giving up
MAX_UPSTREAM_RESUMES = 5  # re-open a dropped upstream from the pending byte

# Background keepalives need a strong reference or the event loop may drop them.
_KEEPALIVE_TASKS: set[asyncio.Task] = set()
# One reporter per item. A retried, seeked or resumed playback asks for the
# stream URL again, so a second keepalive starts for the item that is still
# playing. Two loops for one item fight over the same Plex session, and the
# older one reports 'stopped' under the player, ending its stream.
_KEEPALIVE_OWNERS: dict[tuple[str, str], asyncio.Task] = {}

logger = logging.getLogger(__name__)


def _keepalive_finished(task: asyncio.Task) -> None:
    """Release a finished keepalive and surface its failure."""
    _KEEPALIVE_TASKS.discard(task)
    for key, owner in list(_KEEPALIVE_OWNERS.items()):
        if owner is task:
            del _KEEPALIVE_OWNERS[key]
    if not task.cancelled() and (error := task.exception()):
        logger.error('Plex keepalive failed', exc_info=error)


def b64decode_path(token: str) -> str:
    if not token:
        raise ValueError('Empty path token')
    try:
        # The default decoder discards anything outside the alphabet, so a
        # corrupt token would silently decode to a different path.
        return base64.b64decode(
            token + '=' * (-len(token) % 4),
            altchars=b'-_',
            validate=True,
        ).decode()
    except (base64.binascii.Error, UnicodeDecodeError, ValueError) as exc:
        raise ValueError('Invalid path token') from exc


def _client_id(identifier: str) -> str:
    return f'plexio-{identifier}'


def _client_headers(identifier: str) -> dict[str, str]:
    return {
        'X-Plex-Client-Identifier': _client_id(identifier),
        'X-Plex-Product': PLEX_PRODUCT,
        'X-Plex-Device-Name': PLEX_PRODUCT,
        # Without this Plex answers /:/timeline as XML, so playbackState could
        # never be read and the keepalive ran blind.
        'Accept': 'application/json',
    }


def _playback_state(body: bytes) -> str | None:
    """Read the playbackState Plex reports for a timeline update.

    Plex answers 'progress' while it still tracks the session and 'ignore' when
    it does not. Only the transition away from a state Plex once confirmed is
    meaningful: a server that never tracked the session answers 'ignore' from
    the first update, which says nothing about a session it never had. On
    servers that block /status/sessions this is the only liveness signal there
    is, so it is read from every update rather than discarded.
    """
    try:
        return json.loads(body)['MediaContainer'].get('playbackState')
    except (ValueError, KeyError, TypeError, AttributeError):
        return None


async def _timeline(
    client,
    *,
    url,
    token,
    rating_key,
    state,
    time_ms,
    duration_ms,
    identifier,
) -> str | None:
    """Send one timeline update and return the playbackState Plex reported.

    Returns None when the update could not be read at all, which callers must
    treat as "unknown" rather than "finished".
    """
    timeline_url = (url / ':/timeline').with_query(
        {
            'ratingKey': rating_key,
            'key': f'/library/metadata/{rating_key}',
            'state': state,
            'time': max(time_ms, 0),
            'duration': max(duration_ms, 0),
            'X-Plex-Token': token,
        }
    )
    try:
        async with client.get(
            timeline_url,
            headers=_client_headers(identifier),
            timeout=aiohttp.ClientTimeout(total=TIMELINE_TIMEOUT),
        ) as response:
            body = await response.read()
            if response.status >= 400:
                logger.warning(
                    'Plex timeline update failed with HTTP %s',
                    response.status,
                )
                return None
        return _playback_state(body)
    except Exception:
        # Timeline reporting is optional and must never interrupt playback.
        logger.warning('Unable to send Plex timeline update', exc_info=True)
        return None


async def _playback_heartbeat(
    client,
    *,
    url,
    token,
    rating_key,
    total,
    start,
    duration_ms,
    identifier,
    started_at,
    stopped,
):
    """Report playback independently of downstream media reads.

    External players can fill their own buffer and stop pulling response chunks
    for several minutes. Keeping this loop in its own task prevents that idle
    downstream connection from also pausing Plex timeline updates.
    """
    now = started_at
    while True:
        await _timeline(
            client,
            url=url,
            token=token,
            rating_key=rating_key,
            state='playing',
            time_ms=_position_ms(
                total=total,
                start=start,
                duration_ms=duration_ms,
                started_at=started_at,
                now=now,
            ),
            duration_ms=duration_ms,
            identifier=identifier,
        )
        if stopped.is_set():
            return
        try:
            await asyncio.wait_for(stopped.wait(), timeout=PING_INTERVAL)
            return
        except TimeoutError:
            now = monotonic()


def _header_text(value: str | None) -> str | None:
    """Return a header value Starlette can emit, or None.

    Starlette encodes header values as latin-1. Plex can put a UTF-8 filename
    in Content-Disposition, and forwarding it verbatim would turn a probe or a
    stream into a 500 instead of a playable response.
    """
    if value is None:
        return None
    try:
        value.encode('latin-1')
    except UnicodeEncodeError:
        return None
    return value


def _total_and_start(resp):
    """Return the full file size and start offset from response headers."""
    cr = resp.headers.get('Content-Range')
    if cr and '/' in cr:
        try:
            rng, total = cr.split(' ', 1)[1].split('/')
            return int(total), int(rng.split('-')[0])
        except (ValueError, IndexError):
            pass
    try:
        return (int(resp.headers.get('Content-Length', 0)) or None), 0
    except ValueError:
        return None, 0


def _position_ms(*, total, start, duration_ms, started_at, now):
    """Estimate playback from the requested byte offset plus elapsed time."""
    if not duration_ms:
        return 0
    initial = int(start / total * duration_ms) if total else 0
    elapsed = max(now - started_at, 0) * 1000
    return min(int(initial + elapsed), duration_ms)


async def _open_playback_response(
    *,
    requester,
    stream_base,
    part_key,
    access_token,
    headers,
):
    upstream = stream_base / part_key[1:] % {'X-Plex-Token': access_token}
    try:
        # Bound only the handshake and header phase. aiohttp's own timers
        # cannot be used for this: `total` would also cover the streaming
        # body and kill long playback, while `sock_read` would fire while a
        # legitimately buffering player backpressures Plexio. A server that
        # accepts the connection but never answers headers is a hard hang.
        async with asyncio.timeout(UPSTREAM_READ_TIMEOUT):
            return await requester(
                upstream,
                headers=headers,
                # head() defaults to allow_redirects=False; probe like get().
                allow_redirects=True,
                timeout=aiohttp.ClientTimeout(
                    total=None,
                    sock_connect=15,
                    # aiohttp's socket timer keeps running when Plexio is
                    # backpressured by a full downstream player buffer. Keep it
                    # disabled here and time only active media reads in the
                    # response iterator instead.
                    sock_read=None,
                ),
            )
    except TimeoutError:
        logger.warning(
            'Plex playback produced no response headers for %.0f seconds',
            UPSTREAM_READ_TIMEOUT,
        )
        raise


async def _read_playback_chunk(resp):
    """Read one requested upstream chunk without timing downstream idle time."""
    try:
        async with asyncio.timeout(UPSTREAM_READ_TIMEOUT):
            return await resp.content.read(CHUNK)
    except TimeoutError:
        logger.warning(
            'Plex playback upstream produced no media for %.0f seconds',
            UPSTREAM_READ_TIMEOUT,
        )
        raise


async def proxy_playback(
    request,
    *,
    client,
    configuration,
    rating_key,
    duration_ms,
    part_key,
    identifier,
):
    fwd = _client_headers(identifier)
    rng = request.headers.get('range')
    if rng:
        fwd['Range'] = rng

    method = request.method.upper()
    requester = client.head if method == 'HEAD' else client.get
    try:
        resp = await _open_playback_response(
            requester=requester,
            # Plex-discovered alternates describe routes available to playback
            # clients, not necessarily routes available from Plexio's container.
            # The selected streaming URL is the only upstream explicitly chosen
            # for server-side proxying, so never leave it for a .plex.direct route.
            stream_base=configuration.streaming_url,
            part_key=part_key,
            access_token=configuration.access_token,
            headers=fwd,
        )
    except TimeoutError as exc:
        raise HTTPException(
            status_code=status.HTTP_504_GATEWAY_TIMEOUT,
            detail='Plex server did not start playback in time',
        ) from exc
    except aiohttp.ClientError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail='Unable to reach the Plex server',
        ) from exc
    if resp.status in (401, 403):
        # Plex paywalls remote playback (Plex Pass / Remote Watch) and rejects
        # the token for other cases; surface an actionable error instead of
        # forwarding an opaque Plex error page.
        resp.close()
        if resp.status == 403:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=(
                    'Plex blocked remote playback. Use a local connection, or '
                    'enable Plex Pass / Remote Watch on the server.'
                ),
            )
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail='Plex rejected the playback credentials',
        )
    total, start = _total_and_start(resp)
    passthrough = {
        h: value
        for h in (
            'Content-Length',
            'Content-Range',
            'Accept-Ranges',
            'Cache-Control',
            'Content-Disposition',
            'ETag',
            'Last-Modified',
        )
        if (value := _header_text(resp.headers.get(h))) is not None
    }
    # Stop reverse proxies from buffering the whole video to a temp file; when
    # that file fills up the proxy stops reading and Plex drops the connection.
    passthrough['X-Accel-Buffering'] = 'no'
    media_type = _header_text(resp.headers.get('Content-Type'))

    if method == 'HEAD':
        resp.close()
        return Response(
            status_code=resp.status,
            headers=passthrough,
            media_type=media_type,
        )

    async def reconnect(consumed):
        """Re-open the upstream from the next byte after a drop.

        Returns the new response, or None when resuming is impossible. Never
        starts a second playback session: the heartbeat keeps reporting on the
        original one."""
        resume_headers = _client_headers(identifier)
        resume_headers['Range'] = f'bytes={start + consumed}-'
        try:
            return await _open_playback_response(
                requester=client.get,
                stream_base=configuration.streaming_url,
                part_key=part_key,
                access_token=configuration.access_token,
                headers=resume_headers,
            )
        except (TimeoutError, aiohttp.ClientError):
            return None

    async def streamer():
        nonlocal resp
        started_at = None
        heartbeat = None
        heartbeat_stopped = asyncio.Event()
        # Forward an error page, but never report it as playback.
        report_playback = resp.status < 400
        consumed = 0
        resumes = 0
        try:
            while True:
                try:
                    chunk = await _read_playback_chunk(resp)
                except aiohttp.ClientError:
                    # Upstream connection dropped mid-stream. Resume from the
                    # byte the player is still waiting for, bounded, without
                    # reporting a new session. Only possible when the file size
                    # is known. A pure stall (timeout) still propagates so a
                    # dead upstream is not retried forever.
                    if (
                        total
                        and resumes < MAX_UPSTREAM_RESUMES
                        and start + consumed < total
                    ):
                        resp.close()
                        resp = await reconnect(consumed)
                        if resp is not None and resp.status < 400:
                            resumes += 1
                            logger.info(
                                'Resumed Plex playback at byte %d (%d/%d)',
                                start + consumed,
                                resumes,
                                MAX_UPSTREAM_RESUMES,
                            )
                            continue
                        logger.warning('Could not resume Plex playback upstream')
                    return
                if not chunk:
                    return
                if report_playback and started_at is None:
                    started_at = monotonic()
                    heartbeat = asyncio.create_task(
                        _playback_heartbeat(
                            client,
                            url=configuration.discovery_url,
                            token=configuration.access_token,
                            rating_key=rating_key,
                            total=total,
                            start=start,
                            duration_ms=duration_ms,
                            identifier=identifier,
                            started_at=started_at,
                            stopped=heartbeat_stopped,
                        ),
                        name='plexio-playback-heartbeat',
                    )
                consumed += len(chunk)
                yield chunk
        finally:
            heartbeat_stopped.set()
            resp.close()
            if heartbeat is not None:
                await heartbeat
            if started_at is not None:
                await _timeline(
                    client,
                    url=configuration.discovery_url,
                    token=configuration.access_token,
                    rating_key=rating_key,
                    state='stopped',
                    time_ms=_position_ms(
                        total=total,
                        start=start,
                        duration_ms=duration_ms,
                        started_at=started_at,
                        now=monotonic(),
                    ),
                    duration_ms=duration_ms,
                    identifier=identifier,
                )

    return StreamingResponse(
        streamer(),
        status_code=resp.status,
        headers=passthrough,
        media_type=media_type,
    )


def direct_play_url(*, configuration, part_key, identifier):
    """Build a Plex part URL that attributes the session to this install.

    Plex reaps any session it never observes as playing. Carrying the client
    identity in the query string means the player's own request creates the
    session, so keepalive updates land on that session instead of creating a
    second, disconnected one.
    """
    return str(
        configuration.streaming_url
        / part_key[1:]
        % {
            'X-Plex-Token': configuration.access_token,
            'X-Plex-Client-Identifier': _client_id(identifier),
            'X-Plex-Product': PLEX_PRODUCT,
            'X-Plex-Device-Name': PLEX_PRODUCT,
            'X-Plex-Platform': 'Stremio',
        }
    )


async def _keepalive_loop(
    client,
    *,
    url,
    token,
    rating_key,
    duration_ms,
    identifier,
):
    """Hold a Plex session open as playing without touching media bytes.

    The player was redirected straight to Plex, so this only sends timeline
    updates. It ends once Plex stops reporting a session it had confirmed as
    in progress, or when the runtime is well past the item duration so a
    closed player cannot leave a phantom session behind on a shared server.

    A server that never tracked the session answers 'ignore' from the first
    update, and that must not end the loop: ending it would drop reporting for
    playback that is still running, which is the freeze the keepalive exists to
    prevent. Only two consecutive misses *after* a confirmed 'progress' count,
    so one blip during a seek does not abandon a live session either.
    """
    started_at = monotonic()
    deadline = started_at + max(duration_ms, 0) / 1000 + KEEPALIVE_GRACE

    def position(now):
        return _position_ms(
            total=None,
            start=0,
            duration_ms=duration_ms,
            started_at=started_at,
            now=now,
        )

    now = started_at
    tracked = False
    untracked = 0
    reported_state = None
    try:
        while True:
            playback_state = await _timeline(
                client,
                url=url,
                token=token,
                rating_key=rating_key,
                state='playing',
                time_ms=position(now),
                duration_ms=duration_ms,
                identifier=identifier,
            )
            # Plex's answer is the only visibility this mode has, so record
            # every transition instead of discarding it.
            if playback_state != reported_state:
                logger.warning(
                    'Plex keepalive: playbackState is %r after %.0f seconds',
                    playback_state,
                    monotonic() - started_at,
                )
                reported_state = playback_state
            if playback_state == 'progress':
                tracked = True
                untracked = 0
            elif playback_state is None:
                untracked = 0
            else:
                untracked = untracked + 1 if tracked else 0
            await asyncio.sleep(PING_INTERVAL)
            now = monotonic()
            if now >= deadline or untracked >= 2:
                break
    finally:
        # Runs on cancellation too: a task killed at shutdown must not leave
        # the Plex session marked as playing. A task replaced by a newer
        # keepalive for the same item reports nothing: the replacement owns
        # that session, and a stale 'stopped' would end the player's stream.
        key = (identifier, rating_key)
        owner = _KEEPALIVE_OWNERS.get(key)
        if owner is None or owner is asyncio.current_task():
            if owner is not None:
                del _KEEPALIVE_OWNERS[key]
            await _timeline(
                client,
                url=url,
                token=token,
                rating_key=rating_key,
                state='stopped',
                time_ms=position(now),
                duration_ms=duration_ms,
                identifier=identifier,
            )


def start_keepalive(
    *,
    client,
    configuration,
    rating_key,
    duration_ms,
    part_key,
    identifier,
    start_reporting=True,
):
    """Redirect the player to Plex and keep its session marked as playing.

    No media crosses Plexio. Only the background timeline task does work, so
    this is the mode for a self-hosted Plexio sitting away from the server.

    ``start_reporting=False`` (used for HEAD probes) still builds the redirect
    target but starts no timeline task, so a probe cannot open a phantom
    session that would linger for the item's duration.
    """
    target = direct_play_url(
        configuration=configuration,
        part_key=part_key,
        identifier=identifier,
    )
    if not start_reporting:
        return RedirectResponse(target, status_code=302)
    key = (identifier, rating_key)
    previous = _KEEPALIVE_OWNERS.get(key)
    task = asyncio.create_task(
        _keepalive_loop(
            client,
            url=configuration.discovery_url,
            token=configuration.access_token,
            rating_key=rating_key,
            duration_ms=duration_ms,
            identifier=identifier,
        ),
        name='plexio-playback-keepalive',
    )
    _KEEPALIVE_OWNERS[key] = task
    _KEEPALIVE_TASKS.add(task)
    task.add_done_callback(_keepalive_finished)
    if previous is not None and not previous.done():
        # The player asked for the stream again, so this task owns the item
        # now. The replaced one must not report 'stopped' under it.
        logger.warning(
            'Replaced the keepalive still reporting this playback'
        )
        previous.cancel()
    logger.info('Started Plex keepalive for a %d ms item', duration_ms)
    return RedirectResponse(target, status_code=302)
