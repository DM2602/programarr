[← Programarr](../README.md)

# Remote access and webhooks

[HTTPS](#https) · [Sign-in through a proxy](#sign-in-through-a-proxy) · [Webhooks](#webhooks)

## HTTPS

Use HTTPS when Programarr is reachable from outside. The session cookie then gets the **Secure** flag and responses
include `Strict-Transport-Security: max-age=86400`. Note that browsers apply HSTS to the whole host name, including
other ports: if another service on the same host name runs over plain HTTP on a different port, the browser will also
upgrade it to HTTPS. Use a separate subdomain for Programarr if needed.

Programarr also sends `X-Frame-Options: DENY` and `Content-Security-Policy: frame-ancestors 'none'`, so it cannot be
embedded in a frame (such as Organizr).

### Proxy trust and sign-in limits

Sign-in rate limiting allows **5 failed attempts per minute per client address** (IPv6 counted per `/64`) and **30
failed attempts per minute in total** across all addresses; a restart clears the counters. A browser that has signed in
before keeps a signed cookie (`programarr_known`) so it is not locked out by the shared 30/min limit if another client
floods sign-in.

By default, Programarr trusts `X-Forwarded-For` and `X-Forwarded-Proto` **only from loopback (`127.0.0.1`, `::1`)**,
so clients on the same LAN or Docker network cannot spoof the address they are rate-limited under or forge HTTPS.

> [!IMPORTANT]
> **Migration for existing reverse-proxy setups:** If you upgrade from `0.1.4` or earlier and run a reverse proxy on
> another host or Docker network without `FORWARDED_ALLOW_IPS` set, add `FORWARDED_ALLOW_IPS=<proxy-ip-or-subnet>` to
> `.env` (for example `172.28.0.2` or `172.28.0.0/24`). Without it, `Secure` session cookies, HSTS and per-client
> sign-in rate limiting will no longer see the forwarded scheme or client address.

## Sign-in through a proxy

If a reverse proxy signs in every user, for example Pangolin with SSO, you can turn off the sign-in of Programarr
with `APP_AUTH=off` and an empty `APP_PASSWORD`.

> [!WARNING]
> Anyone who reaches Programarr directly then has full access, including everything it can write. Make sure that
> only the proxy can reach it:
>
> - Proxy on the Docker host: change the port to `"127.0.0.1:8796:8000"` in `docker-compose.yml`.
> - Proxy in an isolated Docker network: remove `ports:` and attach both containers to a dedicated network, setting
>   `FORWARDED_ALLOW_IPS` strictly to the proxy's address or subnet.

Example for an isolated proxy network:

```yaml
services:
  programarr:
    image: "ghcr.io/dm2602/programarr:0.1.5"
    container_name: programarr
    restart: unless-stopped
    # No published host port: only containers on the proxy network can reach Programarr.
    environment:
      - APP_AUTH=off
      - FORWARDED_ALLOW_IPS=172.28.0.2
    networks:
      - proxy
    volumes:
      - ./data:/data
      - /mnt/media:/media

networks:
  proxy:
    external: true # dedicated network where your reverse proxy has fixed IP 172.28.0.2
```

## Webhooks

With webhooks, Programarr syncs right after an import instead of waiting for the next regular sync. Copy the
addresses from **Settings › Webhooks**.

| Service | Where to add the address | Events |
| --- | --- | --- |
| Radarr | **Settings › Connect › Webhook** | On File Import, On File Upgrade, On Rename |
| Sonarr | **Settings › Connect › Webhook** | On File Import, On File Upgrade, On Rename, On Series Add |
| Plex | **Settings › Webhooks**, needs Plex Pass | |

- If a proxy asks for a sign-in, let these services reach `/api/hooks/…` without it.
- Radarr and Sonarr can send the webhook token in an `X-Programarr-Token` or `Authorization: Bearer <token>` header
  instead of `?token=`, keeping it out of URLs. Plex uses `?token=` in the address.
- Each request uses a single authoritative credential in this order: `X-Programarr-Token`, then
  `Authorization: Bearer <token>`, then `?token=`. If a reverse proxy forwards its own `Authorization` header on
  `/api/hooks/…`, it overrides `?token=` and causes a `403`: configure the proxy to omit unrelated `Authorization`
  headers on `/api/hooks/…`, or send the webhook token in `X-Programarr-Token`.
- When using `?token=`, configure your reverse proxy not to log query strings for `/api/hooks/`.
- The addresses contain a secret token. If you create a new one in Programarr, update the address (or header) in each
  service. Invalid token attempts are rate-limited to **15 per minute per client address** (IPv6 counted per `/64`;
  unexpired failures remain until they age out even after valid requests, and counters clear on restart).
