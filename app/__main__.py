"""python -m app: start Programarr with uvicorn (one worker; jobs and SQLite share the process)."""
import os

import uvicorn

# Proxies whose X-Forwarded-Proto and X-Forwarded-For count: only loopback by default.
# FORWARDED_ALLOW_IPS replaces the list (explicit proxy address, network, or *).
TRUSTED_PROXIES = "127.0.0.1,::1"


def forwarded_allow_ips(value: str | None = None) -> str:
    raw = os.environ.get("FORWARDED_ALLOW_IPS") if value is None else value
    cleaned = (raw or "").strip()
    return cleaned or TRUSTED_PROXIES


def main() -> None:
    port = int(os.environ.get("PROGRAMARR_INTERNAL_PORT", "8000"))
    uvicorn.run("app.main:app", host="0.0.0.0", port=port, workers=1, proxy_headers=True,
                forwarded_allow_ips=forwarded_allow_ips(),
                log_level=os.environ.get("PROGRAMARR_LOG_LEVEL", "info").lower(), access_log=False)


if __name__ == "__main__":
    main()
