# Feature backlog implementation (feature-discovery 2026-12-10)

Branch: main (repo practice) · Delivery: local work-unit commits · Test runner: `python -m pytest -q`; frontend `cd frontend && npx vitest run` + `npx playwright test --project=chromium --workers=1`.

## Specs

- S1 Subtitles: manifest declares a `subtitles` resource; `GET .../subtitles/{type}/{id}.json` returns `{subtitles:[{id,lang,url}]}` from Plex's own subtitle streams for the requested media. Existing inline `stream.subtitles` behavior preserved.
- S2 Reporting fail-closed: with "Report playback" on and Plex unreachable, catalog/stream keep serving; the failure is logged/marked unreported, not fatal. Verify current 0.12.0 behavior first; fix only if it still fails closed.
- S3 Resilience: playback proxy sends `X-Accel-Buffering: no` and resumes an upstream drop from the same byte range, bounded (e.g. 5 retries) without opening a second Plex session.
- S4 Token-free images: poster/background/thumbnail URLs served to Stremio contain no `X-Plex-Token`; an authenticated internal route proxies the artwork.
- S5 Catalog scope: stream results and catalogs are limited to configured sections; duplicate 4K/1080 versions are deduped.
- S6 Dependencies: aiohttp bugfix hop and an audited FastAPI upgrade note; suite green.
- S7 Remote-play 403: a Plex remote-play 403 maps to a stable code (`plex-remote-play-blocked`) with an actionable message.

## Tasks

- T1 S1 Subtitles resource — status: done (58b7e37) — route: inline
- T2 S2 Reporting fail-closed — status: done (fail-open fallback test)
- T3 S3 Playback resume — status: done (X-Accel-Buffering + resume test)
- T4 S4 Token-free images — status: SKIPPED (user decision 2026-12-10)
- T5 S5 Catalog scope/dedupe — status: done (scope+dedupe+alias fix)
- T6 S6 Dependency upgrades — status: AUDITED, lock bump deferred (uv not installed) — docs/dependencies.md
- T7 S7 Remote-play 403 — status: done (403/401 mapping)

## Log

- L1 (2026-12-10): "Aplica todo por fases y con deep optimize" — implement all seven backlog items, phase by phase, each with RED-first tests and full suite.
