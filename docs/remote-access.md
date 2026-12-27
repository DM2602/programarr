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

By default, Programarr trusts the forwarded scheme and client IP from proxies on the same machine and in private
networks. Because private-network clients can otherwise choose the `X-Forwarded-For` address they are counted under
(and a proxy may append behind a client-supplied header), set `FORWARDED_ALLOW_IPS` in `.env` to **only** your reverse
proxy's address or network.

## Sign-in through a proxy

If a reverse proxy signs in every user, for example Pangolin with SSO, you can turn off the sign-in of Programarr
with `APP_AUTH=off` and an empty `APP_PASSWORD`.

> [!WARNING]
> Anyone who reaches Programarr directly then has full access, including everything it can write. Make sure that
> only the proxy can reach it:
>
> - Proxy on the Docker host: change the port to `"127.0.0.1:8796:8000"` in `docker-compose.yml`.
> - Proxy in the same Docker network: remove the port and connect the proxy to the container.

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
