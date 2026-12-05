"""python -m app: start Programarr with uvicorn (one worker; jobs and SQLite share the process)."""
import os

import uvicorn

# Proxies whose X-Forwarded-Proto and X-Forwarded-For count: the own machine and private networks (a proxy in
# the home network, Docker, Pangolin's Newt). FORWARDED_ALLOW_IPS replaces the list (addresses, networks, or *).
TRUSTED_PROXIES = "127.0.0.1,::1,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,fc00::/7"


def main() -> None:
    port = int(os.environ.get("PROGRAMARR_INTERNAL_PORT", "8000"))
    uvicorn.run("app.main:app", host="0.0.0.0", port=port, workers=1, proxy_headers=True,
                forwarded_allow_ips=os.environ.get("FORWARDED_ALLOW_IPS") or TRUSTED_PROXIES,
                log_level=os.environ.get("PROGRAMARR_LOG_LEVEL", "info").lower(), access_log=False)


if __name__ == "__main__":
    main()
