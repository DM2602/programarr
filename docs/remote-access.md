[← Programarr](../README.md)

# Remote access and webhooks

[HTTPS](#https) · [Sign-in through a proxy](#sign-in-through-a-proxy) · [Webhooks](#webhooks)

## HTTPS

Use HTTPS when Programarr is reachable from outside. The session cookie then gets the **Secure** flag and responses
include `Strict-Transport-Security` (HSTS).

Programarr accepts the forwarded scheme and client IP from proxies on the same machine and in private networks. Set
`FORWARDED_ALLOW_IPS` in `.env` to the addresses or networks of your proxies to narrow this down. Sign-in rate limiting
tracks client IP addresses, so keeping `FORWARDED_ALLOW_IPS` matched to your proxy ensures visitors do not share a
single limit.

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
- The addresses contain a secret token. If you create a new one in Programarr, update the address in each service.
