# Changelog

## v0.13.6

- Fixed the keepalive route tests to stub a request with headers, as the real
  FastAPI request always has them. The v0.13.5 tag pointed at the commit whose
  tests still stubbed a bare request; it was never deployed.

## v0.13.5

- Log the method, user agent, Range header and client address of every
  keepalive playback request, so a player stuck in loading can be told apart
  from Stremio's own stream server.

## v0.13.4

- One reporter per item. A retried, seeked or resumed playback asked for the
  stream URL again and started a second keepalive, so several loops fought over
  the same Plex session and the older one reported `stopped` under the player
  that was still playing, ending its stream. A new keepalive for the item now
  replaces the running one without reporting a stop.

## v0.13.3

- Playback keepalive no longer stops reporting when Plex answers `ignore` for a
  session it never tracked. That answer only ends the loop after a confirmed
  `progress`, so reporting keeps the session alive instead of letting Plex reap
  it mid-stream. Every playbackState change is logged at WARNING, which is the
  only visibility keepalive mode has (no media crosses Plexio).
- The timeline request now asks for JSON. Without `Accept: application/json`
  Plex answered XML and the keepalive's state check could never run.

## v0.13.2

- Tolerate real Plex JSON: integer-valued text fields (ratingKey and friends)
  no longer break listings, a null episode index falls back to its position,
  malformed entries are skipped instead of failing a whole catalog, and
  PlexEpisodeMeta parses Plex's capitalized `Media`.
- Windows part paths no longer leak the local filename into the stream
  description.
- Subtitles tolerate `Stream: null`, stringified `streamType` and duplicate
  ids instead of returning 500.
- Addon edge cases: keepalive reporting is no longer suppressed by
  DISABLE_STREAM_PROXY, the on-deck catalog honors `skip`, cross-typed catalog
  and meta requests return 404, and a stale collection no longer 404s the whole
  manifest.

## v0.13.1

- Fixed a regression where every stream returned HTTP 500: Plex sends
  `librarySectionID` as an integer, and after the section-scoping fix the
  field was validated as a string. It is now coerced, with a test for the
  integer case.

## v0.13.0

- Added a `subtitles` resource so Stremio clients can load Plex's own subtitle
  tracks by IMDb or Plexio id, not only the inline `stream.subtitles`.
- Playback reporting no longer goes dark: when no public URL is resolvable the
  stream still serves a plain Direct Play URL and the session is left
  unreported.
- The playback proxy now sends `X-Accel-Buffering: no` and resumes a dropped
  upstream from the pending byte range (up to 5 times) without opening a second
  Plex session; a pure stall still propagates.
- A Plex 403 on playback maps to an actionable remote-play error (use a local
  connection or Plex Pass / Remote Watch); a 401 maps to a credentials error.
- Stream results are limited to configured library sections and deduplicated,
  so an unselected 4K library no longer yields duplicate streams; Recently
  Added dedupes across sections. Fixed the `librarySectionID` alias so section
  filtering actually sees Plex's field.
- Bumped aiohttp to 3.14.5 and yarl to 1.25.1 (hash lock regenerated) and
  documented the dependency pin/upgrade policy and the FastAPI audit.

## v0.12.0

- Failed Plex calls now carry a stable error code (`plex-auth-expired`,
  `plex-timeout`, `plex-unreachable`, `plex-bad-response`,
  `plex-upstream-<status>`) in the response body and the `X-Plexio-Error`
  header, and the configure page explains them.
- `GET /api/v1/health/{session_id}` reports `auth_valid`, so an expired Plex
  token is distinct from an unreachable server. A Plex 401 clears the stale
  token and returns to the login screen to reconnect.
- Added a symptom-to-cause troubleshooting table to the reverse-proxy guide.

## v0.10.7

- Fixed manifest copying in Safari and Chrome by reserving clipboard access
  during the original click. Added success feedback, a selectable manifest URL,
  direct-click retry and a fallback for self-hosted HTTP pages.
- Discard pending install/copy results when configuration changes, so a delayed
  response cannot silently install or copy the previous settings.
- Fixed connection-test feedback for ordinary IPv4 addresses, IPv6 literals and
  custom domains, preserving readable Plex TLS addresses and surfacing errors.
- Added Chromium and WebKit regression tests to CI for connection checks,
  delayed copying, settings changes, clipboard fallbacks and failure recovery.
- Updated vulnerable runtime and frontend dependencies, migrated to Tailwind 4
  and ESLint 9, and retained the configure page's themes and responsive layout.
  The UI requires Safari 16.4+, Chrome 111+ or Firefox 128+.

## v0.11.0

### Maintenance

- Split the Plex models and the addon router into packages, and unified the
  Plex HTTP transport behind one typed error model with a fallback handler.
- Fixed edge cases across the cache, sessions, playback proxy, transport,
  media server API, configuration, security, rate limiting and bootstrap, each
  pinned by a regression test.
- Added vitest + Testing Library to the frontend with unit, component and
  service tests, and removed duplicated connection-option building.

### Playback

- Fixed playback reporting without byte proxying. “Route streams through
  Plexio” off now keeps the timeline running instead of sending no updates
  at all: Plexio redirects the player to a Direct Play URL that identifies
  the session as this install and then heartbeats Plex on its own. Plex reaps
  a session it never observes as playing, which is what ended a plain Direct
  Play stream part-way through on servers that limit how long a session may
  sit paused. No media crosses Plexio in this mode.
- The keepalive reads Plex's own `playbackState` from each timeline reply and
  stops after two consecutive non-progress answers, so it ends when the
  session is actually gone. That works on servers that answer `/status/sessions`
  with 403, which shared-server providers commonly do to avoid leaking other
  users' sessions. A single blip during a seek is tolerated, and the runtime
  cap still bounds the loop at the item duration plus a grace window so a
  closed player cannot leave a phantom session on a shared server.
- Fixed the keepalive redirect rejecting `HEAD` probes with 405, which made
  players that verify a stream before playback report the source as
  unavailable. Keepalive URLs now answer `HEAD` the same way the playback
  proxy already did.
- Fixed a playback hang when Plex accepts the connection but never sends
  response headers, which players report as a timeout with no error. The
  response headers are now waited on with the same 30-second bound as a
  media chunk, after which Plexio returns HTTP 504 instead of holding the
  request open. The bound covers only the handshake: aiohttp's `total` timer
  would also kill a long streaming body, so the body keeps using the
  chunk-scoped read timeout that leaves buffering players connected.

## v0.10.6

- Fall back to direct Plex library GUID lookup when Plex's cloud IMDb matcher
  rejects a shared-server token, fixing stream failures that surfaced as
  `PlexUnauthorizedError` during IMDb-based matching.
- Added a **Route streams through Plexio** configure option so playback
  reporting can use direct Plex URLs without carrying video bandwidth through
  Plexio, plus a `DISABLE_STREAM_PROXY` operator setting to enforce that
  globally on bandwidth-limited hosts.

## v0.10.5

- Added a 30-second timeout around active upstream media reads so a stalled
  shared Plex server cannot leave external players hanging indefinitely.
- Kept the transport-level read timeout disabled so intentionally buffered
  players can remain idle without terminating a healthy playback response.

## v0.10.4

- Moved Plex library and collection discovery behind authorization-checked
  Plexio endpoints so HTTPS configure pages can use HTTP tunnels without
  browser mixed-content failures.
- Kept Plex credentials in headers, refused upstream redirects, sanitized
  configuration responses, and replaced indefinite loading with a clear error.

## v0.10.3

- Pinned playback-reporting proxy requests to the explicitly selected Streaming
  URL so Docker deployments do not fall through to unreachable Plex-provided
  `.plex.direct` addresses.
- Clarified that alternate Plex connections are client-facing Direct Play
  choices and are not automatically selected by the server-side playback proxy.

## v0.10.2

- Aligned the backend and frontend package versions with the public release tag
  so Stremio manifests and health responses report the installed release.
- Added CI and release-build checks that reject version drift before an image is
  published.
- Clarified that HTTP 502/503/504 fallback retries authorized Direct Play
  connections rather than switching to Plex transcoding, and documented that
  ElfHosted operates a separately versioned deployment.

## v0.10.1

- Moved Plex timeline heartbeats into an independent playback task so external
  players remain active when their downstream buffers pause media reads.
- Removed the playback proxy's fixed upstream read timeout and attached the
  same stable Plex client identity to media and timeline requests.

## v0.10.0

- Added expiring, token-scrubbed complete stream-response caching and short-lived
  Plex media/episode metadata caching, with configurable TTLs.
- Added persistent Redis deployment support for cache entries that survive
  Plexio updates and restarts.
- Parallelized matching media-detail requests across Plex libraries.
- Prioritized broadly compatible, moderate-bitrate Direct Play versions ahead
  of very large/high-bitrate remuxes while preserving quality metadata.
- Added sanitized stream timing logs plus `Server-Timing` and cache-status
  response headers for playback-start diagnostics.
- Reduced the default Plex API timeout to 10 seconds and disabled raw uvicorn
  access logs so rejected legacy URLs cannot persist embedded Plex tokens.

## v0.9.0

- Added a Direct Play switch so shared-server users can choose Plex transcodes
  when original-file playback is unavailable.
- Added optional, labelled Direct Play choices for all authorized local, remote,
  and Plex Relay server connections.
- Playback-reporting streams now retry alternate connections after network
  errors and HTTP 502/503/504 responses.
- Stream descriptions now normalize source resolution, video/audio codecs,
  Dolby Vision and HDR variants, audio channels, bitrate, languages, subtitles,
  and human-readable file size while retaining Stremio filename/size hints.
- Added opt-in discovery and individual selection of Plex movie/show
  collections as stable, paginated Stremio catalogs.

## v0.8.2

- Updated and hash-locked the Python runtime dependencies; both Python and npm
  vulnerability audits now run in CI.
- Replaced archived NGINX Unit with a current Python/uvicorn runtime while
  retaining port `80`, UID/GID `999`, and multi-architecture compatibility.
- Restricted public connection probes and session creation to connections
  authorized by the signed-in Plex account; tokens now travel in headers.
- Added strict configuration schemas, request-size limits, per-client rate
  limits, a session quota, no-redirect connection probes, trusted-host support,
  and browser security headers.
- Changed browser token persistence from local storage to tab-scoped session
  storage. Legacy token-bearing install URLs are now opt-in and use URL-safe
  Base64 when enabled.
- Added container smoke tests, CodeQL, Dependabot, SBOM/provenance publication,
  support templates, security policy, deployment documentation, and fork-owned
  branding.

## v0.8.1

- Fixed self-hosted Plex Auth App origin handling.
- Added elapsed-time playback reporting and reliable HEAD/range proxy behavior.
- Published multi-architecture `amd64` and `arm64` images.

## v0.8.0

- Added server-side Plex authentication and server discovery.
- Added hybrid IMDb/Plex-native IDs for unmatched personal media.
- Added stream filenames for Stremio-compatible release fingerprinting.

Earlier maintained-fork changes are summarized in the GitHub releases and commit
history.
