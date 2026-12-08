# Reverse proxy guide

Plexio listens on container port `80`. Set `BASE_URL` to the exact origin users
and Stremio devices can reach:

```env
BASE_URL=https://plexio.example.com
ALLOWED_HOSTS=plexio.example.com
```

`BASE_URL` avoids relying on client-supplied forwarding headers. Leave
`TRUST_PROXY_HEADERS=false` unless requests can only arrive through a proxy you
control.

## Nginx

```nginx
server {
    listen 443 ssl http2;
    server_name plexio.example.com;

    location / {
        proxy_pass http://127.0.0.1:7777;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_read_timeout 1h;
        proxy_request_buffering off;
        proxy_buffering off;
    }
}
```

If `TRUST_PROXY_HEADERS=true`, restrict direct access to Plexio's port so clients
cannot forge `X-Forwarded-Host` or `X-Forwarded-Proto`.

## Caddy

```caddyfile
plexio.example.com {
    reverse_proxy 127.0.0.1:7777 {
        flush_interval -1
    }
}
```

## Cloudflare Tunnel

Point the tunnel at Plexio's internal HTTP service:

```yaml
ingress:
  - hostname: plexio.example.com
    service: http://plexio:80
  - service: http_status:404
```

Do not put an interactive Cloudflare Access login in front of manifest, catalog,
metadata, stream, or playback routes; Stremio cannot complete that browser login.
Use Plexio's session IDs as secrets and protect only administrative endpoints at
the network/proxy layer if additional controls are needed.

Cloudflare 502/520/522-style pages mean the tunnel or proxy did not receive a
valid response from Plexio. Check, in order:

1. `GET /api/v1/health` directly on the container network.
2. The tunnel service target and port (`80` in the container).
3. Plexio and tunnel logs at the same timestamp.
4. TLS mode and origin certificate settings if the origin service itself uses HTTPS.
5. Whether the error concerns Plexio's hostname or the selected Plex server URL.

The selected Discovery URL is a separate connection from the URL hosting Plexio.
Its **Test** button verifies that the Plexio backend can reach that exact Plex
connection. The Streaming URL test verifies reachability from the browser/device.

## Tailscale

For a tailnet-only install, set `BASE_URL` to the machine's HTTPS tailnet name,
for example `https://plexio.example.ts.net`, and proxy or serve container port
`80` through Tailscale Serve. Every Stremio device must be on the same tailnet.

## Path prefixes

An origin such as `https://example.com/plexio` works only if the proxy strips the
`/plexio` prefix before forwarding to Plexio. Host-based routing is simpler and
recommended.

## Troubleshooting

Read the response before guessing. Plexio adds:

- `X-Plexio-Error` on a failed Plex call, with a stable code:
  `plex-auth-expired`, `plex-unreachable`, `plex-timeout`,
  `plex-bad-response`, `plex-upstream-<status>`.
- `X-Plexio-Cache: HIT|MISS` and `Server-Timing` on stream responses.

| Symptom | Likely cause | Action |
|---------|--------------|--------|
| Configure page or Stremio shows "Failed to fetch" | Page not served over HTTPS (Stremio Web requires it), CORS, or an ad-blocker blocking the manifest request | Serve Plexio over HTTPS, check the browser console for a CORS error, disable the blocker, then `curl /api/v1/health` |
| Empty catalogs / "No home row available" / HTTP 404 | Wrong `BASE_URL`, `ALLOWED_HOSTS` rejecting the request host, or a Plex server the backend cannot reach | `curl /api/v1/health`; confirm `BASE_URL` and `ALLOWED_HOSTS`; use the Discovery URL **Test** button |
| Cloudflare 502 / 520 / 522 | Tunnel or proxy did not get a valid response from Plexio | Check the tunnel target (`http://plexio:80`), then Plexio and tunnel logs at the same timestamp |
| `X-Plexio-Error: plex-auth-expired` or "Plex rejected the credentials" | Stored Plex token is stale (expired JWT or revoked shared-user token) | Reconnect Plex in the configure page and generate a new manifest URL |
| `X-Plexio-Error: plex-unreachable` / `plex-timeout` | Plex server down, wrong Discovery URL, or firewall | Verify the URL in Plex directly; the Discovery URL test only proves the backend can reach it |
| Install works but playback fails with HTTP 503 | Shared server rejects original-file (Direct Play) playback | Turn off "Include Direct Play" and enable the transcode option |
| Streams stop 7-40 minutes in | Plex reaped a session it never saw as playing | Enable "Report playback to Plex"; keepalive keeps the session alive without routing media |
| Playback stalls while buffering | Proxy buffering or a stalled upstream | Disable proxy buffering; Plexio ends an upstream response that delivers no media for 30 seconds |
| "Session not found" after opening a manifest URL | Session DB was reset, or the URL belongs to another instance | Regenerate the manifest URL from the configure page |

If you use a hosted instance (for example ElfHosted), its release can differ
from this repository; reproduce against your own self-hosted image before
filing a bug.

## Playback proxy notes

The optional playback-reporting mode carries the video response through Plexio.
The proxy must preserve `Range` requests and response headers, avoid buffering,
allow long-lived downloads, and permit the size/bandwidth of your media. Test a
copied stream URL with the Plex token removed before sharing diagnostics.
