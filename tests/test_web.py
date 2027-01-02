"""JSON API, images, webhooks, sign-in and the web app shell through the real FastAPI app."""
import json
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import config, db, settings
from app.posters import reviews, tasks
from tests.fakes.images import poster_for

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def client(world):
    config.SCHEDULER = False
    from app.main import create_app

    with TestClient(create_app(), headers={"X-Programarr": "1"}) as test_client:
        yield test_client
    config.APP_PASSWORD = ""


def wait_job(client, job_id, timeout=20):
    deadline = time.time() + timeout
    while time.time() < deadline:
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] not in ("queued", "running"):
            return job
        time.sleep(0.05)
    raise AssertionError("Job runs too long")


def run(client, method, url, **kwargs):
    response = client.request(method, url, **kwargs)
    assert response.status_code == 200, response.text
    return wait_job(client, response.json()["job"])


def setup_library(world, client):
    show = world.plex.add_show("Severance", 2022, "95396", "371980", seasons=[1, 2])
    world.mediux.add_show_set("95396", "Severance", 2022, "willtong93", [1, 2])
    movie = world.plex.add_movie("Dune", 2021, "438631")
    libs = client.post("/api/libraries/refresh").json()["libraries"]
    client.post("/api/libraries", json={"enabled": [lib["key"] for lib in libs]})
    job = run(client, "POST", "/api/setup/finish")
    assert job["status"] == "done", job
    return show, movie


def test_setup_then_read_endpoints(world, client):
    settings.set("setup_done", False)
    overview = client.get("/api/overview").json()
    assert overview["setup_done"] is False and overview["steps"]["plex"] and not overview["steps"]["libraries"]
    show, movie = setup_library(world, client)
    assert settings.get("setup_done")
    overview = client.get("/api/overview").json()
    facts = overview["facts"]
    assert {key: facts[key] for key in ("movies", "shows", "linked", "complete", "exclusions")} == \
        {"movies": 1, "shows": 1, "linked": 0, "complete": 0, "exclusions": 0}
    assert facts["backup_files"] == 0 and overview["flows"] == [] and overview["flow_adds"] == []
    assert [row["key"] for row in overview["schedule"]][:3] == ["sync", "setcheck", "folders"]
    assert overview["jobs"][0]["title"] == "First sync with Plex" and overview["jobs"][0]["status"] == "done"
    status = client.get("/api/status").json()
    assert status["counts"]["shows"] == 1 and status["automation"] is True and status["jobs"] == []
    library = client.get("/api/library").json()
    assert [card["title"] for card in library["cards"]] == ["Dune", "Severance"]
    assert library["filters"][0] == {"key": "all", "label": "All"} and library["libraries"]
    assert client.get("/api/library?type=show&status=unlinked&q=sev").json()["total"] == 1
    assert all(card["seasons"] is None for card in client.get("/api/library?seasons=true").json()["cards"])
    seasons = client.get("/api/library?type=show&seasons=true&q=sev").json()["cards"][0]["seasons"]
    assert [poster["id"] for poster in seasons] == [f"S:{show}:1", f"S:{show}:2"]
    assert all(client.get(poster["thumb"]).status_code == 200 for poster in seasons)
    assert client.get("/api/library?q=nothing").json()["cards"] == []
    detail = client.get(f"/api/items/{show}").json()
    assert detail["item"]["title"] == "Severance" and detail["seasons"] == 2 and detail["binding"] is None
    assert [slot["label"] for slot in detail["slots"]] == ["Show", "Season 1", "Season 2"]
    assert {link["label"] for link in detail["links"]} >= {"TMDB", "MediUX", "TheTVDB"}
    assert client.get("/api/items/nope").status_code == 404
    for path in ("/api/reviews", "/api/pending", "/api/detect/stats", "/api/history", "/api/log",
                 "/api/log?level=warning", "/api/settings", f"/api/items/{movie}"):
        assert client.get(path).status_code == 200, path
    assert client.get("/health").json()["ok"]


def test_pick_set_and_upload_through_api(world, client):
    show, movie = setup_library(world, client)
    sets = client.get(f"/api/items/{show}/sets").json()
    assert sets["sets"] and sets["sets"][0]["designer"] == "willtong93"
    assert sets["sets"][0]["complete"] is True and sets["seasons"] == [1, 2]
    job = run(client, "POST", f"/api/items/{show}/bind", json={"token": sets["sets"][0]["token"]})
    assert job["result"]["written"] == 3
    root = world.media / "tv" / "Severance (2022)"
    assert (root / "Season 02" / "Season02.jpg").exists() and (root / "show.jpg").exists()
    # Previews of the set images come through the app
    thumb = client.get(sets["sets"][0]["images"][0]["thumb"])
    assert thumb.status_code == 200 and thumb.headers["content-type"].startswith("image/")
    upload = client.post("/api/upload?kind=movie", files={"file": ("p.jpg", poster_for("mine", "MINE"), "image/jpeg")})
    assert upload.status_code == 200, upload.text
    job = run(client, "POST", f"/api/items/{movie}/apply", json={"slot": f"m:{movie}", "token": upload.json()["token"]})
    assert job["result"]["outcomes"][0]["ok"]
    assert (world.media / "movies" / "Dune (2021)" / "poster.jpg").exists()
    assert client.get(f"/img/slot/m:{movie}").headers["content-type"] == "image/jpeg"
    detail = client.get(f"/api/items/{show}").json()
    assert detail["binding"]["set_title"] == "Severance" and detail["binding"]["source_label"] == "MediUX"
    season = next(slot for slot in detail["slots"] if slot["id"] == f"S:{show}:1")
    assert season["file_name"] == "Season01.jpg" and season["folder_name"] == "Season 01"
    assert season["mode_label"] == "linked set" and season["state_text"], season
    assert detail["history"][0]["action_label"] == "Poster set"
    recent = client.get("/api/overview").json()["recent"]
    assert recent[0]["title"] == "Dune" and recent[1]["what"] == "Show and 2 seasons"
    linked = client.get("/api/library?status=linked").json()["cards"]
    assert [card["title"] for card in linked] == ["Severance"] and linked[0]["designer"] == "willtong93"


def test_tampered_tokens_and_bad_uploads(world, client):
    show, _ = setup_library(world, client)
    assert client.post(f"/api/items/{show}/apply", json={"slot": f"s:{show}", "token": "abc"}).status_code == 400
    assert client.post(f"/api/items/{show}/bind", json={"token": "abc.def"}).status_code == 400
    response = client.post(f"/api/items/{show}/apply", json={"slot": "s:999", "token": "x"})
    assert response.status_code == 400 and response.json()["detail"] == "Slot belongs to another title"
    assert client.post(f"/api/items/{show}/apply", json={"slot": "nonsense", "token": "x"}).status_code == 400
    response = client.post("/api/upload?kind=show", files={"file": ("x.txt", b"no image", "text/plain")})
    assert response.status_code == 400 and "image" in response.json()["detail"].lower()
    assert client.get("/img/ref/garbage").headers["content-type"] == "image/svg+xml"


def test_plex_and_online_tabs(world, client):
    show, movie = setup_library(world, client)
    plex = client.get(f"/api/items/{movie}/plex?slot=m:{movie}").json()
    assert plex["images"] and plex["images"][0]["selected"]
    online = client.get(f"/api/items/{show}/online?slot=S:{show}:1").json()["sources"]
    assert [source["key"] for source in online] == ["tmdb", "fanart", "tvmaze"]
    tmdb = online[0]
    assert tmdb["missing"] is None and tmdb["label"] == "TMDB" and tmdb["images"] and tmdb["error"] is None


def test_settings_keep_secrets_and_clean_lists(world, client):
    response = client.post("/api/settings", json={
        "plex_token": "",
        "poll_minutes": "30",
        "designers": [{"source": "mediux", "name": " @willtong93 "}, {"source": "x", "name": "DIIIVOY"},
                      {"source": "mediux", "name": "willtong93"}, {"name": ""}],
        "path_maps": [{"plex": "/data/media/", "local": "/media"}, {"plex": "", "local": "/x"}],
        "discord_events": {"auto": False, "season": True, "unknown": True},
        "source_order": ["tpdb"],
        "hook_token": "not changeable",
        "automation": False,
    })
    assert response.status_code == 200, response.text
    assert "hook_token" not in response.json()["saved"]
    assert settings.get("plex_token") == world.plex.token
    assert settings.get("poll_minutes") == 30 and settings.get("automation") is False
    assert settings.get("designers") == [{"source": "mediux", "name": "willtong93"}, {"source": "any", "name": "DIIIVOY"}]
    assert settings.get("path_maps") == [{"plex": "/data/media/", "local": "/media"}]
    assert settings.get("discord_events")["auto"] is False and "unknown" not in settings.get("discord_events")
    assert settings.get("source_order") == ["tpdb", "mediux"]
    assert settings.get("hook_token") != "not changeable"
    client.post("/api/settings", json={"tmdb_key": False})
    assert settings.get("tmdb_key") == ""
    assert client.post("/api/settings", json={"naming_show": "elsewhere"}).status_code == 400
    assert client.post("/api/settings", json={"archive_keep": "many"}).status_code == 400
    # Checked as a whole: one wrong value saves nothing.
    for wrong in ({"automation": "false"}, {"poll_minutes": 0}, {"poll_minutes": 2.5}, {"tpdb_delay": "nan"},
                  {"designers": {"name": "x"}}, {"discord_events": ["auto"]}, {"archive_keep": True}):
        response = client.post("/api/settings", json={"poll_minutes": 45, **wrong})
        assert response.status_code == 400, wrong
    assert settings.get("poll_minutes") == 30 and settings.get("automation") is False
    assert client.post("/api/settings", json={"poll_minutes": 2000}).json()["detail"] == \
        "poll_minutes must be between 1 and 1440"
    view = client.get("/api/settings")
    assert world.plex.token not in view.text
    values = view.json()["values"]
    assert values["plex_token"] is True and values["tmdb_key"] is False and "mediux_token" not in values
    hooks = view.json()["hooks"]
    assert hooks["sonarr"].endswith(f"/api/hooks/sonarr?token={settings.get('hook_token')}")


def test_connection_tests(world, client):
    assert client.post("/api/test/plex", json={}).json()["ok"]
    assert client.post("/api/test/mediux", json={}).json()["message"] == "MediUX is reachable"
    assert client.post("/api/test/tpdb", json={}).json()["ok"]
    assert client.post("/api/test/tmdb", json={}).json()["ok"]
    assert client.post("/api/test/discord", json={}).json()["ok"]
    assert world.discord.titles()[-1] == "Programarr is connected"
    assert len(world.discord.avatars) == 1 and world.discord.avatars[0].startswith("data:image/png;base64,")
    assert world.discord.messages[-1]["username"] == "Programarr"
    assert client.post("/api/test/discord", json={}).json()["ok"]
    assert len(world.discord.avatars) == 1  # once per webhook
    bad = client.post("/api/test/plex", json={"value": "wrong"}).json()
    assert not bad["ok"] and "token" in bad["message"].lower()
    assert client.post("/api/test/nothing", json={}).status_code == 404


def test_webhooks_need_token(world, client):
    token = settings.get("hook_token")
    assert client.post("/api/hooks/sonarr", json={"eventType": "Test"}).status_code == 403
    assert client.post("/api/hooks/sonarr?token=wrong", json={"eventType": "Test"}).status_code == 403
    response = client.post(f"/api/hooks/sonarr?token={token}", json={"eventType": "Test"})
    assert response.json()["message"] == "Programarr received the test"
    response = client.post(f"/api/hooks/radarr?token={token}",
                           json={"eventType": "Download", "movie": {"title": "Dune", "tmdbId": 438631}})
    assert response.status_code == 200
    events = db.get().query("SELECT message FROM events WHERE area='webhook'")
    assert any("Radarr Download (Dune)" in e["message"] for e in events)
    assert tasks._named[-1] == ("movie", {"tmdb_id": "438631"})
    client.post(f"/api/hooks/sonarr?token={token}",
                json={"eventType": "Download", "series": {"title": "Andor", "tvdbId": 393189, "imdbId": "tt9253284"}})
    assert tasks._named[-1] == ("show", {"tvdb_id": "393189", "imdb_id": "tt9253284"})
    response = client.post(f"/api/hooks/plex?token={token}",
                           data={"payload": '{"event": "library.new", "Metadata": {"title": "X"}}'})
    assert response.status_code == 200
    # What is no payload gets a 400; an event without work says so.
    hook = f"/api/hooks/sonarr?token={token}"
    assert client.post(hook, content=b"{broken", headers={"Content-Type": "application/json"}).status_code == 400
    assert client.post(hook, json=["Download"]).status_code == 400
    assert client.post(hook, json={"eventType": "Download", "series": ["Andor"]}).status_code == 200
    assert client.post(hook, json={"eventType": "Grab"}).json()["message"] == "Nothing to do for this event"
    assert client.post(f"/api/hooks/plex?token={token}", data={"payload": "[1]"}).status_code == 400
    assert client.post(f"/api/hooks/plex?token={token}", data={}).status_code == 400


def test_password_protects_data_but_not_the_shell_or_hooks(world, client):
    config.APP_PASSWORD = "secret"  # pragma: allowlist secret
    state = client.get("/api/auth/state").json()
    assert state == {"password_required": True, "password_missing": False, "signed_in": False,
                     "recovery": False, "version": config.VERSION}
    assert client.get("/api/status").status_code == 401
    assert client.get("/api/status").json()["detail"] == "Sign in required"
    assert client.get("/img/slot/m:1").status_code == 401
    assert client.get("/library").status_code == 200  # the web app shows its sign-in page
    token = settings.get("hook_token")
    assert client.post(f"/api/hooks/sonarr?token={token}", json={"eventType": "Test"}).status_code == 200
    bad = client.post("/api/auth/login", json={"password": "wrong"})  # pragma: allowlist secret
    assert bad.status_code == 401 and bad.json()["detail"] == "Incorrect password"
    good = client.post("/api/auth/login", json={"password": "secret"})  # pragma: allowlist secret
    assert good.status_code == 200 and good.json()["signed_in"] is True
    assert client.get("/api/status").status_code == 200
    assert "secret" not in client.cookies.get("programarr_session", "")
    config.APP_PASSWORD = "new secret"  # pragma: allowlist secret  # a new password signs every browser out
    assert client.get("/api/status").status_code == 401
    assert client.post("/api/auth/login", json={"password": "new secret"}).json()["signed_in"] is True  # pragma: allowlist secret
    assert client.post("/api/auth/logout").json()["signed_in"] is False
    assert client.get("/api/status").status_code == 401


def test_sign_in_switched_off_lets_everyone_in(world, client):
    assert config.APP_AUTH == "off" and not config.APP_PASSWORD
    state = client.get("/api/auth/state").json()
    assert state["signed_in"] is True and state["password_required"] is False
    assert client.post("/api/auth/login", json={"password": "anything"}).json()["signed_in"] is True  # pragma: allowlist secret


def test_without_password_the_app_stays_locked(world, client, monkeypatch):
    monkeypatch.setattr(config, "APP_AUTH", "")
    state = client.get("/api/auth/state").json()
    assert (state["password_required"], state["password_missing"], state["signed_in"]) == (True, True, False)
    response = client.get("/api/status")
    assert response.status_code == 401 and "APP_PASSWORD" in response.json()["detail"]
    assert client.get("/img/slot/m:1").status_code == 401
    assert client.get("/library").status_code == 200  # the web app says what to set
    assert client.post("/api/auth/login", json={"password": ""}).status_code == 403
    token = settings.get("hook_token")
    assert client.post(f"/api/hooks/sonarr?token={token}", json={"eventType": "Test"}).status_code == 200


def test_session_cookie_secure_only_over_https(world, client):
    config.APP_PASSWORD = "secret"  # pragma: allowlist secret
    plain = client.post("/api/auth/login", json={"password": "secret"})  # pragma: allowlist secret
    assert "programarr_session=" in plain.headers["set-cookie"] and "secure" not in plain.headers["set-cookie"].lower()
    https = TestClient(client.app, base_url="https://testserver", headers={"X-Programarr": "1"})
    secure = https.post("/api/auth/login", json={"password": "secret"})  # pragma: allowlist secret
    assert secure.status_code == 200 and secure.headers["set-cookie"].lower().endswith("; secure")
    assert https.get("/api/status").status_code == 200  # the browser sends it back over https


def test_proxy_headers_default_to_loopback_only():
    from uvicorn.middleware.proxy_headers import _TrustedHosts

    from app.__main__ import TRUSTED_PROXIES, forwarded_allow_ips

    assert TRUSTED_PROXIES == "127.0.0.1,::1"
    assert forwarded_allow_ips("") == TRUSTED_PROXIES
    assert forwarded_allow_ips("   ") == TRUSTED_PROXIES
    assert forwarded_allow_ips("172.28.0.2") == "172.28.0.2"
    trusted = _TrustedHosts(TRUSTED_PROXIES)
    assert all(address in trusted for address in ("127.0.0.1", "::1"))
    assert not any(
        address in trusted
        for address in ("172.18.0.4", "192.168.1.20", "10.8.0.2", "fd12::5", "203.0.113.9", "8.8.8.8")
    )


async def test_proxy_trust_direct_and_proxied_deployments(world, client):
    import httpx
    from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

    from app.__main__ import TRUSTED_PROXIES, forwarded_allow_ips
    from app.web import auth

    config.APP_PASSWORD = "secret"  # pragma: allowlist secret
    good = {"password": "secret"}  # pragma: allowlist secret
    bad = {"password": "wrong"}  # pragma: allowlist secret
    auth.reset_rate_limit()
    default_app = ProxyHeadersMiddleware(client.app, trusted_hosts=forwarded_allow_ips(""))
    explicit_app = ProxyHeadersMiddleware(client.app, trusted_hosts=forwarded_allow_ips("172.28.0.2"))

    # Direct LAN client cannot spoof X-Forwarded-For or X-Forwarded-Proto with default loopback trust.
    transport = httpx.ASGITransport(app=default_app, client=("192.168.1.20", 12345))
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver", headers={"X-Programarr": "1"}) as ac:
        for attempt in range(auth.LOGIN_IP_LIMIT):
            spoofed = {"X-Forwarded-For": f"198.51.100.{attempt + 1}", "X-Forwarded-Proto": "https"}
            resp = await ac.post("/api/auth/login", json=bad, headers=spoofed)
            assert resp.status_code == 401
            assert "strict-transport-security" not in resp.headers
        blocked = await ac.post(
            "/api/auth/login",
            json=good,
            headers={"X-Forwarded-For": "198.51.100.99", "X-Forwarded-Proto": "https"},
        )
        assert blocked.status_code == 429
        assert "strict-transport-security" not in blocked.headers

    auth.reset_rate_limit()
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver", headers={"X-Programarr": "1"}) as ac:
        ok = await ac.post("/api/auth/login", json=good, headers={"X-Forwarded-Proto": "https"})
        assert ok.status_code == 200
        assert "secure" not in ok.headers["set-cookie"].lower()
        assert "strict-transport-security" not in ok.headers

    # Loopback reverse proxy is trusted by default: client attribution, HSTS and Secure cookie apply.
    auth.reset_rate_limit()
    loopback_transport = httpx.ASGITransport(app=default_app, client=("127.0.0.1", 12345))
    async with httpx.AsyncClient(
        transport=loopback_transport, base_url="http://testserver", headers={"X-Programarr": "1"}
    ) as ac:
        proxied_a = {"X-Forwarded-For": "198.51.100.7", "X-Forwarded-Proto": "https"}
        proxied_b = {"X-Forwarded-For": "198.51.100.8", "X-Forwarded-Proto": "https"}
        for _ in range(auth.LOGIN_IP_LIMIT):
            resp = await ac.post("/api/auth/login", json=bad, headers=proxied_a)
            assert resp.status_code == 401
            assert "strict-transport-security" in resp.headers
        assert (await ac.post("/api/auth/login", json=good, headers=proxied_a)).status_code == 429
        ok = await ac.post("/api/auth/login", json=good, headers=proxied_b)
        assert ok.status_code == 200
        assert ok.headers["set-cookie"].lower().endswith("; secure")
        assert "strict-transport-security" in ok.headers

    # Explicit proxy IP is trusted while an untrusted LAN peer is still ignored.
    auth.reset_rate_limit()
    proxy_transport = httpx.ASGITransport(app=explicit_app, client=("172.28.0.2", 12345))
    async with httpx.AsyncClient(
        transport=proxy_transport, base_url="http://testserver", headers={"X-Programarr": "1"}
    ) as ac:
        ok = await ac.post(
            "/api/auth/login",
            json=good,
            headers={"X-Forwarded-For": "203.0.113.10", "X-Forwarded-Proto": "https"},
        )
        assert ok.status_code == 200
        assert ok.headers["set-cookie"].lower().endswith("; secure")
        assert "strict-transport-security" in ok.headers

    untrusted_transport = httpx.ASGITransport(app=explicit_app, client=("192.168.1.50", 12345))
    async with httpx.AsyncClient(
        transport=untrusted_transport, base_url="http://testserver", headers={"X-Programarr": "1"}
    ) as ac:
        ok = await ac.post(
            "/api/auth/login",
            json=good,
            headers={"X-Forwarded-For": "203.0.113.11", "X-Forwarded-Proto": "https"},
        )
        assert ok.status_code == 200
        assert "secure" not in ok.headers["set-cookie"].lower()
        assert "strict-transport-security" not in ok.headers
    assert TRUSTED_PROXIES == "127.0.0.1,::1"


def test_review_list_and_actions(world, client):
    show, _ = setup_library(world, client)
    review_id = reviews.add(show, "new_item", "No set from a preferred designer")
    page = client.get("/api/reviews").json()
    assert page["total"] == 1 and page["reviews"][0]["kind_label"] == "New title"
    assert page["reviews"][0]["title"] == "Severance" and page["reviews"][0]["candidates"] == []
    kinds = {kind["key"]: kind["count"] for kind in page["kinds"]}
    assert kinds["new_item"] == 1 and kinds["detect"] == 0
    assert client.get("/api/reviews?kind=detect").json()["reviews"] == []
    assert client.get(f"/api/items/{show}").json()["reviews"][0]["kind_label"] == "New title"
    assert client.post(f"/api/reviews/{review_id}/dismiss").json()["ok"]
    assert not reviews.open_items()
    assert client.post("/api/reviews/999/confirm").status_code == 404
    assert client.post("/api/reviews/confirm-all").json() == {"ok": True, "message": "Linked 0 titles", "count": 0}


def test_review_keeps_the_plex_posters(world, client):
    from app import imaging
    from tests.fakes.images import poster_for

    show, movie = setup_library(world, client)
    movie_review = reviews.add(movie, "new_item", "No set from a preferred designer")
    show_review = reviews.add(show, "new_item", "No set from a preferred designer")
    page = {r["id"]: r for r in client.get("/api/reviews").json()["reviews"]}
    plex = page[movie_review]["current"]
    assert [p["slot"] for p in plex] == [f"m:{movie}"] and plex[0]["large"].endswith("&size=large")
    assert plex[0]["file"] is False
    assert client.get(plex[0]["large"]).status_code == 200
    assert [p["label"] for p in page[show_review]["current"]] == ["Show", "S1", "S2"]
    job = run(client, "POST", f"/api/reviews/{movie_review}/keep-plex")
    assert job["status"] == "done" and job["result"]["kept"] == 1
    poster = world.media / "movies" / "Dune (2021)" / "poster.jpg"
    assert imaging.strip_stamp(poster.read_bytes()) == poster_for(f"agent-{movie}.jpg", "AGENT")
    job = run(client, "POST", f"/api/reviews/{show_review}/keep-plex")
    assert job["result"]["kept"] == 3
    assert not reviews.open_items()
    assert client.get(f"/img/slot/m:{movie}?size=large").headers["content-type"] == "image/jpeg"
    assert run(client, "POST", f"/api/reviews/{movie_review}/keep-plex")["status"] == "failed"


def test_keep_the_current_poster(world, client):
    from tests.fakes.images import poster_for

    show, movie = setup_library(world, client)
    review = reviews.add(movie, "new_item", "No set from a preferred designer")
    job = run(client, "POST", f"/api/items/{movie}/keep", json={"slot": f"m:{movie}"})
    assert job["result"]["kept"] == 1 and job["result"]["message"] == "Plex poster kept as file"
    assert (world.media / "movies" / "Dune (2021)" / "poster.jpg").exists()
    assert not reviews.open_items()
    # A file someone put in the folder: kept as it is, the review closes
    season_file = world.media / "tv" / "Severance (2022)" / "Season 01" / "Season01.jpg"
    season_file.write_bytes(poster_for("by-hand"))
    run(client, "POST", f"/api/items/{show}/rescan")
    review = reviews.add(show, "new_season", "No set", season=1)
    current = {p["slot"]: p for p in client.get("/api/reviews").json()["reviews"][0]["current"]}
    assert current[f"S:{show}:1"]["file"] is True
    job = run(client, "POST", f"/api/reviews/{review}/keep-plex")
    assert job["result"]["kept"] == 1 and not reviews.open_items()
    assert season_file.read_bytes() == poster_for("by-hand")
    job = run(client, "POST", f"/api/items/{show}/keep", json={"slot": f"S:{show}:1"})
    assert job["result"]["message"] == "File kept"


def test_new_title_review_offers_signed_sets(world, client):
    show, _ = setup_library(world, client)
    run(client, "POST", f"/api/items/{show}/retry")
    review = client.get("/api/reviews?kind=new_item").json()["reviews"]
    if review:  # the preferred designer's complete set is taken without asking
        candidate = review[0]["candidates"][0]
        assert candidate["token"] and candidate["images"][0]["thumb"].startswith("/img/ref/")
    else:
        assert client.get(f"/api/items/{show}").json()["binding"]["designer"] == "willtong93"


def test_large_preview_of_a_set_image(world, client):
    import io

    from PIL import Image

    show, _ = setup_library(world, client)
    image = client.get(f"/api/items/{show}/sets").json()["sets"][0]["images"][0]
    assert image["large"] == image["thumb"] + "?size=large"
    response = client.get(image["large"])
    assert response.headers["content-type"] == "image/jpeg"
    assert Image.open(io.BytesIO(response.content)).width <= 720
    assert client.get(image["large"]).content == response.content
    assert client.get("/img/ref/garbage?size=large").headers["content-type"] == "image/svg+xml"


def test_pending_list_and_dismiss(world, client):
    show, _ = setup_library(world, client)
    world.plex.add_season(show, 3)
    sets = client.get(f"/api/items/{show}/sets").json()
    run(client, "POST", f"/api/items/{show}/bind", json={"token": sets["sets"][0]["token"]})
    run(client, "POST", "/api/sync")
    rows = client.get("/api/pending").json()["rows"]
    assert rows and rows[0]["season"] == 3 and rows[0]["pending"] and rows[0]["set_title"] == "Severance"
    assert client.get("/api/status").json()["counts"]["pending"] == 1
    response = client.post(f"/api/items/{show}/slots/dismiss", json={"slot": f"S:{show}:3"})
    assert response.status_code == 200
    rows = client.get("/api/pending").json()["rows"]
    assert rows[0]["pending"] is False


def test_poster_without_a_number_is_picked_by_hand(world, client):
    show = world.plex.add_show("The Terror", 2018, "75191", "322191", seasons=[1, 2, 3, 4])
    world.mediux.add_show_set("75191", "The Terror", 2018, "fwlolx", [1, 2, 3])
    world.mediux.drop_season("75191", 3)
    setup_library(world, client)
    linked = client.get(f"/api/items/{show}/sets").json()["sets"][0]
    run(client, "POST", f"/api/items/{show}/bind", json={"token": linked["token"]})
    hint = "The set has a season poster without a number. Select it manually."
    assert [(row["season"], row["note"]) for row in client.get("/api/pending").json()["rows"]] == [(3, hint), (4, hint)]
    image = next(image for image in linked["images"] if image["kind"] == "season" and image["season"] is None)
    run(client, "POST", f"/api/items/{show}/apply", json={"slot": f"S:{show}:3", "token": image["token"]})
    # It counts as season 3 of the set from now on, and the check leaves it alone.
    job = run(client, "POST", f"/api/items/{show}/check")
    assert job["result"]["applied"] == 0 and job["result"]["waiting"] == 1
    assert [(row["season"], row["note"]) for row in client.get("/api/pending").json()["rows"]] == [(4, None)]
    assert db.get().scalar("SELECT mode FROM slots WHERE id=?", (f"S:{show}:3",)) == "set"
    assert client.get(f"/api/items/{show}/sets").json()["sets"][0]["covers"] == [1, 2, 3]


def test_restore_from_history(world, client):
    show, movie = setup_library(world, client)
    folder = world.media / "movies" / "Dune (2021)"
    (folder / "poster.jpg").write_bytes(poster_for("first", "ONE"))
    upload = client.post("/api/upload?kind=movie", files={"file": ("p.jpg", poster_for("second", "TWO"), "image/jpeg")})
    run(client, "POST", f"/api/items/{movie}/apply", json={"slot": f"m:{movie}", "token": upload.json()["token"]})
    history = client.get("/api/history").json()
    archived = next(row for row in history["rows"] if row["archived"])
    assert history["pages"] == 1 and archived["title"] == "Dune"
    assert client.get(archived["archived"]).headers["content-type"] == "image/jpeg"
    job = run(client, "POST", f"/api/history/{archived['id']}/restore")
    assert job["result"]["outcomes"][0]["ok"]
    from app import imaging

    assert imaging.strip_stamp((folder / "poster.jpg").read_bytes()) == poster_for("first", "ONE")
    assert Path(db.get().scalar("SELECT file FROM slots WHERE id=?", (f"m:{movie}",))).name == "poster.jpg"
    assert client.post("/api/history/9999/restore").status_code == 404


def test_api_changes_need_the_header(world, client):
    response = client.post("/api/sync", headers={"X-Programarr": ""})
    assert response.status_code == 403 and "X-Programarr" in response.json()["detail"]
    token = settings.get("hook_token")
    plain = TestClient(client.app)
    assert plain.post(f"/api/hooks/sonarr?token={token}", json={"eventType": "Test"}).status_code == 200
    assert plain.get("/api/status").status_code == 200
    assert plain.post("/api/auth/login", json={"password": "x"}).status_code == 403


def test_complete_show_in_library_and_details(world, client):
    world.tvmaze.shows["371980"] = "4242"
    world.tvmaze.status["371980"] = "Ended"
    show, movie = setup_library(world, client)
    sets = client.get(f"/api/items/{show}/sets").json()
    assert sets["sets"][0]["covers"] == [1, 2] and sets["sets"][0]["has_main"]
    run(client, "POST", f"/api/items/{show}/bind", json={"token": sets["sets"][0]["token"]})
    run(client, "POST", "/api/sync")
    complete = client.get("/api/library?status=complete").json()["cards"]
    assert [card["title"] for card in complete] == ["Severance"] and complete[0]["complete"]
    assert client.get("/api/library?status=unlinked&type=show").json()["cards"] == []
    detail = client.get(f"/api/items/{show}").json()
    assert detail["complete"] and detail["item"]["show_status"] == "ended"
    assert client.get("/api/overview").json()["facts"]["complete"] == 1
    assert client.get("/api/detect/stats").json()["complete"] == 1


def test_match_existing_stats_and_job(world, client):
    show, _ = setup_library(world, client)
    (world.media / "tv" / "Severance (2022)" / "poster.jpg").write_bytes(poster_for("own", "OWN"))
    run(client, "POST", "/api/rescan")
    stats = client.get("/api/detect/stats").json()
    assert stats["shows"] == 1 and stats["job"] is None
    job = run(client, "POST", "/api/detect?scope=shows")
    assert job["result"]["checked"] == 1
    stats = client.get("/api/detect/stats").json()
    assert stats["job"]["id"] == job["id"] and stats["job"]["status"] == "done"
    assert client.post("/api/detect?scope=everything").status_code == 400


def test_web_app_shell_and_assets(world, client, tmp_path, monkeypatch):
    from app import main

    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<!doctype html><title>Programarr</title><div id=root></div>")
    (dist / "assets" / "app-1234.js").write_text("console.log(1)")
    (dist / "favicon.svg").write_text("<svg/>")
    monkeypatch.setattr(main, "DIST_DIR", dist)
    for path in ("/", "/library", "/item/123", "/settings/plex"):
        response = client.get(path)
        assert response.status_code == 200 and "<div id=root>" in response.text, path
        assert response.headers["cache-control"] == "no-cache"
    asset = client.get("/assets/app-1234.js")
    assert asset.status_code == 200 and "immutable" in asset.headers["cache-control"]
    assert client.get("/favicon.svg").status_code == 200
    assert client.get("/assets/missing.js").status_code == 404
    assert client.get("/api/nothing").status_code == 404 and client.get("/api/nothing").json()["detail"]
    assert client.get("/img/nothing").status_code == 404
    assert client.get("/../secret.key").status_code in (200, 404)
    assert "secret" not in client.get("/%2e%2e/secret.key").text


def test_openapi_file_is_current(client):
    """The web app's TypeScript types come from frontend/openapi.json; regenerate it after API changes."""
    committed = json.loads((ROOT / "frontend" / "openapi.json").read_text())
    assert committed == client.app.openapi(), "Run: python -m app.openapi > frontend/openapi.json"


def test_settings_and_connection_tests_protect_secrets_and_urls(world, client):
    from app import arr
    from app.posters import views

    fixed = ("mediux_api", "mediux_site", "tpdb_base", "tmdb_api", "tmdb_image",
             "fanart_api", "tvmaze_api", "mdblist_api", "trakt_api", "flixpatrol_base")
    before = {key: settings.get(key) for key in fixed}
    saved = client.post("/api/settings", json={key: "https://evil.test" for key in fixed})
    assert saved.status_code == 200 and saved.json()["saved"] == []
    assert {key: settings.get(key) for key in fixed} == before

    for key in ("plex_url", "radarr_external_url", "base_url", "discord_webhook"):
        for bad_url in ("javascript:alert(1)", "data:text/html,x", "ftp://example.com"):
            assert client.post("/api/settings", json={key: bad_url}).status_code == 400, (key, bad_url)

    # Changing a service URL to another origin without a new secret clears the stored secret.
    world.fill_lists()
    assert settings.get("plex_token") and settings.get("radarr_key") and settings.get("sonarr_key")
    assert settings.get("tautulli_key") and settings.get("tracearr_key")
    res = client.post("/api/settings", json={"plex_url": "https://other.test:32400"}).json()
    assert set(res["saved"]) == {"plex_url", "plex_token"} and settings.get("plex_token") == ""
    res = client.post("/api/settings", json={"radarr_url": ""}).json()
    assert set(res["saved"]) == {"radarr_url", "radarr_key"} and settings.get("radarr_key") == ""
    res = client.post("/api/settings", json={"sonarr_url": "http://sonarr.test:8989/sonarr"}).json()
    assert res["saved"] == ["sonarr_url"] and settings.get("sonarr_key")
    res = client.post("/api/settings", json={"tautulli_url": "https://tautulli2.test", "tautulli_key": "new-key"}).json()
    assert set(res["saved"]) == {"tautulli_url", "tautulli_key"} and settings.get("tautulli_key") == "new-key"

    # Connection tests refuse cross-origin secret fallback and non-http(s) addresses.
    settings.set("plex_url", "https://plex.test")
    settings.set("plex_token", world.plex.token)
    world.router.log.clear()
    for what, secret_label in (("plex", "token"), ("sonarr", "API key"),
                               ("tautulli", "API key"), ("tracearr", "API key")):
        out = client.post(f"/api/test/{what}", json={"extra": "https://evil.test"}).json()
        assert out == {"ok": False, "message": f"Enter the {secret_label} again to test a different address"}
    assert not any("evil.test" in line for line in world.router.log)
    for what, payload in (
        ("plex", {"extra": "javascript:alert(1)", "value": "tok"}),
        ("flaresolverr", {"value": "javascript:alert(1)"}),
        ("discord", {"value": "ftp://evil.test/hook"}),
    ):
        assert client.post(f"/api/test/{what}", json=payload).json() == {
            "ok": False, "message": "Address must start with http:// or https://"}

    # Link builders drop unsafe URLs.
    settings.set("mediux_site", "javascript:alert(1)")
    links = views.external_links({"type": "movie", "tmdb_id": "1", "tpdb_url": "javascript:alert(2)"})
    assert [link["label"] for link in links] == ["TMDB"]
    settings.set("radarr_external_url", "javascript:alert(3)")
    settings.set("radarr_url", "http://radarr.test:7878")
    assert arr.link_base("radarr") == "http://radarr.test:7878"
    settings.set("radarr_url", "javascript:alert(4)")
    assert arr.link_base("radarr") == ""

    # Equivalent Unicode/Punycode hostnames keep the stored secret; genuine host changes clear it.
    from app import util

    assert util.same_origin("https://bücher.test", "https://xn--bcher-kva.test") is True
    assert util.same_origin("https://bücher.test", "https://other.test") is False
    assert util.safe_http_url("http://trusted.test\\@evil.test") is None
    assert client.post("/api/settings", json={"plex_url": "http://trusted.test\\@evil.test"}).status_code == 400
    settings.set("plex_url", "https://bücher.test")
    settings.set("plex_token", world.plex.token)
    res = client.post("/api/settings", json={"plex_url": "https://xn--bcher-kva.test"}).json()
    assert res["saved"] == ["plex_url"] and settings.get("plex_token") == world.plex.token
    res = client.post("/api/settings", json={"plex_url": "https://other.test"}).json()
    assert set(res["saved"]) == {"plex_url", "plex_token"} and settings.get("plex_token") == ""


def test_login_rate_limits_per_ip_and_globally(world, client, monkeypatch, caplog):
    import asyncio
    import logging
    from types import SimpleNamespace

    from fastapi import HTTPException

    from app.web import auth
    from app.web.schemas import LoginBody

    clock = [1000.0]
    real_sleep = asyncio.sleep

    async def no_sleep(_seconds):
        return None

    config.APP_PASSWORD = "secret"  # pragma: allowlist secret
    auth.reset_rate_limit()
    monkeypatch.setattr(auth, "_now", lambda: clock[0])
    monkeypatch.setattr(auth.asyncio, "sleep", no_sleep)
    try:
        with caplog.at_level(logging.WARNING, logger="programarr"):
            for _ in range(auth.LOGIN_IP_LIMIT):
                res = client.post("/api/auth/login", json={"password": "wrong"})  # pragma: allowlist secret
                assert res.status_code == 401
        assert any("Sign-in rate limit reached for" in rec.message for rec in caplog.records)
        blocked = client.post("/api/auth/login", json={"password": "secret"})  # pragma: allowlist secret
        assert blocked.status_code == 429
        assert blocked.headers["retry-after"] == str(int(auth.LOGIN_WINDOW))
        assert "Too many failed sign-in attempts" in blocked.json()["detail"]

        # Window expiry allows login again without resetting state.
        clock[0] += auth.LOGIN_WINDOW + 1
        assert client.post("/api/auth/login", json={"password": "secret"}).status_code == 200  # pragma: allowlist secret

        # A successful login clears that IP's failure count.
        for _ in range(auth.LOGIN_IP_LIMIT - 1):
            assert client.post("/api/auth/login", json={"password": "wrong"}).status_code == 401  # pragma: allowlist secret
        ok = client.post("/api/auth/login", json={"password": "secret"})  # pragma: allowlist secret
        assert ok.status_code == 200 and ok.json()["signed_in"] is True
        for _ in range(auth.LOGIN_IP_LIMIT):
            assert client.post("/api/auth/login", json={"password": "wrong"}).status_code == 401  # pragma: allowlist secret
        assert client.post("/api/auth/login", json={"password": "secret"}).status_code == 429  # pragma: allowlist secret

        # Concurrent requests cannot bypass the limit because failures are recorded before sleeping.
        auth.reset_rate_limit()

        async def slow_sleep(_seconds):
            await real_sleep(0.05)

        monkeypatch.setattr(auth.asyncio, "sleep", slow_sleep)

        async def burst():
            req = SimpleNamespace(client=SimpleNamespace(host="203.0.113.10"), session={}, cookies={},
                                  url=SimpleNamespace(scheme="http"))
            resp = SimpleNamespace(set_cookie=lambda *a, **kw: None)
            body = LoginBody(password="wrong")  # pragma: allowlist secret
            return await asyncio.gather(*(auth.login(req, resp, body) for _ in range(auth.LOGIN_IP_LIMIT + 5)),
                                        return_exceptions=True)

        outcomes = asyncio.run(burst())
        assert all(isinstance(exc, HTTPException) for exc in outcomes)
        statuses = sorted(exc.status_code for exc in outcomes)
        assert statuses == [401] * auth.LOGIN_IP_LIMIT + [429] * 5

        # IPv6 addresses are grouped by /64 so rotating host bits cannot multiply guesses.
        monkeypatch.setattr(auth.asyncio, "sleep", no_sleep)
        auth.reset_rate_limit()
        for host_part in range(1, auth.LOGIN_IP_LIMIT + 1):
            auth._record_failure(auth._client_key(f"2001:db8:1:2::{host_part}"), clock[0])
        assert auth._retry_after(auth._client_key("2001:db8:1:2::99"), clock[0]) is not None
        assert auth._retry_after(auth._client_key("2001:db8:1:3::1"), clock[0]) is None

        # Known-browser cookie lets a previously signed-in browser skip the global cap (not its own IP cap).
        auth.reset_rate_limit()
        caplog.clear()
        assert client.post("/api/auth/login", json={"password": "secret"}).status_code == 200  # pragma: allowlist secret
        assert auth.KNOWN_COOKIE in client.cookies
        assert client.post("/api/auth/logout").status_code == 200
        assert auth.KNOWN_COOKIE in client.cookies
        with caplog.at_level(logging.WARNING, logger="programarr"):
            for i in range(auth.LOGIN_GLOBAL_LIMIT):
                auth._record_failure(f"198.51.100.{i}", clock[0])
        assert any("Global sign-in rate limit reached" in rec.message for rec in caplog.records)
        fresh = TestClient(client.app, headers={"X-Programarr": "1"})
        global_blocked = fresh.post("/api/auth/login", json={"password": "secret"})  # pragma: allowlist secret
        assert global_blocked.status_code == 429 and int(global_blocked.headers["retry-after"]) >= 1
        assert client.post("/api/auth/login", json={"password": "secret"}).status_code == 200  # pragma: allowlist secret
        # Even a known browser is still limited by its own per-IP cap.
        for _ in range(auth.LOGIN_IP_LIMIT):
            assert client.post("/api/auth/login", json={"password": "wrong"}).status_code == 401  # pragma: allowlist secret
        assert client.post("/api/auth/login", json={"password": "secret"}).status_code == 429  # pragma: allowlist secret
        clock[0] += auth.LOGIN_WINDOW + 1
        assert fresh.post("/api/auth/login", json={"password": "secret"}).status_code == 200  # pragma: allowlist secret

        # Over HTTPS the known-browser cookie also gets the Secure flag.
        https = TestClient(client.app, base_url="https://testserver", headers={"X-Programarr": "1"})
        secure_login = https.post("/api/auth/login", json={"password": "secret"})  # pragma: allowlist secret
        assert secure_login.status_code == 200
        set_cookies = [v.lower() for k, v in secure_login.headers.multi_items() if k.lower() == "set-cookie"]
        known_cookies = [v for v in set_cookies if v.startswith(f"{auth.KNOWN_COOKIE}=")]
        assert known_cookies and "secure" in known_cookies[0] and "httponly" in known_cookies[0]
    finally:
        auth.reset_rate_limit()


def test_security_headers_and_hsts(world, client):
    config.APP_PASSWORD = ""
    responses = [
        client.get("/api/auth/state"),
        client.get("/health"),
        client.get("/"),
        client.post("/api/sync", headers={"X-Programarr": ""}),
    ]
    config.APP_PASSWORD = "secret"  # pragma: allowlist secret
    responses.append(client.get("/api/status"))
    for response in responses:
        assert response.headers["x-content-type-options"] == "nosniff"
        assert response.headers["referrer-policy"] == "same-origin"
        assert response.headers["x-frame-options"] == "DENY"
        csp = response.headers["content-security-policy"]
        for directive in ("default-src 'self'", "script-src 'self'", "object-src 'none'",
                          "base-uri 'self'", "form-action 'self'", "frame-ancestors 'none'"):
            assert directive in csp
        script_src = next(part.strip() for part in csp.split(";") if part.strip().startswith("script-src"))
        assert "'unsafe-inline'" not in script_src
        assert "strict-transport-security" not in response.headers

    config.APP_PASSWORD = ""
    docs = client.get("/api/docs")
    assert docs.status_code == 200
    assert docs.headers["x-frame-options"] == "DENY"
    assert "https://cdn.jsdelivr.net" in docs.headers["content-security-policy"]
    assert "frame-ancestors 'none'" in docs.headers["content-security-policy"]
    assert "strict-transport-security" not in docs.headers

    https = TestClient(client.app, base_url="https://testserver", headers={"X-Programarr": "1"})
    for path in ("/api/auth/state", "/"):
        response = https.get(path)
        assert response.headers["strict-transport-security"] == "max-age=86400"
        assert response.headers["x-frame-options"] == "DENY"
        assert "content-security-policy" in response.headers


def test_webhooks_accept_header_tokens_and_rate_limit_failures(world, client, monkeypatch, caplog):
    import logging

    from app.web import auth, hooks

    token = settings.get("hook_token")
    clock = [2000.0]
    hooks.reset_rate_limit()
    monkeypatch.setattr(hooks, "_now", lambda: clock[0])
    try:
        # Header-based tokens work without exposing ?token= in the query string.
        assert client.post("/api/hooks/sonarr", headers={"X-Programarr-Token": token},
                           json={"eventType": "Test"}).status_code == 200
        assert client.post("/api/hooks/radarr", headers={"Authorization": f"Bearer {token}"},
                           json={"eventType": "Test"}).status_code == 200

        # Empty stored hook_token never accepts requests.
        settings.set("hook_token", "")
        assert client.post("/api/hooks/sonarr", headers={"X-Programarr-Token": "anything"},
                           json={"eventType": "Test"}).status_code == 403
        settings.set("hook_token", token)
        hooks.reset_rate_limit()

        # Credential precedence: X-Programarr-Token > Authorization: Bearer > ?token=.
        hooks.reset_rate_limit()
        assert client.post(f"/api/hooks/sonarr?token={token}",
                           headers={"Authorization": "Bearer unrelated"},
                           json={"eventType": "Test"}).status_code == 403
        assert client.post("/api/hooks/sonarr",
                           headers={"X-Programarr-Token": token, "Authorization": "Bearer unrelated"},
                           json={"eventType": "Test"}).status_code == 200
        assert client.post(f"/api/hooks/sonarr?token={token}",
                           headers={"X-Programarr-Token": "wrong"},
                           json={"eventType": "Test"}).status_code == 403

        # Non-ASCII token is treated as a normal 403 and counts as one failure.
        hooks.reset_rate_limit()
        res = client.post("/api/hooks/sonarr", params={"token": "töken"}, json={"eventType": "Test"})
        assert res.status_code == 403
        assert sum(len(bucket) for bucket in hooks._failures_by_ip.values()) == 1

        # Valid calls do not clear earlier failures inside the rolling window.
        hooks.reset_rate_limit()
        for _ in range(hooks.HOOK_IP_LIMIT - 1):
            assert client.post("/api/hooks/sonarr?token=wrong", json={"eventType": "Test"}).status_code == 403
        assert client.post(f"/api/hooks/sonarr?token={token}", json={"eventType": "Test"}).status_code == 200
        assert client.post("/api/hooks/sonarr?token=wrong", json={"eventType": "Test"}).status_code == 403
        assert client.post(f"/api/hooks/sonarr?token={token}", json={"eventType": "Test"}).status_code == 429

        # Repeated invalid tokens trigger 429 with Retry-After and log a warning.
        hooks.reset_rate_limit()
        with caplog.at_level(logging.WARNING, logger="programarr"):
            for _ in range(hooks.HOOK_IP_LIMIT):
                res = client.post("/api/hooks/sonarr?token=wrong", json={"eventType": "Test"})
                assert res.status_code == 403
        assert any("Webhook rate limit reached for" in rec.message for rec in caplog.records)
        blocked = client.post("/api/hooks/sonarr", headers={"X-Programarr-Token": token},
                              json={"eventType": "Test"})
        assert blocked.status_code == 429
        assert blocked.headers["retry-after"] == str(int(hooks.HOOK_WINDOW))

        # Window expiry clears the block and allows valid header authentication again.
        clock[0] += hooks.HOOK_WINDOW + 1
        assert client.post("/api/hooks/sonarr", headers={"X-Programarr-Token": token},
                           json={"eventType": "Test"}).status_code == 200

        # IPv6 addresses are grouped by /64 prefix.
        hooks.reset_rate_limit()
        for host_part in range(1, hooks.HOOK_IP_LIMIT + 1):
            hooks._record_failure(auth._client_key(f"2001:db8:a:b::{host_part}"), clock[0])
        assert hooks._retry_after(auth._client_key("2001:db8:a:b::99"), clock[0]) is not None
        assert hooks._retry_after(auth._client_key("2001:db8:a:c::1"), clock[0]) is None
    finally:
        hooks.reset_rate_limit()
