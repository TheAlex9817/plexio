# Dependency policy and audit

Plexio pins exact versions in `pyproject.toml` and a hashed `requirements.lock`
generated with:

```bash
uv pip compile pyproject.toml --python-version 3.11 --generate-hashes \
  --output-file requirements.lock
```

Regenerate the lock with that command after any version change; never edit the
hashes by hand.

## Current pins (2026-12-10)

| Package | Pin | Notes |
|---------|-----|-------|
| fastapi | 0.141.1 | pre-1.0; minors can break |
| aiohttp | 3.14.5 | bugfix hop applied; 4.0 is still alpha |
| yarl | 1.25.1 | required by aiohttp 3.14.5 (>=1.25.1) |
| starlette | 1.5.1 | transitive |
| pydantic-settings | 2.15.0 | |
| uvicorn | 0.52.1 | |

## FastAPI audit (0.141.1 → 0.166.x)

Reviewed the breaking changes and Plexio's usage:

- 0.145 removes `**extra` kwargs from `Path/Query/Header/Cookie/Body/Form/File`
  and drops `openapi_prefix` — Plexio uses none of these extras.
- 0.146 deprecates `FastAPI(root_path=...)` — Plexio does not set a root path.
- 0.148 changes default validation semantics — not relied upon.
- 0.162 requires AnyIO ≥ 4.1 and drops Python 3.10 — Plexio is Python 3.11+ and
  already on AnyIO 4.14.

No code change is required to upgrade; the remaining work is the lock
regeneration and a green suite on the new pins.

## aiohttp

`aiohttp==3.14.3` → `3.14.5` (with `yarl==1.25.1`) is applied; it is a
bugfix-only hop and the suite stays green on it. `4.0` is still
`4.0.0a2.dev0` and removes `BasicAuth`/`auth`/`proxy_auth` and empty-body
`response.json()` returning `None`; Plexio is client-only and does not use
those, but stay below 4.0 until it ships.

## How to upgrade

1. Change the pin in `pyproject.toml`.
2. Regenerate `requirements.lock` with the `uv pip compile` command above.
3. `python -m pytest -q` and `cd frontend && npx vitest run` must pass.
4. Rebuild the image and check `GET /api/v1/health`.
