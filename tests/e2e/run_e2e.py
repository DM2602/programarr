"""Browser run against simulated services: python tests/e2e/run_e2e.py [--keep] [--shots DIR]

Starts Programarr with the demo library (tests/demo.py) and clicks through the main
flows with Playwright (Chromium or Chrome; path via PROGRAMARR_CHROME). The web app
must be built first (cd frontend && npm run build). With --keep the instance keeps
running afterwards (http://127.0.0.1:8795).
"""
from __future__ import annotations

import argparse
import asyncio
import io
import json
import logging
import os
import re
import sqlite3
import sys
import tempfile
import threading
import time
from contextlib import closing
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

PORT = 8795
BASE = f"http://127.0.0.1:{PORT}"
MAIN_PAGES = ("/", "/library", "/review", "/pending", "/match", "/overlays", "/history", "/lists", "/lists/matches",
              "/lists/exclusions", "/flows", "/flows/history", "/collections", "/collections?tab=smart",
              "/collections?tab=franchises", "/collections?tab=other", "/collections/queue", "/logs",
              "/settings/plex", "/settings/lists", "/settings/services", "/settings/database")


def png(color: tuple[int, int, int]) -> bytes:
    from PIL import Image

    out = io.BytesIO()
    Image.new("RGB", (600, 900), color).save(out, "PNG")
    return out.getvalue()


def wait_for(condition, timeout: float = 20.0, what: str = "condition"):
    deadline = time.time() + timeout
    while time.time() < deadline:
        value = condition()
        if value:
            return value
        time.sleep(0.1)
    raise AssertionError(f"Timed out waiting for {what}")


def start_server(data_root: Path):
    os.environ["PROGRAMARR_DATA_DIR"] = str(data_root / "data")
    os.environ["PROGRAMARR_SCHEDULER"] = "0"
    (data_root / "data").mkdir(parents=True, exist_ok=True)
    from app import config, db, http, settings
    from tests.demo import build
    from tests.fakes.world import World

    if not (ROOT / "app" / "web" / "dist" / "index.html").exists():
        raise SystemExit("The web app is not built: cd frontend && npm run build")
    config.set_data_dir(data_root / "data")
    config.SCHEDULER = False
    config.APP_AUTH = "off"
    config.ensure_dirs()
    db.init(data_root / "data" / "programarr.db")
    settings.reset_cache()
    world = World(data_root)
    http.set_transport(world.router)
    world.configure()
    asyncio.run(build(world))

    return world, *serve()


def serve():
    """Runs the app in a thread, until it is told to exit."""
    import uvicorn

    from app.main import app

    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=PORT, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.1)
    return server, thread


def stop(server, thread) -> None:
    server.should_exit = True
    thread.join(timeout=10)


class Steps:
    def __init__(self, shots: Path | None):
        self.done = 0
        self.shots = shots

    def ok(self, text: str, page=None) -> None:
        self.done += 1
        print(f"  ✓ {self.done:2d} {text}")
        if self.shots and page is not None:
            self.shots.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(self.shots / f"{self.done:02d}.png"), full_page=True)


def goto(page, path: str) -> None:
    page.goto(BASE + path)
    page.wait_for_load_state("networkidle")


def settled(locator) -> dict:
    """The element's box once it stops moving (the canvas may still pan)."""
    box = locator.bounding_box()
    for _ in range(30):
        time.sleep(0.1)
        again = locator.bounding_box()
        if again == box:
            return box
        box = again
    return box


def drag(page, source, target) -> None:
    """Drag with the mouse from one element to another (React Flow connections)."""
    start, end = settled(source), settled(target)
    page.mouse.move(start["x"] + start["width"] / 2, start["y"] + start["height"] / 2)
    page.mouse.down()
    page.mouse.move(end["x"] + end["width"] / 2, end["y"] + end["height"] / 2, steps=15)
    page.mouse.up()


def run_browser(world, running: list, keep: bool, shots: Path | None) -> int:
    """running: the server and its thread, replaced when a step starts the app again."""
    from PIL import Image
    from playwright.sync_api import sync_playwright

    from app import db

    def key_of(title: str) -> str:
        return db.get().scalar("SELECT key FROM items WHERE title=?", (title,))

    def binding_of(key: str):
        return db.get().one("SELECT * FROM bindings WHERE item_key=?", (key,))

    steps = Steps(shots)
    chrome = os.environ.get("PROGRAMARR_CHROME") or ("/usr/bin/google-chrome" if Path("/usr/bin/google-chrome").exists() else None)
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=chrome, args=["--no-sandbox"]) if chrome else p.chromium.launch()
        page = browser.new_page(viewport={"width": 1360, "height": 900})
        errors: list[str] = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))

        # 1
        goto(page, "/")
        page.wait_for_selector("[data-testid=todo] a")
        assert page.locator("[data-testid=todo] a").count() >= 2
        assert page.locator(".recent-card").count() >= 3
        steps.ok("Dashboard with open items and recently set posters", page)

        # 2
        goto(page, "/library?status=unlinked")
        page.wait_for_selector(".title-card")
        titles = page.locator(".title-card").evaluate_all("els => els.map(e => e.dataset.title)")
        assert "Slow Horses" in titles and "Severance" not in titles, titles
        page.fill("#global-search", "slow")
        page.press("#global-search", "Enter")
        wait_for(lambda: page.locator(".title-card").count() == 1, what="search result")
        assert page.locator(".title-card").first.get_attribute("data-title") == "Slow Horses"
        steps.ok("Library: filter Not linked and search", page)

        goto(page, "/library")
        kinds = page.get_by_role("group", name="Type", exact=True)
        views = page.get_by_role("group", name="View", exact=True)
        assert views.count() == 0
        kinds.get_by_text("Shows", exact=True).click()
        assert views.get_by_text("Shows", exact=True).get_attribute("aria-pressed") == "true"
        # Among shows the badge on the poster tells the status; the filter stays when switching to the seasons.
        severance = page.locator(".title-card[data-title='Severance']")
        severance.get_by_text("Ended", exact=True).wait_for()
        page.select_option("#show-status", "ended")
        page.locator(".title-card[data-title='Slow Horses']").wait_for(state="detached")
        assert severance.count() == 1 and severance.get_by_text("Show", exact=True).count() == 0
        steps.ok("Library: shows with their status, only ended ones", page)
        views.get_by_text("Seasons", exact=True).click()
        rows = page.get_by_test_id("season-rows")
        rows.locator("section", has_text="Severance").get_by_text("Ended", exact=True).wait_for()
        assert page.input_value("#show-status") == "ended" and rows.locator("section", has_text="Slow Horses").count() == 0
        page.select_option("#show-status", "")
        row = rows.locator("section", has_text="Slow Horses")
        row.get_by_text("Season 1", exact=True).wait_for()
        row.locator("[data-action=pick-set]").click()
        page.wait_for_selector(".picker[data-open] .set-block")
        page.keyboard.press("Escape")
        page.wait_for_selector(".picker", state="detached")
        kinds.get_by_text("All", exact=True).click()
        views.wait_for(state="detached")
        kinds.get_by_text("Shows", exact=True).click()
        page.wait_for_selector(".title-card")
        assert views.get_by_text("Shows", exact=True).get_attribute("aria-pressed") == "true"
        steps.ok("Season rows, direct set picker and default show view", page)

        # 3
        bear = key_of("The Bear")
        goto(page, f"/item/{bear}")
        page.click(f"button.pick[data-slot='S:{bear}:2']")
        page.wait_for_selector(".picker[data-open] .set-block")
        first_set = page.locator(".picker .set-block").first
        assert first_set.locator(".image-choice[data-match]").count() == 1
        assert first_set.locator(".image-choice[data-match]").inner_text().strip() == "S2"
        assert page.locator(".picker .image-choice[disabled]").count() == 0
        page.keyboard.press("Escape")
        page.wait_for_selector(".picker", state="detached")
        page.click(f"button.pick[data-slot='S:{bear}:3']")
        page.wait_for_selector(".picker[data-open] .set-block")
        coverage = page.locator(".picker .set-block .coverage").first
        assert "Season 3" in coverage.get_attribute("aria-label")
        assert coverage.locator("[data-season='3']").get_attribute("data-has") == "false"
        steps.ok("Picker highlights the matching image, the set shows the missing season", page)

        # 4
        page.click(".picker [data-tab=file]")
        page.set_input_files("#upload-input", files=[{"name": "s3.png", "mimeType": "image/png", "buffer": png((200, 40, 40))}])
        page.wait_for_selector(".picker .chosen img")
        page.click(".picker [data-action=apply-image]")
        season_root = world.media / "tv" / "The Bear (2022)" / "Season 03"

        def season3_file():
            return next((p for p in season_root.iterdir() if p.name.lower().startswith("season03")), None)

        wait_for(season3_file, what="season 3 poster file")
        wait_for(lambda: world.plex.selected_is_local(world.plex.season_key(bear, 3)), what="Plex showing the file")
        page.wait_for_selector(f".slot-card[data-slot='S:{bear}:3'] >> text=Season03")
        steps.ok("Uploaded file: season 3 is in the folder and Plex shows it", page)

        # 5
        page.click(f"button.pick[data-slot='S:{bear}:3']")
        page.wait_for_selector(".picker[data-open]")
        page.click(".picker [data-tab=file]")
        page.set_input_files("#upload-input", files=[{"name": "s3b.png", "mimeType": "image/png", "buffer": png((40, 40, 200))}])
        page.wait_for_selector(".picker .chosen img")
        page.click(".picker [data-action=apply-image]")
        wait_for(lambda: Image.open(season3_file()).convert("RGB").getpixel((10, 10)) == (40, 40, 200), what="second upload")
        page.wait_for_selector("[data-action=restore]")
        page.locator("[data-action=restore]").first.click()
        page.click("[role=dialog] button[type=submit]")
        wait_for(lambda: Image.open(season3_file()).convert("RGB").getpixel((10, 10)) == (200, 40, 40), what="restored poster")
        steps.ok("Replaced poster restored from the history", page)

        # 6
        slow = key_of("Slow Horses")
        goto(page, f"/item/{slow}")
        page.click("[data-action=pick-set]")
        page.wait_for_selector(".picker[data-open] .set-block")
        page.locator(".picker [data-action=apply-set]").first.click()
        wait_for(lambda: binding_of(slow), what="Slow Horses linked")
        page.wait_for_selector("[data-testid=linked-set] >> text=Slow Horses")
        page.locator(".set-card").get_by_text("Change set", exact=True).click()
        page.wait_for_selector(".picker[data-open] .set-block[data-bound]")
        assert page.locator(".picker .set-block").first.get_attribute("data-bound") == "true"
        page.keyboard.press("Escape")
        page.wait_for_selector(".picker", state="detached")
        steps.ok("Reopening the picker puts the linked set first", page)
        goto(page, "/pending")
        page.wait_for_selector(".pending-list")
        listing = page.inner_text(".pending-list")
        assert "Slow Horses" in listing and "Season 4" in listing, listing
        steps.ok("Set applied; season 4 pending", page)

        # 6b
        world.mediux.add_season_to_set(world.mediux.shows["95480"]["show_sets"][0], 4)
        world.mediux.drop_season("95480", 4)  # TMDB has no season 4: MediUX sends the poster without its number
        page.locator(".pending-list button:has-text('Check now')").click()
        page.wait_for_selector("text=Nothing pending")
        assert (world.media / "tv" / "Slow Horses (2022)" / "Season 04" / "Season04.jpg").exists()
        steps.ok("Pending season gets its poster although MediUX lost the number", page)

        # 7
        andor = key_of("Andor")
        goto(page, "/review?kind=detect")
        page.click("[data-action=review-confirm]")
        wait_for(lambda: binding_of(andor), what="Andor linked")
        page.wait_for_selector("text=Nothing to review")
        steps.ok("Matched set for Andor linked", page)

        # 8
        shogun = key_of("Shōgun")
        goto(page, "/review?kind=new_item")
        shogun_card = page.locator(".review-card").filter(has=page.locator(f'h2 a[href="/item/{shogun}"]'))
        shogun_card.locator("[data-action=review-bind]").first.click()
        wait_for(lambda: (world.media / "tv" / "Shōgun (2024)" / "show.jpg").exists(), what="Shōgun poster")
        wait_for(lambda: binding_of(shogun), what="Shōgun linked")
        steps.ok("New title applied from Review", page)

        # 11b
        # A manual poster is already on disk when the user picks a replacement in Review.
        from app import imaging
        from app.posters import library
        from tests.fakes.images import poster_for

        oppenheimer = key_of("Oppenheimer")
        old = imaging.stamp(poster_for("old", "OLD"), ".jpg", {"src": "upload", "mode": "manual"})
        (world.media / "movies" / "Oppenheimer (2023)" / "poster.jpg").write_bytes(old)
        library.scan_files({oppenheimer})
        assert db.get().scalar("SELECT mode FROM slots WHERE item_key=?", (oppenheimer,)) == "manual"
        goto(page, "/review?kind=new_item")
        movie_card = page.locator(".review-card").filter(has=page.locator(f'h2 a[href="/item/{oppenheimer}"]'))
        tiles = movie_card.locator(".candidate")
        tiles.first.wait_for()
        assert tiles.count() >= 4, "movie posters side by side"
        assert tiles.first.locator("[data-action=review-keep-plex]").count() == 1, "Current poster first"
        movie_card.locator("[data-action=review-pick]").click()
        page.wait_for_selector(".picker[data-open] .set-tile")
        page.keyboard.press("Escape")
        page.wait_for_selector(".picker", state="detached")
        assert page.url.endswith("/review?kind=new_item"), "the picker opens over Review"
        tiles.nth(1).locator("img").hover()
        page.wait_for_selector(".zoom-preview")
        page.mouse.move(0, 0)
        page.wait_for_selector(".zoom-preview", state="detached")
        designer = tiles.nth(1).locator(".font-semibold").inner_text()
        tiles.nth(1).locator("[data-action=review-bind]").click()
        wait_for(lambda: (binding_of(oppenheimer) or {}).get("designer") == designer, what="Oppenheimer linked")
        saved = Path(db.get().scalar("SELECT file FROM slots WHERE item_key=?", (oppenheimer,)))
        assert saved.read_bytes() != old and world.plex.selected_is_local(oppenheimer)
        assert imaging.read_stamp_file(saved)["set"] == binding_of(oppenheimer)["set_key"]
        steps.ok("Applying a movie set in Review replaces an existing manual file and refreshes Plex", page)

        # 9
        goto(page, "/settings/automation")
        page.click("[data-action=add-designer]")
        page.locator(".designer input[data-k=name]").last.fill("olivier_pons")
        page.click("[data-action=save]")
        page.wait_for_selector("[data-result=save][data-ok=true]")
        page.reload()
        page.wait_for_selector(".designer input[data-k=name]")
        names = page.locator(".designer input[data-k=name]").evaluate_all("els => els.map(e => e.value)")
        assert names[-1] == "olivier_pons", names
        steps.ok("Designer list saved", page)

        # 10
        goto(page, "/settings/plex")
        page.click("[data-test=plex]")
        page.wait_for_selector("[data-result=plex][data-ok=true]")
        page.click("[data-action=paths-check]")
        page.wait_for_selector("[data-result=paths][data-ok=true]")
        steps.ok("Plex connection and paths checked", page)

        # 11
        from app import settings

        goto(page, "/settings/automation")
        page.uncheck("#f-automation")
        page.click("[data-action=save]")
        page.wait_for_selector("[data-result=save][data-ok=true]")
        assert settings.get("automation") is False
        goto(page, "/")
        page.wait_for_selector("text=Automation is off. Turn on")
        page.click("a:has-text('Automation is off')")
        page.wait_for_selector("#f-automation")
        page.check("#f-automation")
        page.click("[data-action=save]")
        page.wait_for_selector("[data-result=save][data-ok=true]")
        assert settings.get("automation") is True
        steps.ok("Automation switched off and on again", page)

        # 11b
        goto(page, "/settings/webhooks")
        sonarr = page.locator("input[aria-label='Webhook for Sonarr']")
        old_url = sonarr.input_value()
        assert settings.get("hook_token") in old_url
        page.click("[data-action=new-hook-token]")
        page.click("[role=dialog] button[type=submit]")
        wait_for(lambda: sonarr.input_value() != old_url, what="new webhook address")
        assert settings.get("hook_token") in sonarr.input_value() and settings.get("hook_token") not in old_url
        steps.ok("Webhooks: a new token, the addresses follow", page)

        # 12
        mobile = browser.new_page(viewport={"width": 390, "height": 820}, is_mobile=True)
        mobile.on("pageerror", lambda exc: errors.append(str(exc)))
        mobile.goto(f"{BASE}/item/{bear}")
        mobile.click(f"button.pick[data-slot='s:{bear}']")
        mobile.wait_for_selector(".picker[data-open]")
        mobile.wait_for_timeout(400)  # slide-in transition
        box = mobile.locator(".picker").bounding_box()
        assert box and box["width"] <= 391 and abs(box["x"]) < 1, box
        steps.ok("Picker on a narrow screen", mobile)
        mobile.close()

        # 13
        goto(page, "/match")
        page.click("[data-action=adopt]")
        lotr_folder = world.media / "movies" / "Der Herr der Ringe Die Gefährten (2001)"
        wait_for(lambda: (lotr_folder / "poster.jpg").exists(), what="adopted poster")
        lotr = db.get().scalar("SELECT key FROM items WHERE title LIKE 'Der Herr der Ringe%'")
        wait_for(lambda: world.plex.selected_is_local(lotr), what="Plex showing the adopted file")
        steps.ok("Poster uploaded to Plex saved as a file", page)

        # 13b
        from app.posters import backup

        goto(page, "/settings/files")
        page.wait_for_selector("text=Back up all posters")
        page.click("[data-action=backup]")
        wait_for(lambda: backup.stats()["files"] > 0, what="poster copies in the backup")
        lotr_item = db.get().one("SELECT * FROM items WHERE key=?", (lotr,))
        wait_for(lambda: backup.find(lotr_item, "movie", None) is not None, what="backup copy of the adopted poster")
        (lotr_folder / "poster.jpg").unlink()
        page.click("[data-action=restore-backup]")
        wait_for(lambda: (lotr_folder / "poster.jpg").exists(), what="poster restored from the backup")
        steps.ok("Posters backed up, a deleted one restored", page)

        # 14
        goto(page, "/lists")
        page.click("[data-preview-form] button:has-text('FlixPatrol')")
        page.fill("[data-preview-form] input[name=platform]", "netflix")
        page.fill("[data-preview-form] input[name=region]", "switzerland")
        page.click("[data-action=preview]")
        page.wait_for_url(re.compile(r"/lists/runs/\d+$"), timeout=30000)
        page.wait_for_selector(".entry")
        run_id = int(page.url.rsplit("/", 1)[1])
        assert page.locator(".entry").count() == 20
        assert page.locator(".entry[data-status=uncertain]").count() == 2
        assert page.locator(".entry[data-status=failed]").count() == 1
        assert page.locator(".entry[data-status=excluded]").count() == 2  # Power here, Hill 12 in Radarr
        grinch = page.locator(".entry", has_text="The Grinch")
        assert grinch.locator("a:has-text('In Plex')").count() == 1 and "IMDb 6.3" in grinch.inner_text()
        steps.ok("FlixPatrol preview from the form: 20 entries, 3 unresolved", page)

        # 15
        assert [page.locator("[data-section]").nth(i).get_attribute("data-section") for i in range(2)] == ["movies", "shows"]
        switch = page.locator(".entry", has_text="The Christmas Switch")
        assert switch.locator("button.score").inner_text() == "90%" and "11 days in TOP 10" in switch.inner_text()
        switch.locator("button.score").click()
        page.wait_for_selector(".match-details")
        assert "Same title, year off by one" in page.inner_text(".match-details")
        steps.ok("Match details open from the score", page)
        page.keyboard.press("Escape")
        page.wait_for_selector(".match-details", state="detached")

        # 16
        page.locator(".entry", has_text="A Dog's Perfect Christmas").locator("[data-action=fix]").click()
        page.wait_for_selector("[role=dialog] .candidate")
        page.click("[role=dialog] .candidate button[data-tmdb='1011']")
        page.wait_for_selector("[role=dialog]", state="detached")
        wait_for(lambda: page.locator(".entry", has_text="A Dog's Perfect Christmas").get_attribute("data-status") == "matched",
                 what="fixed entry")
        assert db.get().scalar("SELECT COUNT(*) FROM parser_overrides WHERE media_id IS NOT NULL") == 1
        steps.ok("Match fixed in the search dialog", page)

        # 17
        goto(page, "/lists/matches")
        page.wait_for_selector(".problem")
        assert page.locator(".problem").count() == 2
        page.locator(".problem", has_text="How to Make a Killing").locator(".candidate[data-tmdb='1010'] button").click()
        wait_for(lambda: page.locator(".problem").count() == 1, what="problem solved")
        page.locator(".problem", has_text="The Altruists").locator("[data-action=skip]").click()
        page.wait_for_selector("text=Nothing unresolved")
        page.click("[data-tab=corrections]")
        page.wait_for_selector(".correction")
        assert page.locator(".correction").count() == 3
        steps.ok("Match log: candidate used, unknown title skipped", page)

        # 18
        goto(page, f"/lists/runs/{run_id}")
        page.locator(".entry", has_text="Lupin").locator("[data-action=exclude]").click()
        page.fill("[role=dialog] input", "Seen it")
        page.click("[role=dialog] button[type=submit]")
        wait_for(lambda: page.locator(".entry", has_text="Lupin").get_attribute("data-status") == "excluded", what="excluded")
        assert 383365 in world.sonarr.excluded  # on Sonarr's list too
        goto(page, "/lists/exclusions")
        page.wait_for_selector(".exclusion")
        # Lupin and Power from here, Cats, Hill 12 and The Idol from Radarr and Sonarr
        assert page.locator(".exclusion").count() == 5
        lupin = page.locator(".exclusion", has_text="Lupin")
        assert lupin.get_attribute("data-service") == "sonarr" and "Seen it" in lupin.inner_text()
        lupin.locator("button:has-text('Remove')").click()
        wait_for(lambda: page.locator(".exclusion").count() == 4, what="exclusion removed")
        assert 383365 not in world.sonarr.excluded
        steps.ok("Title excluded from a preview and exclusion removed, in Sonarr too", page)

        # 19
        world.radarr.exclude(1004, "The Christmas Switch", 2025)  # excluded in Radarr meanwhile
        cats = page.locator(".exclusion", has_text="Cats")
        assert cats.get_attribute("data-service") == "radarr" and "From Radarr" in cats.inner_text()
        page.click("[data-action=sync-exclusions]")
        page.wait_for_selector(".exclusion[data-service=radarr]:has-text('The Christmas Switch')")
        assert "Synced with Radarr and Sonarr" in page.inner_text("h1 + p")
        cats.locator("button:has-text('Remove')").click()
        wait_for(lambda: cats.count() == 0, what="Cats included")
        assert 536869 not in world.radarr.excluded and 1004 in world.radarr.excluded
        page.click("button[aria-pressed]:has-text('Shows')")
        assert page.locator(".exclusion").count() == 2  # Power and The Idol
        page.fill("input[aria-label='Filter by title']", "idol")
        assert page.locator(".exclusion").count() == 1
        assert page.inner_text("button[aria-pressed=true]") == "Shows"
        steps.ok("Exclusions synced with Radarr both ways, filtered", page)

        # 20
        dune = db.get().one("SELECT key FROM items WHERE title='Dune'")["key"]
        sequel = db.get().one("SELECT key, tmdb_id FROM items WHERE title='Dune: Part Two'")
        goto(page, f"/item/{dune}")
        page.wait_for_selector("[data-arr=radarr]")
        assert page.get_attribute("[data-arr=radarr]", "href") == "https://radarr.example.ch/movie/dune-438631"
        goto(page, f"/item/{sequel['key']}")
        page.wait_for_selector("[data-arr=radarr][data-present=false]")
        assert page.get_attribute("[data-arr=radarr]", "href").endswith(f"/add/new?term=tmdb%3A{sequel['tmdb_id']}")
        assert page.inner_text("[data-arr=radarr]").startswith("Add to Radarr")
        bear = db.get().one("SELECT key FROM items WHERE title='The Bear'")["key"]
        goto(page, f"/item/{bear}")
        page.wait_for_selector("[data-missing='4']")
        assert "Monitored in Sonarr" in page.inner_text("[data-missing='4']")
        assert page.locator("[data-missing]").count() == 2
        steps.ok("Title pages link to Radarr: open there or add", page)

        # 21
        goto(page, "/settings/lists")
        page.click("[data-test=mdblist]")
        page.wait_for_selector("[data-result=mdblist][data-ok=true]")
        page.click("[data-test=trakt]")
        page.wait_for_selector("[data-result=trakt][data-ok=true]")
        steps.ok("MDBList key and Trakt client ID checked", page)

        # 21b
        goto(page, "/settings/sources")
        assert page.locator("input[name=mediux_token], #f-mediux_token").count() == 0
        page.click("[data-test=mediux]")
        page.wait_for_selector("[data-result=mediux][data-ok=true]")
        settings.set("mediux_follows", {"follow": ["willtong93"], "hide": ["hiddenguy"], "at": 1764900000})
        goto(page, "/settings/automation")
        follows = page.inner_text("[data-follows]")
        assert "You follow willtong93." in follows and "Hidden: hiddenguy." in follows and "As of" in follows
        assert page.locator("text=Reload from MediUX").count() == 0
        steps.ok("MediUX without an account; followed designers as last read", page)

        # 21c
        from app.posters.sources import mediux_account
        mediux_account.MIN_POLL = 0.2
        world.mediux.relationships = [("follow", "willtong93"), ("follow", "designer-two"), ("hide", "hiddenguy")]
        goto(page, "/settings/sources")
        page.click("[data-action=mediux-sign-in]")
        page.wait_for_selector("[data-mediux-account=pending] [data-user-code]")
        code = page.inner_text("[data-user-code]")
        assert world.mediux.approve() == code
        page.wait_for_selector("[data-mediux-account=connected]")
        assert "Signed in as moviefan" in page.inner_text("[data-mediux-account]")
        goto(page, "/settings/automation")
        page.wait_for_selector("text=Reload from MediUX")
        assert "You follow willtong93, designer-two." in page.inner_text("[data-follows]")
        world.mediux.relationships.append(("follow", "designer-three"))
        page.click("[data-action=reload-follows]")
        page.wait_for_selector("[data-follows]:has-text('designer-three')")
        goto(page, "/settings/sources")
        page.click("[data-action=mediux-sign-out]")
        page.wait_for_selector("[data-mediux-account=signed-out]")
        steps.ok("Sign in to MediUX with a code; followed designers read live", page)

        # 22
        top10 = db.get().one("SELECT id, version FROM flows WHERE name='Netflix Switzerland'")
        goto(page, "/flows")
        page.wait_for_selector(".flow-row")
        assert page.locator(".flow-row").count() == 4
        row = page.locator(f".flow-row[data-flow='{top10['id']}']")
        assert " ".join(row.locator("[data-total=added]").inner_text().split()) == "10 to add"
        row.locator(f"a[href='/flows/{top10['id']}']").click()
        page.wait_for_selector("[data-node=radarr1] [data-outcome=added]")
        assert page.get_attribute("[data-node=flixpatrol1] [data-count-in]", "data-count-in") == "15"
        assert page.inner_text("[data-node=radarr1] [data-outcome=added]").split() == ["Would", "add", "5"]
        page.wait_for_selector("[data-checks=ok]")
        steps.ok("Flow editor shows the last dry run on its nodes", page)

        # 23
        page.click("[data-node=radarr1]")
        page.wait_for_selector("[data-panel=radarr1]")
        assert page.input_value("[data-panel=radarr1] select[data-field=quality_profile]") == "1"
        page.fill("[data-panel=radarr1] input[data-field=limit]", "3")
        page.wait_for_selector("text=Unsaved")
        page.click("[data-action=save]")
        wait_for(lambda: db.get().scalar("SELECT version FROM flows WHERE id=?", (top10["id"],)) == top10["version"] + 1,
                 what="flow saved")
        page.wait_for_selector("text=Unsaved", state="detached")
        writes = (world.radarr.writes, world.sonarr.writes)
        page.click("[data-action=dry-run]")
        page.wait_for_url(re.compile(r".*/flows/runs/\d+$"))
        page.wait_for_selector(".output-card [data-output=radarr1]")
        radarr_card = page.locator(".output-card").filter(has=page.locator("[data-output=radarr1]"))
        assert radarr_card.locator("[data-outcome=added]").inner_text().strip() == "3 to add"
        assert radarr_card.locator("[data-both]").get_attribute("data-both") == "2"  # the MDBList import list
        facts = {fact.get_attribute("data-fact"): fact.locator("dd").inner_text()
                 for fact in radarr_card.locator("[data-fact]").all()}
        assert facts == {"Profile": "HD-1080p", "Folder": "/data/movies", "Tags": "top-10"}, facts
        assert (world.radarr.writes, world.sonarr.writes) == writes  # a dry run writes nothing there
        assert radarr_card.locator("[data-outcome=tagged]").count() == 0  # no tags afterwards
        radarr_card.locator("[data-outcome=present]").click()
        grinch_row = page.locator(".flow-title[data-title='The Grinch']")
        grinch_row.wait_for()
        wait_for(lambda: page.locator(".flow-title").count() == 2, what="titles there already")
        assert "In Plex" in grinch_row.inner_text()
        assert page.locator(".flow-title[data-title='Woodwalkers 2']").count() == 1  # in Radarr, not in Plex yet
        # The type icon leads every title line, before the title.
        line = page.locator(".flow-title").first.locator("div.flex-wrap").first
        assert line.locator(":scope > *").first.get_attribute("title") == "Movie"
        steps.ok("Limit saved, the dry run shows what Radarr would get and compares with MDBList", page)

        # 24
        goto(page, "/flows")
        page.click("[data-action=new-flow]")
        page.fill("[role=dialog] input", "TMDB to Radarr")
        page.click("[role=dialog] button[type=submit]")
        page.wait_for_url(re.compile(r".*/flows/\d+$"))
        page.click("[data-add-menu=source]")
        page.click(".add-menu [data-add=tmdb]")
        page.wait_for_selector("[data-panel=tmdb1]")
        page.click("[data-action=close-panel]")
        page.click("[data-add-menu=output]")
        page.click(".add-menu [data-add=mdblist_output]")
        panel = page.locator("[data-panel=mdblist_output1]")
        panel.locator("select[data-field=target] option[value='11']").wait_for(state="attached")
        assert panel.locator("select[data-field=target]").input_value() == "managed"
        panel.locator("input[data-field=name]").fill("Trending movies")
        panel.locator("textarea[data-field=description]").fill("Tonight's picks")
        panel.locator("[data-action=remove-node]").click()
        page.wait_for_selector("[data-panel=mdblist_output1]", state="detached")
        steps.ok("MDBList output offers an owned list, a new list and a description", page)
        page.click("[data-add-menu=output]")
        page.click(".add-menu [data-add=radarr]")
        page.wait_for_selector("[data-panel=radarr1] select[data-field=root_folder] option[value='/data/movies']",
                               state="attached")
        page.click("[data-action=close-panel]")
        page.wait_for_selector("[data-checks='2']")  # both nodes want a connection
        drag(page, page.locator("[data-node=tmdb1] .react-flow__handle.source"),
             page.locator("[data-node=radarr1] .react-flow__handle.target"))
        page.wait_for_selector("[data-checks=ok]")
        page.click("[data-action=save]")
        page.wait_for_selector("text=Unsaved", state="detached")
        built = db.get().one("SELECT graph, dry_run FROM flows WHERE name='TMDB to Radarr'")
        graph = db.loads(built["graph"])
        assert graph["edges"] == [{"source": "tmdb1", "port": "out", "target": "radarr1"}] and built["dry_run"] == 1
        radarr_node = next(node for node in graph["nodes"] if node["id"] == "radarr1")
        assert (radarr_node["config"]["quality_profile"], radarr_node["config"]["root_folder"]) == (1, "/data/movies")
        # Schedule: an emptied cron line stays a cron line; minutes start at 15, as the server wants.
        page.click("[data-action=settings]")
        page.select_option("#flow-schedule", "cron")
        page.fill("[aria-label=Cron]", "")
        assert page.input_value("#flow-schedule") == "cron" and page.locator("[aria-label=Cron]").is_visible()
        page.select_option("#flow-schedule", "interval")
        page.select_option("[aria-label=Unit]", "m")
        assert page.input_value("[aria-label=Interval]") == "15"
        assert page.get_attribute("[aria-label=Interval]", "min") == "15"
        page.select_option("#flow-schedule", "manual")
        page.keyboard.press("Escape")
        # A tag still being typed is saved with Ctrl+S, and the field keeps the focus.
        page.click("[data-node=radarr1]")
        page.fill("[data-panel=radarr1] input[data-field=tags]", "weekly")
        page.keyboard.press("Control+s")

        def saved_tags():
            saved = db.loads(db.get().scalar("SELECT graph FROM flows WHERE name='TMDB to Radarr'"))
            return next(node for node in saved["nodes"] if node["id"] == "radarr1")["config"].get("tags")

        wait_for(lambda: saved_tags() == ["weekly"], what="typed tag saved")
        page.wait_for_selector("[data-panel=radarr1] [data-token=weekly]")
        wait_for(lambda: page.evaluate("document.activeElement?.dataset?.field") == "tags", what="focus back in the field")
        assert db.get().scalar("SELECT schedule FROM flows WHERE name='TMDB to Radarr'") is None
        steps.ok("New flow built in the editor: TMDB connected to Radarr; schedule field, a tag saved with Ctrl+S", page)

        # 25
        goto(page, f"/flows/{top10['id']}")
        page.click("[data-action=go-live]")
        page.click("[role=dialog] button[type=submit]")
        page.wait_for_selector("[data-action=run]")
        assert db.get().scalar("SELECT dry_run FROM flows WHERE id=?", (top10["id"],)) == 0
        page.click("[data-action=run]")
        page.wait_for_url(re.compile(r".*/flows/runs/\d+$"))
        page.wait_for_selector(".output-card [data-output=radarr1]")
        assert [body["tmdbId"] for body in world.radarr.added] == [1001, 1002, 1003]
        assert sorted(body["tvdbId"] for body in world.sonarr.added) == [383365, 420005, 450003, 480001, 480002]
        grinch = next(row for row in world.radarr.titles if row["tmdbId"] == 360920)
        woodwalkers = next(row for row in world.radarr.titles if row["tmdbId"] == 1006)
        assert world.radarr.tag_labels(grinch) == world.radarr.tag_labels(woodwalkers) == []
        assert world.radarr.edits == []  # tags only go on with a new title
        radarr_card = page.locator(".output-card").filter(has=page.locator("[data-output=radarr1]"))
        assert radarr_card.locator("[data-outcome=added]").inner_text().strip() == "3 added"
        steps.ok("Flow live: Radarr and Sonarr get the new titles, existing ones keep their tags", page)

        # 26
        goto(page, "/flows/history")
        page.wait_for_selector(".history-run")
        assert page.locator(".history-run").count() == 5
        page.select_option("select", label="TMDB to Radarr")
        page.wait_for_selector("text=No runs yet")
        steps.ok("Flow history lists the runs, filtered by flow", page)

        # 26b
        goto(page, "/")
        page.wait_for_selector(".flow-card")
        assert page.locator("[data-testid=todo] a[href='/flows']").count() == 0
        assert page.locator(".flow-card").count() == db.get().scalar("SELECT COUNT(*) FROM flows")
        netflix = page.locator(".flow-card", has_text="Netflix Switzerland")
        assert "Live" in netflix.inner_text() and "8 added" in " ".join(netflix.inner_text().split())
        assert "in both" in netflix.locator(f"[data-compare='{top10['id']}']").inner_text()
        assert page.locator(".flow-add").count() == 8  # 3 movies, 5 shows from the live run
        assert page.locator(".flow-add", has_text="Guarding Stars").locator("svg").count() == 1  # Radarr mark
        assert page.locator(".schedule [data-schedule]").count() == 6
        assert "Every 24 hours" in page.locator(".schedule [data-schedule=database]").inner_text()
        assert "Home rotation, Filme" in page.locator(".schedule [data-schedule='rotation-1']").inner_text()
        steps.ok("Dashboard: flows with their last run, titles added by flows, schedule", page)

        # 27
        trakt = db.get().one("SELECT id FROM flows WHERE name='Trakt trending'")
        goto(page, f"/flows/{trakt['id']}")
        page.wait_for_selector("[data-node=genre1]")
        handles = page.locator("[data-node=genre1] .react-flow__handle.source")
        assert handles.count() == 3  # Action, Family, No match
        # The two Radarr outputs tell apart by profile and tags on the canvas.
        assert page.inner_text("[data-node=radarr1] [data-fact=Profile] dd") == "Ultra-HD"
        assert page.inner_text("[data-node=radarr2] [data-fact=Profile] dd") == "HD-1080p"
        page.click("[data-node=genre1]")
        page.wait_for_selector("[data-panel=genre1] [data-rule]")
        assert page.locator("[data-panel=genre1] [data-rule]").count() == 2
        page.click("[data-panel=genre1] [data-action=add-rule]")
        wait_for(lambda: handles.count() == 4, what="a third output")
        page.locator("[data-panel=genre1] [data-rule]").last.locator("[data-action=remove-rule]").click()
        wait_for(lambda: handles.count() == 3, what="two outputs again")
        page.click("[data-action=close-panel]")
        page.click("[data-action=dry-run]")
        page.wait_for_url(re.compile(r".*/flows/runs/\d+$"))
        page.wait_for_selector(".run-node[data-node=genre1]")
        wait_for(lambda: "No match 1" in " ".join(page.inner_text(".run-node[data-node=genre1]").split()), what="genre counts")
        genre_step = " ".join(page.inner_text(".run-node[data-node=genre1]").split())
        assert "Action, Thriller 1" in genre_step and "Animation, Family 1" in genre_step, genre_step
        page.fill("input[aria-label='Filter by title']", "Guarding")
        page.press("input[aria-label='Filter by title']", "Enter")
        wait_for(lambda: page.locator(".flow-title").count() == 1, what="one title")
        path = " ".join(page.inner_text(".flow-title").split())
        assert "Action, Thriller" in path and "Already exists" in path, path  # added by the other flow
        steps.ok("Genre filter with two outputs: each goes to its own Radarr output", page)

        # 28
        trending = db.get().one("SELECT * FROM collections WHERE name_template='Trending {month}'")
        goto(page, "/collections")
        page.wait_for_selector(".collection-card")
        names = page.locator(".collection-card").evaluate_all("els => els.map(e => e.dataset.collection)")
        assert names == ["Family", "Science Fiction", "Top 10 Netflix Switzerland", trending["title"]], names
        page.locator(f".collection-card[data-collection='{trending['title']}']").click()
        page.wait_for_selector(".collection-title")
        assert page.locator(".collection-title").evaluate_all("els => els.map(e => e.dataset.title)") == [
            "Dune: Part Two", "Oppenheimer", "The Grinch"]
        made = world.plex.collections[trending["plex_key"]]
        assert world.plex.collection_titles(trending["plex_key"]) == ["Dune: Part Two", "Oppenheimer", "The Grinch"]
        assert made["hub"]["promotedToOwnHome"] and not made["hub"]["promotedToSharedHome"]
        page.click("[data-visibility=show_shared] label")
        wait_for(lambda: made["hub"]["promotedToSharedHome"], what="shown on friends' Home")
        page.click("[data-tab=queued]")
        page.wait_for_selector(".collection-title[data-state=queued][data-title='Woodwalkers 2']")
        steps.ok("Collections: kept by flows in list order, shown on friends' Home, a title queued", page)

        # 29
        scifi = db.get().one("SELECT * FROM collections WHERE name_template='Science Fiction'")
        goto(page, f"/collections/{scifi['id']}")
        page.click("[data-action=change-poster]")
        page.wait_for_selector(".picker[data-open] .image-choice")
        assert page.locator(".picker .image-choice").count() == 2  # one ThePosterDB page found: its posters
        page.locator(".picker .image-choice").first.click()
        page.click(".picker [data-action=apply-image]")
        page.wait_for_selector(".picker", state="detached")
        wait_for(lambda: world.plex.collections[scifi["plex_key"]]["poster"] is not None, what="poster in Plex")
        wait_for(lambda: db.get().scalar("SELECT poster_source FROM collections WHERE id=?", (scifi["id"],)) == "tpdb",
                 what="poster saved")
        steps.ok("Collection poster from ThePosterDB's collection section", page)

        # 30
        goto(page, "/collections?tab=franchises")
        page.wait_for_selector(".franchise-card")
        cards = page.locator(".franchise-card").evaluate_all("els => els.map(e => [e.dataset.franchise, e.dataset.state])")
        # Plex made Dune after Programarr first listed the library: automation set its poster.
        assert cards == [["Der Herr der Ringe Filmreihe", "plex"], ["Dune Filmreihe", "applied"]], cards
        goto(page, "/collections?tab=other")
        page.wait_for_selector(".other-collection")
        assert page.locator(".other-collection").count() == 4
        assert page.locator(".other-collection[data-other='Dune Filmreihe']").count() == 0
        page.check(".other-collection[data-other='Christmas Movies'] input[type=checkbox]")
        page.click("[data-action=delete-collections]")
        page.click("[role=dialog] button[type=submit]")
        wait_for(lambda: world.plex.find_collection("Christmas Movies") is None, what="Kometa collection deleted")
        wait_for(lambda: page.locator(".other-collection").count() == 3, what="list without it")
        assert world.plex.find_collection("IMDb Top 250") is not None
        steps.ok("Plex' franchises apart; other collections: a Kometa collection deleted in Plex", page)

        # 31
        from app.collections import franchise_poster, franchises

        dune = db.get().one("SELECT * FROM franchises WHERE title='Dune Filmreihe'")
        goto(page, "/collections?tab=franchises")
        page.locator(".franchise-card[data-franchise='Dune Filmreihe']").click()
        page.wait_for_selector("[data-field=franchise-title]")
        assert page.input_value("[data-field=franchise-title]") == "Dune"
        page.fill("[data-field=franchise-title]", "Dune\nDer Wüstenplanet")
        # Leaving without Apply asks first; Cancel stays with the changes.
        page.click("a[href='/collections?tab=franchises']")
        page.wait_for_selector("[role=dialog]:has-text('Leave without applying?')")
        page.click("[role=dialog] button:has-text('Cancel')")
        page.wait_for_selector("[role=dialog]", state="detached")
        assert page.input_value("[data-field=franchise-title]") == "Dune\nDer Wüstenplanet"
        fitted = franchise_poster.layout("Dune\nDer Wüstenplanet").size
        wait_for(lambda: page.inner_text("[data-testid=franchise-size]") == f"{fitted} pt", what="the fitted size")
        page.click("[data-action=change-background]")
        page.wait_for_selector(".picker[data-open] .image-choice")
        page.locator(".picker [data-group=movie-693134] .image-choice").first.click()
        page.click(".picker [data-action=apply-image]")
        page.wait_for_selector(".picker", state="detached")
        wait_for(lambda: "bg=" in (page.get_attribute(".franchise-preview", "data-src") or ""), what="preview with it")
        page.click("[data-action=apply-franchise]")

        def applied():
            row = franchises.get(dune["id"])
            return row["poster_title"] == "Dune\nDer Wüstenplanet" and franchises.state(row) == "applied" and row

        row = wait_for(applied, what="the poster in Plex")
        assert franchises.stored_ref(row).image_id == "/movie-693134-xx.jpg" and not row["background_auto"]
        assert world.plex.collections[row["plex_key"]]["poster"] == franchises.poster_path(row["id"]).read_bytes()
        assert "thumb" in world.plex.collections[row["plex_key"]]["locked"]
        steps.ok("Franchise poster: name in two lines, a movie's textless poster, applied in Plex", page)

        # 32
        goto(page, "/collections/queue")
        page.wait_for_selector(".queue-entry")
        count = page.locator(".queue-entry").count()
        assert count == 5, count  # Woodwalkers 2 for Trending, four Netflix movies Radarr has
        page.locator(".queue-entry", has_text=trending["title"]).locator("[data-action=unqueue]").click()
        wait_for(lambda: page.locator(".queue-entry").count() == count - 1, what="one fewer in the queue")
        assert db.get().scalar("SELECT state FROM collection_items WHERE collection_id=? AND state != 'in_plex'",
                               (trending["id"],)) == "missing"
        steps.ok("Queue: a title taken out", page)

        # 33
        goto(page, "/flows")
        page.wait_for_selector(".flow-row")
        page.click("[data-action=flow-templates]")
        page.click("[data-template=oscars]")
        page.wait_for_url(re.compile(r".*/flows/\d+$"))
        oscars = db.get().one("SELECT id, graph FROM flows WHERE name='Oscars'")
        assert oscars is not None and len(json.loads(oscars["graph"])["nodes"]) == 14
        page.wait_for_selector("[data-node=collection-7]")
        page.click("[data-action=dry-run]")
        page.wait_for_url(re.compile(r".*/flows/runs/\d+$"))
        page.wait_for_selector(".output-card [data-output=collection-7]")
        names = {card.locator("[data-output]").get_attribute("data-output"): card.locator("h3").inner_text().strip()
                 for card in page.locator(".output-card").all()}
        years = {f"collection-{index}": f"Oscars Winners {year}" for index, year in enumerate((2026, 2025, 2024, 2023, 2022), 3)}
        assert names == {"collection-1": "Oscars Best Picture Winners", "collection-2": "Oscars Best Director Winners",
                         **years}, names
        # Dune: Part Two won for its visual effects in 2025: the only title of that ceremony in the library.
        card = page.locator(".output-card").filter(has=page.locator("[data-output=collection-4]"))
        assert card.locator("[data-outcome=added]").inner_text().strip() == "1 to add"
        # Anora won three times and is not in Plex: said once, next to the collections it would go into.
        assert card.locator("[data-outcome=missing]").inner_text().strip() == "1 not in Plex"
        card.locator("[data-outcome=missing]").click()
        wait_for(lambda: page.locator(".flow-title").count() == 1, what="the title that is not in Plex")
        anora = page.locator(".flow-title[data-title='Anora']")
        assert anora.locator("[data-outcome]").count() == 1 and anora.inner_text().count("Not in Plex") == 1
        assert " ".join(anora.locator("[data-outcome=missing]").inner_text().split()) == (
            "Not in Plex Oscars Best Picture Winners Oscars Best Director Winners Oscars Winners 2025")
        steps.ok("Dry run of the Oscars: a winner that is not in Plex", page)
        # A clone is a dry run of its own.
        goto(page, "/flows")
        page.locator(".flow-row", has=page.locator("a", has_text=re.compile(r"^Oscars$"))).locator("[data-action=clone]").click()
        page.wait_for_url(re.compile(r".*/flows/\d+$"))
        page.wait_for_selector("[data-node=collection-7]")
        clone = db.get().one("SELECT id, dry_run, graph FROM flows WHERE name='Oscars (copy)'")
        assert clone is not None and clone["dry_run"] == 1 and clone["graph"] == db.get().one(
            "SELECT graph FROM flows WHERE name='Oscars'")["graph"]
        assert page.url.endswith(f"/flows/{clone['id']}")
        steps.ok("Flow from the Oscars template: Kometa's award collections, named by ceremony; cloned", page)

        # 34
        goto(page, "/collections/home?tab=recommended")
        page.wait_for_selector(".home-order .home-row")
        rows = page.locator(".home-order .home-row")
        assert rows.first.get_attribute("data-title") == "Recently Released Movies"
        assert rows.first.locator("[data-handle]").count() == 1  # any row can come first
        before = world.plex.hubs("1")
        place = before.index("Top Movies in (Genre)")
        expected = before[:place - 1] + ["Top Movies in (Genre)", before[place - 1]] + before[place + 1:]
        page.locator(".home-order .home-row[data-title='Top Movies in (Genre)'] [data-handle]").focus()
        for key in ("Space", "ArrowUp", "Space"):
            page.keyboard.press(key)
            page.wait_for_timeout(150)
        page.click("[data-action=save-order]")
        page.wait_for_selector("[data-action=save-order]", state="detached")
        assert world.plex.hubs("1") == expected, world.plex.hubs("1")
        genre = page.locator(".home-order .home-row[data-title='Top Movies in (Genre)']")
        genre.locator("[data-place=home] input").check()
        wait_for(lambda: world.plex.hub_flags("1", "Top Movies in (Genre)")[1], what="the genre row on Home")
        page.click("[data-action=rotate]")
        wait_for(lambda: db.get().scalar("SELECT rotated_at FROM hub_libraries WHERE library_key='1'"), what="rotation")
        assert world.plex.hubs("1")[:3] == expected[:3]  # pinned rows keep their place
        assert not any(call.endswith(" first") for call in world.plex.hub_calls)
        steps.ok("Recommended: a row moved with the keyboard, the genre row on Home, the order rotated", page)

        # 35
        goto(page, "/collections/home")
        page.wait_for_selector(".home-continue")
        page.wait_for_selector(".home-library[data-library='2'] .home-row")

        def home_rows(library: str) -> list[str]:
            return page.locator(f".home-library[data-library='{library}'] .home-row").evaluate_all(
                "els => els.map(e => e.dataset.title)")

        def on_home(library: str, flag: int) -> list[str]:
            return [title for title in world.plex.hubs(library) if world.plex.hub_flags(library, title)[flag]]

        assert page.locator(".home-library").evaluate_all("els => els.map(e => e.dataset.library)") == ["1", "2"]
        assert home_rows("1") == on_home("1", 1) and home_rows("2") == ["Recently Added TV", "Apple TV+"]
        # The second row on Home moves to the top: the two swap places, the rows not on Home stay where they are.
        before, shown = world.plex.hubs("1"), on_home("1", 1)
        expected = before[:]
        first, second = before.index(shown[0]), before.index(shown[1])
        expected[first], expected[second] = shown[1], shown[0]
        page.locator(f".home-library[data-library='1'] .home-row[data-title='{shown[1]}'] [data-handle]").focus()
        for key in ("Space", "ArrowUp", "Space"):
            page.keyboard.press(key)
            page.wait_for_timeout(150)
        page.click("[data-action=save-order]")
        page.wait_for_selector("[data-action=save-order]", state="detached")
        assert world.plex.hubs("1") == expected, world.plex.hubs("1")
        # Friends' Home: Science Fiction added, Recently Added Movies taken off (it stays on the own Home).
        page.locator("[role=group][aria-label=Home] button", has_text="Friends' Home").click()
        wait_for(lambda: home_rows("1") == on_home("1", 2), what="the rows on friends' Home")
        page.click(".home-library[data-library='1'] [data-action=add-row]")
        page.click(".add-rows [data-title='Science Fiction']")
        wait_for(lambda: world.plex.hub_flags("1", "Science Fiction")[2], what="Science Fiction on friends' Home")
        page.locator(".home-library[data-library='1'] .home-row[data-title='Recently Added Movies'] [data-action=remove-row]").click()
        wait_for(lambda: not world.plex.hub_flags("1", "Recently Added Movies")[2], what="Recently Added off friends' Home")
        assert world.plex.hub_flags("1", "Recently Added Movies")[1]
        assert db.get().scalar("SELECT show_shared FROM collections WHERE name_template='Science Fiction'") == 1
        page.wait_for_selector(".home-library[data-library='1'] .home-row[data-title='Science Fiction']")
        steps.ok("Home: libraries one below the other, a row moved, friends' Home changed", page)

        # 36
        scifi = db.get().one("SELECT * FROM collections WHERE name_template='Science Fiction'")
        goto(page, "/collections/home?library=1&tab=library")
        page.wait_for_selector(".library-others .featured-row[data-title='Science Fiction']")
        page.locator(".library-others .featured-row[data-title='Science Fiction'] [data-action=feature]").click()
        page.click("[data-action=save-order]")
        page.wait_for_selector(".library-featured .featured-row[data-title='Science Fiction']")
        wait_for(lambda: world.plex.collections[scifi["plex_key"]].get("titleSort") == "!02 Science Fiction",
                 what="sort title in Plex")
        goto(page, f"/collections/{scifi['id']}")
        page.click(".collection-schedule [aria-pressed=false]:has-text('Dates and weekdays')")
        page.click(".collection-schedule [data-range] [aria-label='Remove dates']")
        page.click(".collection-schedule [data-weekday='6']")
        page.click(".collection-schedule [data-weekday='7']")
        page.click("[data-action=save-schedule]")
        page.wait_for_selector(".collection-schedule [data-schedule-state]")
        assert page.locator(".collection-schedule [data-schedule-state]").inner_text().startswith("Sat, Sun:")
        assert db.get().scalar("SELECT active_days FROM collections WHERE id=?", (scifi["id"],)) == "6,7"
        steps.ok("Collections tab: Science Fiction featured; shown on weekends only", page)

        # 37
        from app import imaging
        from app.overlays import engine as overlay_engine
        from app.overlays import store as overlay_store

        def overlay_jobs() -> int:
            return db.get().scalar("SELECT COUNT(*) FROM jobs WHERE kind='overlays-1' AND status IN ('queued','running')")

        titles = {item["title"]: key for key, item in world.plex.items.items()}
        dune_file = Path(db.get().scalar("SELECT file FROM slots WHERE id=?", (f"m:{titles['Dune']}",)))
        goto(page, "/overlays")
        page.wait_for_selector("[data-overlay-previews] img")
        assert page.locator("[data-overlay-mode]").get_attribute("data-overlay-mode") == "dry_run"
        tile = page.locator("[data-overlay-previews] li[data-title='Dune'] img")
        wait_for(lambda: tile.evaluate("img => img.complete && img.naturalWidth") == 400, what="the Dune preview")
        page.click("[data-info='Plex posters to save']")
        page.wait_for_selector("[role=dialog]:has-text('saves the poster shown in Plex')")
        page.keyboard.press("Escape")
        page.wait_for_selector("[role=dialog]", state="detached")
        page.select_option("#overlay-source", "imdb")
        page.locator("[data-overlay=rating] [data-corner=br]").click()
        def drawn_with() -> dict:
            return json.loads(parse_qs(urlparse(tile.get_attribute("src")).query)["o"][0])

        assert drawn_with()["rating"] == {"on": True, "source": "imdb", "corner": "br", "size": "m"}
        page.locator("[data-overlay-dovi] label").click()
        wait_for(lambda: drawn_with()["quality"]["dovi"] is False, what="Dolby Vision off in the preview")
        # Unsaved options: no run and no Go live with the old ones.
        assert page.locator("[data-action=go-live]").is_disabled()
        assert page.locator("[data-action=run-overlays]").is_disabled()
        page.click("[data-action=save-order]")
        wait_for(lambda: overlay_store.library("1")["config"]["rating"]["source"] == "imdb", what="saved options")
        assert overlay_store.library("1")["config"]["quality"]["dovi"] is False
        wait_for(lambda: not overlay_jobs(), what="the dry run after saving")
        assert "ov" not in (imaging.read_stamp_file(dune_file) or {})  # dry run: nothing written
        page.click("[data-action=go-live]")
        page.click("[role=dialog] button[type=submit]")
        wait_for(lambda: overlay_store.library("1")["mode"] == "live" and not overlay_jobs(), what="overlays drawn")
        assert imaging.read_stamp_file(dune_file)["ov"] == "8.0 IMDb, 4K HDR"
        assert overlay_engine.drawn_count("1") >= 4
        page.wait_for_selector("[data-overlay-mode=live]")
        page.click("[data-action=remove-overlays]")
        page.click("[role=dialog] button[type=submit]")
        wait_for(lambda: overlay_store.library("1")["mode"] == "dry_run" and not overlay_jobs(), what="overlays removed")
        assert overlay_engine.drawn_count("1") == 0 and "ov" not in (imaging.read_stamp_file(dune_file) or {})
        page.wait_for_selector("[data-overlay-mode=dry_run]")
        steps.ok("Overlays: previews, info, IMDb bottom right, Dolby Vision as HDR, saved with a dry run, live, removed", page)

        # 38: the status band in the TV library, from Sonarr's calendar
        goto(page, "/overlays?library=2")
        page.wait_for_selector("[data-overlay=status] [data-status-states]")
        severance = page.locator("[data-overlay-previews] li[data-title='Severance'] img")
        severance.wait_for()

        def band_options() -> dict:
            return json.loads(parse_qs(urlparse(severance.get_attribute("src")).query)["o"][0])["status"]

        assert band_options()["on"] is True and band_options()["language"] == "en"
        page.get_by_role("group", name="Language").get_by_role("button", name="Deutsch").click()
        wait_for(lambda: band_options()["language"] == "de", what="German in the preview")
        page.get_by_role("group", name="Dates").get_by_role("button", name="9.12.").click()
        wait_for(lambda: band_options()["dates"] == "numeric", what="dates as numbers in the preview")
        wait_for(lambda: severance.evaluate("img => img.complete && img.naturalWidth") == 400, what="the preview")
        page.click("[data-action=save-order]")
        wait_for(lambda: overlay_store.library("2")["config"]["status"]["language"] == "de", what="saved band")
        bands = {sample["title"]: sample["status"]
                 for sample in overlay_engine.samples("2", overlay_store.library("2")["config"])}
        assert (bands["Severance"], bands["Slow Horses"], bands["Shōgun"], bands["Andor"]) == (
            "NEUE FOLGEN", "NEUE STAFFEL", "STAFFELFINALE", "SERIENFINALE")
        assert re.fullmatch(r"NEUE STAFFEL AM \d{1,2}\.\d{1,2}\.", bands["The Bear"]), bands["The Bear"]
        assert bands["Star Trek: The Next Generation"] is None
        movies = {sample["title"]: sample["status"]
                  for sample in overlay_engine.samples("1", overlay_store.library("1")["config"])}
        assert movies["Oppenheimer"] == "NEW RELEASE"
        steps.ok("Status band: Sonarr's dates on the show posters, in German with dates as numbers; a new release", page)

        # 39
        goto(page, "/settings/services")
        page.click("[data-test=tautulli]")
        page.wait_for_selector("[data-result=tautulli][data-ok=true]")
        assert "Connected to Tautulli 2.19.2" in page.inner_text("[data-result=tautulli]")
        page.click("[data-test=tracearr]")
        page.wait_for_selector("[data-result=tracearr][data-ok=true]")
        assert "Connected to Tracearr 3.4.0" in page.inner_text("[data-result=tracearr]")
        goto(page, "/settings/lists")
        page.fill("input[name=letterboxd_delay]", "0.25")
        page.click("[data-action=save]")
        page.wait_for_selector("[data-result=save][data-ok=true]")
        assert settings.get("letterboxd_delay") == 0.25
        settings.set("letterboxd_delay", 0)
        steps.ok("Tautulli and Tracearr connected, delay between Letterboxd's pages saved", page)

        # 40
        def preview(source: str) -> list[str]:
            """Starts the preview; the titles it read, in order."""
            page.click("[data-action=preview]")
            page.wait_for_url(re.compile(r"/lists/runs/\d+$"), timeout=30000)
            page.wait_for_selector(".entry")
            assert db.get().scalar("SELECT source FROM parser_runs ORDER BY id DESC LIMIT 1") == source
            return [db.get().scalar("SELECT raw_title FROM parser_entries WHERE run_id=? AND position=?",
                                    (int(page.url.rsplit("/", 1)[1]), n + 1)) for n in range(page.locator(".entry").count())]

        form = page.locator("[data-preview-form]")
        goto(page, "/lists")
        form.locator("button:has-text('IMDb')").click()
        assert form.locator("select[name=chart] option").all_inner_texts() == [
            "Top 250 movies", "Top 250 TV shows", "Most popular movies", "Most popular TV shows", "User list or watchlist",
            "Advanced search", "Keywords"]
        form.locator("select[name=chart]").select_option("keywords")
        form.locator("input[data-field=keywords]").fill("christmas")
        form.locator("input[data-field=keywords]").press("Enter")
        form.locator("select[name=type]").select_option("both")
        steps.ok("IMDb keywords in the form", page)
        assert preview("imdb") == ["Heartland", "Black Doves", "The Grinch"]
        assert "IMDb movies and shows with christmas" in page.inner_text("h1")
        assert page.locator(".entry .source-link").first.get_attribute("href") == "https://www.imdb.com/title/tt9000003/"
        assert page.locator(".entry .source-link").first.inner_text().strip() == "IMDb"
        steps.ok("IMDb keywords: movies and shows by popularity", page)

        # 41
        goto(page, "/lists")
        form.locator("button:has-text('Letterboxd')").click()
        form.locator("select[name=chart]").select_option("diary")
        form.locator("input[name=user]").fill("https://letterboxd.com/moviefan/")
        assert preview("letterboxd") == ["Lupin", "Steps", "The Grinch"]
        assert "2026-12-19" in page.locator(".entry").first.locator(".source-stats").inner_text()
        steps.ok("Letterboxd: what a member watched last", page)

        # 42
        goto(page, "/lists")
        form.locator("button:has-text('Tautulli')").click()
        library = form.locator("select[data-field=library]")
        library.locator("option[value='1']").wait_for(state="attached")
        assert library.input_value() == "all" and library.locator("option").first.inner_text() == "All"
        library.select_option("1")
        assert preview("tautulli") == ["The Grinch", "Dune: Part Two", "Oppenheimer", "Arrival"]
        first = page.locator(".entry").first
        assert " ".join(first.locator(".source-stats").inner_text().split()) == "5 viewers 9 plays"
        assert first.locator("a:has-text('In Plex')").count() == 1
        steps.ok("Tautulli: most popular movies of one library, without live TV", page)

        # 42a
        goto(page, "/lists")
        form.locator("button:has-text('Tracearr')").click()
        server = form.locator("select[data-field=server]")
        server.locator("option[value=Cabin]").wait_for(state="attached")
        assert server.input_value() == "all" and server.locator("option").all_inner_texts() == ["All", "Attic", "Cabin"]
        server.select_option("Cabin")
        assert preview("tracearr") == ["Guarding Stars", "Arrival"]
        assert "Tracearr most popular movies on Cabin – 30 days" in page.inner_text("h1")
        assert " ".join(page.locator(".entry").first.locator(".source-stats").inner_text().split()) == "7 viewers 9 plays 15 hours"
        steps.ok("Tracearr: most popular movies of one server", page)

        # 42b
        goto(page, "/flows")
        page.click("[data-action=new-flow]")
        page.fill("[role=dialog] input", "Popular here")
        page.click("[role=dialog] button[type=submit]")
        page.wait_for_url(re.compile(r".*/flows/\d+$"))
        page.click("[data-add-menu=source]")
        page.wait_for_selector(".add-menu [data-add=letterboxd]")
        assert [node.get_attribute("data-add") for node in page.locator(".add-menu [data-add]").all()] == [
            "flixpatrol", "imdb", "letterboxd", "mdblist", "plex_watchlist", "tautulli", "tmdb", "tmdb_discover",
            "tracearr", "trakt", "awards", "plex_library", "radarr_library", "sonarr_library"]
        steps.ok("Sources for a flow", page)
        page.click(".add-menu [data-add=tautulli]")
        panel = page.locator("[data-panel=tautulli1]")
        panel.locator("select[data-field=library] option[value='1']").wait_for(state="attached")
        panel.locator("select[data-field=chart]").select_option("watched")
        panel.locator("select[data-field=by]").select_option("duration")
        page.click("[data-action=close-panel]")
        page.click("[data-add-menu=output]")
        page.click(".add-menu [data-add=collection]")
        panel = page.locator("[data-panel=collection1]")
        panel.locator("select[data-field=library]").select_option("1")
        panel.locator("input[data-field=name]").fill("{list}")
        page.click("[data-action=close-panel]")
        page.wait_for_selector("[data-checks='2']")  # both nodes want a connection
        drag(page, page.locator("[data-node=tautulli1] .react-flow__handle.source"),
             page.locator("[data-node=collection1] .react-flow__handle.target"))
        page.wait_for_selector("[data-checks=ok]")
        page.click("[data-action=save]")
        page.wait_for_selector("text=Unsaved", state="detached")
        page.click("[data-action=dry-run]")
        page.wait_for_url(re.compile(r".*/flows/runs/\d+$"))
        page.wait_for_selector(".output-card [data-output=collection1]")
        assert "Most watched" in page.inner_text(".output-card")
        steps.ok("Flow from Tautulli to a collection, dry run", page)

        # 42c
        for section, names in (("sources", ["mediux", "tpdb", "tmdb", "fanart", "tvmaze", "flaresolverr"]),
                               ("lists", ["mdblist", "trakt", "flixpatrol", "imdb", "letterboxd"]),
                               ("notifications", ["discord"]), ("services", ["radarr", "sonarr", "tautulli", "tracearr"])):
            goto(page, f"/settings/{section}")
            page.wait_for_selector("[data-service]")
            assert page.locator("[data-service]").evaluate_all("els => els.map(e => e.dataset.service)") == names
        card = page.locator("[data-service=tautulli]")
        assert card.locator("input[name=tautulli_url]").input_value() == "http://tautulli.test:8181"
        for there in ("visible", "detached", "visible"):  # off, on again as saved, off
            card.locator("label:has-text('Tautulli')").click()
            page.wait_for_selector("text=Unsaved changes", state=there)
        assert card.locator("input").count() == 1 and card.locator("button").count() == 0  # the switch is all that is left
        page.click("[data-action=save]")
        page.wait_for_selector("[data-result=save][data-ok=true]")
        assert settings.get("tautulli_enabled") is False and settings.get("tautulli_key")
        steps.ok("A service switched off shows only its title", page)
        goto(page, "/lists")
        form.locator("button:has-text('Tautulli')").click()
        form.locator("a:has-text('Turn on Tautulli under Settings › Services')").click()
        page.wait_for_url(re.compile(r".*/settings/services$"))
        card.locator("label:has-text('Tautulli')").click()
        assert card.locator("input[name=tautulli_key]").get_attribute("placeholder") == "Saved. Leave empty to keep it."
        page.click("[data-test=tautulli]")
        page.wait_for_selector("[data-result=tautulli][data-ok=true]")
        page.click("[data-action=save]")
        page.wait_for_selector("[data-result=save][data-ok=true]")
        assert settings.get("tautulli_enabled") is True
        steps.ok("Switched on again, the service still has its address and key", page)
        card.locator("input[name=tautulli_url]").fill("http://tautulli.test:8181/tautulli")
        page.wait_for_selector("[data-result=tautulli][data-ok]", state="detached")
        assert card.locator("input[name=tautulli_key]").get_attribute("placeholder") == "Saved. Leave empty to keep it."
        assert card.locator("[data-origin-warning=tautulli_key]").count() == 0
        card.locator("input[name=tautulli_url]").fill("http://other-tautulli.test:8181")
        page.wait_for_selector("[data-origin-warning=tautulli_key]")
        assert card.locator("input[name=tautulli_key]").get_attribute("placeholder") == "Cleared when you save. Enter it again."
        card.locator("input[name=tautulli_url]").fill("http://tautulli.test:8181")
        page.wait_for_selector("[data-origin-warning=tautulli_key]", state="detached")
        page.wait_for_selector("text=Unsaved changes", state="detached")

        # 42d
        goto(page, "/lists/matches?tab=corrections")
        page.locator(".correction", has_text="The Altruists").locator("button:has-text('Remove')").click()
        page.click("[role=dialog] button[type=submit]")
        wait_for(lambda: page.locator(".correction", has_text="The Altruists").count() == 0, what="correction removed")
        page.click("[data-tab=open]")
        page.wait_for_selector(".problem")
        page.click("[data-action=clear]")
        page.click("[role=dialog] button[type=submit]")
        page.wait_for_selector("text=Nothing unresolved")
        assert "under All matches" in page.inner_text("main") and page.locator("[data-action=clear]").count() == 0
        page.click("[data-tab=all]")
        page.click("[role=group][aria-label=Status] button:has-text('Unresolved')")  # not the tab of that name
        page.wait_for_selector(".entry >> text=The Altruists")
        steps.ok("Match log: unresolved titles cleared, still under All matches", page)

        # 42e
        waits = next(row["id"] for row in db.get().query("SELECT id, graph FROM flows ORDER BY id") if '"radarr"' in row["graph"])
        world.radarr.down = True
        goto(page, f"/flows/{waits}")
        page.click("[data-action=dry-run]")
        page.wait_for_selector("text=/Radarr unreachable, retry 1 of 2 in 0:5/")
        flow_run = db.get().scalar("SELECT MAX(id) FROM flow_runs")
        goto(page, f"/flows/runs/{flow_run}")
        page.wait_for_selector("main >> text=/Radarr unreachable, retry 1 of 2 in/")
        steps.ok("A flow waits for Radarr and says so", page)
        page.click("[data-action=cancel]")
        page.wait_for_selector("[data-action=again]")
        assert "Cancelled" in page.inner_text("main")
        world.radarr.down = False
        steps.ok("The waiting flow can be cancelled", page)

        # 42f
        goto(page, "/flows")
        page.click("[data-action=new-flow]")
        page.fill("[role=dialog] input", "Tonight")
        page.click("[role=dialog] button[type=submit]")
        page.wait_for_url(re.compile(r".*/flows/\d+$"))

        def add_node(node: str, category: str, before: str = "", port: str = "match", **values: str) -> None:
            """A node with these settings, connected to the one before."""
            page.click(f"[data-add-menu={category}]")
            page.click(f".add-menu [data-add={node.rstrip('0123456789')}]")
            panel = page.locator(f"[data-panel={node}]")
            panel.wait_for()
            for name, value in values.items():
                field = panel.locator(f"[data-field={name}]")
                if field.evaluate("el => el.tagName") == "SELECT":
                    field.locator(f"option[value='{value}']").wait_for(state="attached")
                    field.select_option(value)
                else:
                    field.fill(value)
            page.click("[data-action=close-panel]")
            if before:  # once checked: a card grows with its summary
                page.locator(f"[data-node={node}] .sr-only", has_text="Connect an input").wait_for(state="attached")
                drag(page, page.locator(f"[data-node={before}] [data-handleid={port}]"),
                     page.locator(f"[data-node={node}] .react-flow__handle.target"))

        add_node("plex_library1", "source", library="2")  # shows, which the filter does not take
        add_node("plex_movie1", "filter", "plex_library1", "out", mode="unwatched")
        page.click("[data-node=plex_movie1]")
        panel = page.locator("[data-panel=plex_movie1]")
        assert panel.locator("[data-hint]").inner_text() == (
            "Source: one Plex movie library. Watch history: account of the Plex token under Settings › Plex.")
        needs = "Needs exactly one Plex movie library as source, connected: Serien (shows)"
        panel.locator(".node-problems", has_text=needs).wait_for()
        steps.ok("Plex movie filter: names the account and what it needs as source", page)
        page.click("[data-action=close-panel]")
        page.click("[data-node=plex_library1]")
        page.locator("[data-panel=plex_library1] select[data-field=library]").select_option("1")
        page.click("[data-action=close-panel]")
        add_node("plex_movie2", "filter", "plex_movie1", mode="added", days="30")
        add_node("plex_movie3", "filter", "plex_movie2", mode="runtime", under="90")
        add_node("collection1", "output", "plex_movie3", library="1", name="Tonight")
        page.wait_for_selector("[data-checks=ok]")
        world.router.log.clear()
        page.click("[data-action=dry-run]")
        page.wait_for_url(re.compile(r".*/flows/runs/\d+$"))
        page.wait_for_selector(".output-card [data-output=collection1]")
        assert page.inner_text(".output-card [data-outcome=added]").strip() == "1 to add"

        def paths() -> dict[str, list[str]]:
            """What each filter saw of a title."""
            return {row.get_attribute("data-title"): [step for step in row.locator("p > span > span").all_inner_texts()
                                                      if step.startswith("Plex movie: ")]
                    for row in page.locator(".flow-title").all()}

        seen = paths()
        assert len(seen) == 6 and seen["Dune"] == ["Plex movie: No match (Watched 2 times)"], seen
        assert [step.split(" 20")[0] for step in seen["The Grinch"]] == [
            "Plex movie: Match (Never played)", "Plex movie: Match (Added", "Plex movie: Match (Runtime 85 min 12 s)"]
        assert [step.split(" 20")[0] for step in seen["The Lord of the Rings: The Fellowship of the Ring"]] == [
            "Plex movie: Match (Unwatched, last played", "Plex movie: No match (Added"]
        assert seen["Oppenheimer"][-1] == "Plex movie: No match (Runtime 180 min 12 s)"
        assert world.router.log and all(entry.startswith("GET ") for entry in world.router.log), world.router.log
        assert world.plex.find_collection("Tonight") is None
        steps.ok("Dry run: unwatched movies under 90 minutes, added in the last 30 days", page)
        world.plex.cut_off["1"] = 0  # Plex fails while it lists the movies
        page.click("[data-action=again]")
        page.wait_for_selector(".run-node[data-node=plex_movie1] [data-unread='6']")
        assert "Filme: 6 movies not read from Plex (Plex returned 502" in page.inner_text(".run-notes")
        wait_for(lambda: list(paths().values()) == [["Plex movie: Not read from Plex"]] * 6, what="titles left unread")
        world.plex.cut_off.clear()
        steps.ok("A failed read is no No match: the run says what Plex did not answer", page)

        # 42g
        goto(page, "/flows")
        page.click("[data-action=new-flow]")
        page.fill("[role=dialog] input", "People")
        page.click("[role=dialog] button[type=submit]")
        page.wait_for_url(re.compile(r".*/flows/\d+$"))
        people = page.url.removeprefix(BASE)
        add_node("plex_metadata1", "filter")
        page.click("[data-node=plex_metadata1]")
        panel = page.locator("[data-panel=plex_metadata1]")
        panel.get_by_text("Connect one Plex movie library").wait_for()  # nothing to search without one
        assert panel.get_by_role("combobox", name="Actors").is_disabled()
        page.click("[data-action=remove-node]")
        add_node("plex_library1", "source", library="2")  # shows: nothing to search either
        add_node("plex_metadata1", "filter", "plex_library1", "out")
        page.click("[data-node=plex_metadata1]")
        panel.get_by_text("Connect one Plex movie library").wait_for()
        assert panel.get_by_role("combobox", name="Actors").is_disabled()
        page.click("[data-action=remove-node]")
        page.click("[data-node=plex_library1]")
        page.click("[data-action=remove-node]")
        add_node("plex_library1", "source", library="1")
        add_node("plex_metadata1", "filter", "plex_library1", "out", kind="director")
        page.click("[data-node=plex_metadata1]")
        search = panel.get_by_role("combobox", name="Directors")
        search.fill("novak")  # Jan Novák
        panel.locator("[data-values='1']").wait_for()
        search.press("Enter")
        panel.get_by_role("button", name="Remove Jan Novák").wait_for()
        search.fill("falk")
        panel.get_by_role("option", name="Mia Falk").click()
        search.press("Backspace")  # takes the last one out again
        assert panel.locator("[data-token]").all_inner_texts() == ["Jan Novák"]
        # The second output: one of two people of the same name.
        page.click("[data-action=add-rule]")
        second = panel.locator("[data-rule=r2]")
        search = second.get_by_role("combobox", name="Actors")
        search.click()
        second.get_by_role("option", name="Eli Moss").wait_for()  # everyone Plex offers
        search.fill("ana ruiz")
        second.locator("[data-values='2']").wait_for()
        assert second.get_by_role("listbox").get_by_role("option").all_inner_texts() == [
            "Ana Ruíz\nDune, Dune: Part Two", "Ana Ruíz\nArrival, Der Herr der Ringe: Die Gefährten"]
        search.press("ArrowDown")
        search.press("ArrowUp")
        search.press("Enter")
        second.get_by_role("button", name="Remove Ana Ruíz (Dune, Dune: Part Two)").wait_for()
        assert "leading cast" in second.inner_text()
        search.press("ArrowDown")
        second.get_by_role("option", name="Ana Ruíz Dune, Dune: Part Two", selected=True).wait_for()
        search.press("Escape")  # closes the list, not the panel
        second.get_by_role("listbox").wait_for(state="detached")
        steps.ok("Plex metadata filter: finds people without accents and tells two of the same name apart", page)
        page.click("[data-action=close-panel]")
        add_node("plex_metadata2", "filter", "plex_metadata1", "r2", kind="label", mode="none")
        page.click("[data-node=plex_metadata2]")
        labels = page.locator("[data-panel=plex_metadata2]")
        for name in ("Kids", "Favorites"):
            labels.get_by_role("combobox", name="Labels").fill(name)
            labels.get_by_role("option", name=name).click()
        page.click("[data-action=close-panel]")
        add_node("collection1", "output", "plex_metadata1", library="1", name="People")
        page.locator("[data-node=collection1] .sr-only", has_text="Connect an input").wait_for(state="detached")
        drag(page, page.locator("[data-node=plex_metadata2] [data-handleid=match]"),
             page.locator("[data-node=collection1] .react-flow__handle.target"))
        page.wait_for_selector("[data-checks=ok]")
        page.click("[data-action=save]")
        page.wait_for_selector("[data-action=save]:disabled")
        goto(page, people)
        page.click("[data-node=plex_metadata1]")
        assert panel.locator("[data-token]").all_inner_texts() == ["Jan Novák", "Ana Ruíz (Dune, Dune: Part Two)"]
        assert panel.get_by_role("textbox", name="Name of output 2").get_attribute("placeholder") == \
            "Actor Ana Ruíz (Dune, Dune: Part Two)"
        page.click("[data-action=close-panel]")
        world.router.log.clear()
        page.click("[data-action=dry-run]")
        page.wait_for_url(re.compile(r".*/flows/runs/\d+$"))
        page.wait_for_selector(".output-card [data-output=collection1]")
        assert page.inner_text(".output-card [data-outcome=added]").strip() == "3 to add"
        actor = "Actor Ana Ruíz (Dune, Dune: Part Two)"
        shown = {row.get_attribute("data-title"): row.locator("p > span > span").all_inner_texts()[1:]
                 for row in page.locator(".flow-title").all()}
        assert shown == {
            "Dune": [f"Plex metadata: {actor} (Not director Jan Novák, {actor})", "Plex metadata: No match (Label Favorites)"],
            "Dune: Part Two": [f"Plex metadata: {actor} (Not director Jan Novák, {actor})",
                               "Plex metadata: Match (Not label Kids or Favorites)"],
            "Oppenheimer": ["Plex metadata: Director Jan Novák"],
            "The Lord of the Rings: The Fellowship of the Ring": ["Plex metadata: Director Jan Novák"],
            "Arrival": [f"Plex metadata: No match (Not director Jan Novák, Not {actor[0].lower()}{actor[1:]})"],
            "The Grinch": [f"Plex metadata: No match (Not director Jan Novák, Not {actor[0].lower()}{actor[1:]})"]}, shown
        assert world.router.log and all(entry.startswith("GET ") for entry in world.router.log), world.router.log
        assert world.plex.find_collection("People") is None
        steps.ok("Saved and opened again, a dry run sorts by director, actor and label", page)

        # 42h
        goto(page, "/flows")
        page.click("[data-action=new-flow]")
        page.fill("[role=dialog] input", "Dubbed")
        page.click("[role=dialog] button[type=submit]")
        page.wait_for_url(re.compile(r".*/flows/\d+$"))
        dubbed = page.url.removeprefix(BASE)
        add_node("plex_library1", "source", library="1")
        add_node("plex_file1", "filter", "plex_library1", "out", audio="German")
        page.click("[data-node=plex_file1]")
        panel = page.locator("[data-panel=plex_file1]")
        assert "One version of a movie has to meet all criteria." in panel.locator("[data-hint]").inner_text()
        subtitles = panel.get_by_role("combobox", name="Subtitle language")
        subtitles.fill("xy")
        subtitles.press("Enter")
        panel.locator(".node-problems", has_text="Subtitle language: unknown language xy").wait_for()
        subtitles.press("Backspace")
        subtitles.fill("eng")
        subtitles.press("Enter")
        page.click("[data-action=add-rule]")
        second = panel.locator("[data-rule=r2]")
        for name in ("1080p", "4K"):
            second.get_by_role("button", name=name, exact=True).click()
        page.click("[data-action=close-panel]")
        add_node("collection1", "output", "plex_file1", library="1", name="Dubbed")
        page.wait_for_selector("[data-checks=ok]")
        page.click("[data-action=save]")
        page.wait_for_selector("[data-action=save]:disabled")
        goto(page, dubbed)
        page.click("[data-node=plex_file1]")
        assert panel.locator("[data-token]").all_inner_texts() == ["German (de)", "English (eng)"]
        assert second.locator("[aria-pressed=true]").all_inner_texts() == ["4K", "1080p"]
        assert [panel.get_by_role("textbox", name=f"Name of output {n}").get_attribute("placeholder") for n in (1, 2)] == [
            "German audio, English subtitles", "4K or 1080p"]
        steps.ok("Plex file filter: languages by name or code, saved and opened again", page)
        page.click("[data-action=close-panel]")
        world.router.log.clear()
        page.click("[data-action=dry-run]")
        page.wait_for_url(re.compile(r".*/flows/runs/\d+$"))
        page.wait_for_selector(".output-card [data-output=collection1]")
        assert page.inner_text(".output-card [data-outcome=added]").strip() == "2 to add"
        shown = {row.get_attribute("data-title"): row.locator("p > span > span").all_inner_texts()[1].removeprefix("Plex file: ")
                 for row in page.locator(".flow-title").all()}
        both, sharp = "German audio, English subtitles", "4K or 1080p"
        assert shown == {
            "Dune: Part Two": f"{both} (Version 2 of 2: 1080p · German audio · English subtitles)",
            "The Lord of the Rings: The Fellowship of the Ring": f"{both} (4K · German audio · English subtitles)",
            "Dune": f"{sharp} (Version 1: 4K · no German audio · English subtitles, "
                    "Version 2: 1080p · German audio · no English subtitles, Version 1 of 2: 4K)",
            "Oppenheimer": f"{sharp} (4K · no German audio · English subtitles, 4K)",
            "Arrival": "No match (720p · German audio · no English subtitles, 720p)",
            "The Grinch": "No match (SD · audio language unknown · English subtitles, SD)"}, shown
        assert ".mkv" not in page.content()
        assert world.router.log and all(entry.startswith("GET ") for entry in world.router.log), world.router.log
        assert world.plex.find_collection("Dubbed") is None
        steps.ok("A dry run shows which version has German audio and English subtitles", page)

        # 42i
        goto(page, "/lists")
        form.locator("button:has-text('Plex Watchlist')").click()
        form.get_by_text("Newest first. Watchlist: account of the Plex token under Settings › Plex.").wait_for()
        mixed = ["Guarding Stars", "Black Doves", "How to Make a Killing", "Lupin", "The Grinch"]
        assert preview("plex_watchlist") == mixed
        link = page.locator(".entry .source-link").first
        assert (link.inner_text().strip(), link.get_attribute("href")) == ("Plex", "https://watch.plex.tv/movie/guarding-stars")
        assert page.locator(".entry", has=page.locator("a:has-text('In Plex')")).count() == 1  # The Grinch
        page.get_by_text("Left out: 1 entry other than movies and shows").wait_for()
        steps.ok("Plex Watchlist: movies and shows, newest first, also those not in Plex", page)
        goto(page, "/flows")
        page.click("[data-action=new-flow]")
        page.fill("[role=dialog] input", "Watchlist")
        page.click("[role=dialog] button[type=submit]")
        page.wait_for_url(re.compile(r".*/flows/\d+$"))
        wanted = page.url.removeprefix(BASE)
        add_node("plex_watchlist1", "source", limit="50")
        add_node("type1", "filter", "plex_watchlist1", "out")
        add_node("radarr1", "output", "type1", "movie", quality_profile="1", root_folder="/data/movies")
        add_node("sonarr1", "output", "type1", "show", quality_profile="4", root_folder="/data/tv")
        page.wait_for_selector("[data-checks=ok]")
        page.click("[data-action=save]")
        page.wait_for_selector("[data-action=save]:disabled")
        goto(page, wanted)
        page.click("[data-node=plex_watchlist1]")
        assert page.locator("[data-panel=plex_watchlist1] [data-field=limit]").input_value() == "50"
        page.click("[data-action=close-panel]")
        for arr in (world.radarr, world.sonarr):  # as if no run before had added them
            arr.titles[:] = [title for title in arr.titles if title["title"] not in mixed[:4]]
        before = world.radarr.writes, world.sonarr.writes, len(world.radarr.titles), len(world.sonarr.titles)
        world.router.log.clear()
        page.click("[data-action=dry-run]")
        page.wait_for_url(re.compile(r".*/flows/runs/\d+$"))
        page.wait_for_selector(".output-card [data-output=radarr1]")
        page.wait_for_selector(".output-card [data-output=sonarr1]")
        shown = {row.get_attribute("data-title"): " ".join(row.locator("li[data-outcome]").inner_text().split())
                 for row in page.locator(".flow-title").all()}
        movie, show = "Would add Radarr HD-1080p, /data/movies", "Would add Sonarr Ultra-HD, /data/tv"
        assert shown == dict(zip(mixed, [movie, show, movie, show, "Already exists Radarr In Plex"])), shown
        asked = [entry for entry in world.router.log if "discover.provider.plex.tv" in entry]
        assert asked and all(entry.startswith("GET ") for entry in world.router.log), world.router.log
        assert before == (world.radarr.writes, world.sonarr.writes, len(world.radarr.titles), len(world.sonarr.titles))
        steps.ok("A dry run sends the Watchlist's movies to Radarr and its shows to Sonarr", page)

        # A ranked Watchlist with a local show between two movies and one title missing in Plex.
        old_titles, old_guids = world.watchlist.titles, world.watchlist.guids
        world.watchlist.titles, world.watchlist.guids = [], {}
        world.watchlist.add("movie", "Dune", 2021, "tmdb://438631")
        world.watchlist.add("show", "Andor", 2022, "tmdb://83867", "tvdb://393189")
        world.watchlist.add("movie", "Arrival", 2016, "tmdb://329865")
        world.watchlist.add("movie", "Guarding Stars", 2026, "tmdb://1001")
        goto(page, "/flows")
        page.click("[data-action=new-flow]")
        page.fill("[role=dialog] input", "Movie night")
        page.click("[role=dialog] button[type=submit]")
        page.wait_for_url(re.compile(r".*/flows/\d+$"))
        playlist_path = page.url.removeprefix(BASE)
        add_node("plex_watchlist1", "source", limit="10")
        page.click("[data-add-menu=output]")
        page.click(".add-menu [data-add=playlist]")
        panel = page.locator("[data-panel=playlist1]")
        panel.locator("[data-field=name]").fill("Movie night")
        panel.locator("[data-field=library_keys]").select_option("1")
        panel.locator("[data-library='1']").wait_for()
        assert panel.locator("[data-field=show_mode]").count() == 0
        panel.locator("[data-field=library_keys]").select_option("2")
        assert panel.locator("[data-field=show_mode]").input_value() == "pilot"
        panel.locator("[data-field=show_mode]").select_option("all")
        assert not panel.locator("[data-field=include_specials]").is_checked()
        panel.locator("[data-library='2']").get_by_role("button", name=re.compile("Move .* up")).click()
        page.click("[data-action=close-panel]")
        page.locator("[data-node=playlist1] [data-fact=Libraries]", has_text="Serien → Filme").wait_for()
        drag(page, page.locator("[data-node=plex_watchlist1] .react-flow__handle.source"),
             page.locator("[data-node=playlist1] .react-flow__handle.target"))
        page.wait_for_selector("[data-checks=ok]")
        page.click("[data-action=save]")
        page.wait_for_selector("text=Unsaved", state="detached")
        goto(page, playlist_path)
        page.click("[data-node=playlist1]")
        panel.locator("[data-library='2']").wait_for()
        assert [item.get_attribute("data-library") for item in panel.locator("[data-library]").all()] == ["2", "1"]
        assert panel.locator("[data-field=show_mode]").input_value() == "all"
        page.set_viewport_size({"width": 390, "height": 844})
        assert panel.evaluate("el => el.scrollWidth <= el.clientWidth + 1"), "Playlist settings overflow on a phone"
        page.click("[data-action=close-panel]")
        world.router.log.clear()
        page.click("[data-action=dry-run]")
        page.wait_for_url(re.compile(r".*/flows/runs/\d+$"))
        playlist = page.locator("[data-playlist=playlist1]")
        playlist.wait_for()
        titles_in_order = playlist.locator("[data-playlist-title]").all_inner_texts()
        assert titles_in_order == ["Dune", "Andor S01E01", "Andor S01E02", "Andor S02E01", "Andor S02E02",
                                   "Arrival"], playlist.inner_text()
        playlist.get_by_text("Skipped (1)").click()
        playlist.get_by_text(re.compile("Guarding Stars")).wait_for()
        plex_calls = [entry for entry in world.router.log if " plex.test/" in entry]
        assert "GET plex.test/playlists" in plex_calls and all(entry.startswith("GET ") for entry in plex_calls), plex_calls
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1"), "Playlist run overflows on a phone"
        steps.ok("Plex playlist: library priority, mixed playback order, skipped movies and phone layout", page)
        page.set_viewport_size({"width": 1360, "height": 900})
        page.request.delete(BASE + "/api" + playlist_path, headers={"X-Programarr": "1"})
        world.watchlist.titles, world.watchlist.guids = old_titles, old_guids

        # 42j — Smart rules preview: Action & Adventure round-trip, edit invalidation, delayed race, phone width
        now_ts = int(time.time())
        temp_keys: list[str] = []
        for idx in range(25):
            mk = world.plex.add_movie(f"Smart Thriller {idx:02d}", 2025, f"990{idx:02d}", section="1")
            world.plex.set_genres(mk, "Thriller")
            world.plex.set_movie(mk, addedAt=now_ts - idx * 60)
            temp_keys.append(mk)
        drama_key = world.plex.add_movie("Smart Drama Only", 2025, "99100", section="1")
        world.plex.set_genres(drama_key, "Drama")
        world.plex.set_movie(drama_key, addedAt=now_ts - 60)
        temp_keys.append(drama_key)
        amp_key = world.plex.add_movie("Smart Action Movie", 2025, "99101", section="1")
        world.plex.set_genres(amp_key, "Action & Adventure")
        world.plex.set_movie(amp_key, addedAt=now_ts - 60)
        temp_keys.append(amp_key)

        world.plex.add_movie_library("3", "Smart Second", "smart-second")
        sec_key = world.plex.add_movie("Smart Second Thriller", 2025, "99200", section="3")
        world.plex.set_genres(sec_key, "Thriller")
        world.plex.set_movie(sec_key, addedAt=now_ts - 60)
        temp_keys.append(sec_key)
        db.get().execute("INSERT INTO libraries (key, title, type, enabled) VALUES ('3', 'Smart Second', 'movie', 1)")

        goto(page, "/collections?tab=smart")
        page.wait_for_selector("[data-testid=smart-rule-preview]")

        # Round-trip "Action & Adventure" from the options dropdown
        genre_select = page.get_by_label("Rule 2 genre")
        genre_select.select_option(label="Action & Adventure")
        page.click("[data-action=smart-preview]")
        page.wait_for_selector("[data-testid=smart-preview-results]")
        assert "1 match" in page.inner_text("[data-testid=smart-preview-results]")
        assert "Smart Action Movie" in page.inner_text("[data-testid=smart-preview-results]")

        # Edit-then-Next: preview 25 thrillers (2 pages), switch to Drama -> stale results & Next vanish immediately
        genre_select.select_option(label="Thriller")
        page.click("[data-action=smart-preview]")
        page.wait_for_selector("[data-action=smart-next]")
        assert "25 matches" in page.inner_text("[data-testid=smart-preview-results]")
        genre_select.select_option(label="Drama")
        page.locator("[data-testid=smart-preview-results]").wait_for(state="detached")
        assert page.locator("[data-action=smart-next]").count() == 0
        page.click("[data-action=smart-preview]")
        page.wait_for_selector("[data-testid=smart-preview-results]")
        results_text = page.inner_text("[data-testid=smart-preview-results]")
        assert "1 match" in results_text and "Smart Drama Only" in results_text
        assert "No matching titles" not in results_text

        # Delayed response race: hold library 1's response, switch to library 3, then fulfill library 1 late
        genre_select.select_option(label="Thriller")
        delayed_routes: list = []

        def delay_lib1(route):
            body = route.request.post_data_json or {}
            if body.get("library_key") == "1" and not delayed_routes:
                delayed_routes.append(route)
                return
            route.continue_()

        page.route("**/api/collections/smart/preview", delay_lib1)
        try:
            page.click("[data-action=smart-preview]")
            wait_for(lambda: len(delayed_routes) == 1, timeout=5, what="delayed library 1 preview intercepted")
            page.select_option("#smart-library", "3")
            page.wait_for_load_state("networkidle")
            try:
                delayed_routes[0].continue_()
            except Exception:
                pass
            page.wait_for_timeout(400)
            assert page.locator("[data-testid=smart-preview-results]").count() == 0
            assert page.locator("text=Smart Thriller 00").count() == 0
            page.click("[data-action=smart-preview]")
            page.wait_for_selector("[data-testid=smart-preview-results]")
            race_text = page.inner_text("[data-testid=smart-preview-results]")
            assert "1 match" in race_text and "Smart Second Thriller" in race_text
        finally:
            for pending in delayed_routes:
                try:
                    pending.abort()
                except Exception:
                    pass
            page.unroute("**/api/collections/smart/preview", delay_lib1)

        # Phone width check on smart rules tab
        page.set_viewport_size({"width": 390, "height": 844})
        overflow = page.evaluate("() => document.documentElement.scrollWidth > window.innerWidth + 1")
        assert not overflow, "Smart rules tab overflows horizontally at phone width"
        page.set_viewport_size({"width": 1360, "height": 900})

        # Task 07: save smart collection, open detail page, toggle Home, refresh after watch change, edit in place, stop managing
        page.select_option("#smart-library", "1")
        page.wait_for_load_state("networkidle")
        genre_select = page.get_by_label("Rule 2 genre")
        genre_select.select_option(label="Thriller")
        page.fill("#smart-title", "E2E Smart Thrillers")
        page.click("[data-action=smart-save]")
        page.wait_for_selector("[data-action=smart-open-saved]")
        page.wait_for_selector("[data-saved-smart='E2E Smart Thrillers']")
        saved_row = db.get().one("SELECT id, plex_key FROM collections WHERE smart=1 AND title='E2E Smart Thrillers'")
        assert saved_row and saved_row["plex_key"]
        saved_id = saved_row["id"]
        saved_plex_key = saved_row["plex_key"]

        # Open detail page, verify live preview & watch-state update without running any flow
        page.click("[data-action=smart-open-saved]")
        page.wait_for_selector("[data-testid=smart-collection-matches]")
        wait_for(
            lambda: "25 matches" in page.inner_text("[data-testid=smart-collection-matches]"),
            timeout=5,
            what="smart collection live preview loads 25 matches",
        )
        world.plex.set_movie(temp_keys[0], viewCount=1)
        page.click("[data-action=smart-refresh-preview]")
        wait_for(
            lambda: "24 matches" in page.inner_text("[data-testid=smart-collection-matches]"),
            timeout=5,
            what="smart collection refresh reflects watched movie",
        )

        # Toggle Home visibility on the saved smart collection
        page.click("[data-visibility=show_home] label")
        wait_for(
            lambda: (
                f"custom.collection.1.{saved_plex_key}" in world.plex.hub_order["1"]
                and world.plex.hub_flags("1", "E2E Smart Thrillers")[1]
            ),
            timeout=5,
            what="smart Home flag enabled",
        )

        # Phone width check on saved smart collection detail page
        page.set_viewport_size({"width": 390, "height": 844})
        overflow = page.evaluate("() => document.documentElement.scrollWidth > window.innerWidth + 1")
        assert not overflow, "Smart collection detail page overflows horizontally at phone width"
        page.set_viewport_size({"width": 1360, "height": 900})

        # Task 08: whose watch status counts. One collection, other titles per account, kept over a reload
        smart = world.plex.collections[saved_plex_key]
        flags = world.plex.hub_flags("1", "E2E Smart Thrillers")
        friend = world.plex.viewers[world.plex.add_viewer("friend", temp_keys[1], temp_keys[2])]
        account = page.locator("[data-testid=smart-preview-account]")
        assert account.inner_text() == "View of the configured account (owner) on Testserver", account.inner_text()
        page.click("[data-action=edit-smart-rule]")
        choice = page.get_by_role("group", name="Watch status of")
        choice.get_by_role("button", name="Server account", pressed=True).wait_for()
        assert "Everyone sees the same titles." in page.inner_text("[data-testid=smart-play-state]")
        choice.get_by_role("button", name="Current viewer").click()
        page.get_by_text("Each viewer sees titles by their own watch status.").wait_for()
        page.click("[data-action=smart-save]")
        page.wait_for_selector("[data-action=smart-open-saved]")
        page.locator("[data-saved-smart='E2E Smart Thrillers']").get_by_text("Current viewer").wait_for()
        assert smart["viewer_filter"] is True and world.plex.hub_flags("1", "E2E Smart Thrillers") == flags
        own, others = ({row["ratingKey"] for row in world.plex._smart_items(smart, who)} for who in (None, friend))
        assert others - own == {temp_keys[0]} and own - others == set(temp_keys[1:3]), (own, others)
        titles = [entry["title"] for entry in world.plex.collections.values()]
        assert titles.count("E2E Smart Thrillers") == 1, titles
        page.reload()
        choice.get_by_role("button", name="Current viewer", pressed=True).wait_for()
        page.set_viewport_size({"width": 390, "height": 844})
        overflow = page.evaluate("() => document.documentElement.scrollWidth > window.innerWidth + 1")
        assert not overflow, "The choice of the watch status overflows horizontally at phone width"
        page.set_viewport_size({"width": 1360, "height": 900})

        # The preview stays that of the configured account, and says so when Plex uses something else than saved
        goto(page, f"/collections/{saved_id}")
        account.wait_for()
        assert account.inner_text().endswith("on Testserver. Other viewers can see other titles."), account.inner_text()
        assert "24 matches" in page.inner_text("[data-testid=smart-collection-matches]")
        smart["viewer_filter"] = False
        page.click("[data-action=smart-refresh-preview]")
        page.get_by_text("Plex uses the watch status of the server account, not of the current viewer as saved.").wait_for()

        # A Plex too old for it offers the server account only
        version, world.plex.version = world.plex.version, "1.25.5"
        goto(page, f"/collections?tab=smart&edit={saved_id}")
        page.get_by_text("1.25.6 or newer is required for Current viewer").wait_for()
        assert choice.get_by_role("button", name="Current viewer").is_disabled()
        choice.get_by_role("button", name="Server account").click()
        page.click("[data-action=smart-save]")
        wait_for(
            lambda: db.get().scalar("SELECT play_state FROM collections WHERE id=?", (saved_id,)) == "server",
            timeout=5,
            what="smart collection back on the server account",
        )
        world.plex.version = version
        world.plex.viewers.clear()
        assert set(world.plex.asked_by) == {"owner"}
        steps.ok("Smart collections: each viewer's own watch status in one collection, apart from Home", page)
        goto(page, f"/collections/{saved_id}")

        # Edit rule & title in place
        page.click("[data-action=edit-smart-rule]")
        page.wait_for_selector("[data-action=smart-cancel-edit]")
        page.fill("#smart-title", "E2E Smart Dramas")
        page.get_by_label("Rule 2 genre").select_option(label="Drama")
        page.click("[data-action=smart-save]")
        wait_for(
            lambda: db.get().scalar("SELECT title FROM collections WHERE id=?", (saved_id,)) == "E2E Smart Dramas",
            timeout=5,
            what="smart collection renamed in place",
        )
        assert db.get().scalar("SELECT plex_key FROM collections WHERE id=?", (saved_id,)) == saved_plex_key

        # Stop managing keeps the smart collection in Plex
        page.click("[data-saved-smart='E2E Smart Dramas'] [data-action=smart-stop-managing]")
        page.get_by_role("dialog").get_by_role("button", name="Stop managing").click()
        wait_for(
            lambda: db.get().one("SELECT id FROM collections WHERE id=?", (saved_id,)) is None,
            timeout=5,
            what="smart collection stopped managing",
        )
        assert saved_plex_key in world.plex.collections

        # Clean up temporary smart-rule movies, smart collection & library before link crawl
        world.plex.collections.pop(saved_plex_key, None)
        hub_ident = f"custom.collection.1.{saved_plex_key}"
        if hub_ident in world.plex.hub_order.get("1", []):
            world.plex.hub_order["1"].remove(hub_ident)
        for mk in temp_keys:
            world.plex.items.pop(mk, None)
        world.plex.sections.pop("3", None)
        world.plex.hub_order.pop("3", None)
        db.get().execute("DELETE FROM libraries WHERE key='3'")
        steps.ok("Smart collections: preview, save, watch-state refresh, Home toggle, edit, stop managing and phone layout", page)

        # 42k — Grouped collections: dry-run preview, phone layout
        g_resp = page.request.post(
            BASE + "/api/flows",
            headers={"X-Programarr": "1", "Content-Type": "application/json"},
            data={
                "name": "Grouped Decades E2E",
                "graph": {
                    "nodes": [
                        {"id": "src1", "type": "plex_library", "config": {"library": "1"}, "position": {"x": 0, "y": 0}},
                        {"id": "grp1", "type": "grouped_collections", "config": {
                            "dimension": "decade",
                            "name": "E2E {group}",
                            "min_titles": 2,
                            "max_groups": 10,
                            "max_items": None,
                            "sync": "mirror",
                            "order": "alpha",
                            "sort_title": "",
                        }, "position": {"x": 320, "y": 0}},
                    ],
                    "edges": [{"source": "src1", "port": "out", "target": "grp1"}],
                },
            },
        )
        assert g_resp.ok, g_resp.text()
        g_flow_id = g_resp.json()["id"]
        goto(page, f"/flows/{g_flow_id}")
        page.wait_for_selector("[data-node=grp1]")
        page.click("[data-action=dry-run]")
        page.wait_for_url(re.compile(r".*/flows/runs/\d+$"))
        page.wait_for_selector("[data-grouped=grp1]")
        grouped_text = page.inner_text("[data-grouped=grp1]")
        assert "eligible group" in grouped_text
        assert "E2E 2020s" in grouped_text
        assert world.plex.find_collection("E2E 2020s") is None

        # Phone width check on run page with grouped summary
        page.set_viewport_size({"width": 390, "height": 844})
        overflow = page.evaluate("() => document.documentElement.scrollWidth > window.innerWidth + 1")
        assert not overflow, "Grouped collections run page overflows horizontally at phone width"
        page.set_viewport_size({"width": 1360, "height": 900})

        # Clean up temporary grouped flow
        page.request.delete(BASE + f"/api/flows/{g_flow_id}", headers={"X-Programarr": "1"})
        steps.ok("Grouped collections: dry-run preview card and phone layout", page)

        # 42k2 — Complete TV Shows from Sonarr library
        goto(page, "/flows")
        page.click("[data-action=new-flow]")
        page.fill("[role=dialog] input", "Complete TV Shows")
        page.click("[role=dialog] button[type=submit]")
        page.wait_for_url(re.compile(r".*/flows/\d+$"))
        page.click("[data-add-menu=source]")
        page.wait_for_selector(".add-menu [data-add=sonarr_library]")
        page.click(".add-menu [data-add=sonarr_library]")
        panel = page.locator("[data-panel=sonarr_library1]")
        panel.locator("button[data-option=ended]").click()
        panel.locator("select[data-field=files]").select_option("complete")
        panel.locator("select[data-field=quality_profile] option[value='']").wait_for(state="attached")
        assert panel.locator("select[data-field=quality_profile]").input_value() == ""
        assert panel.locator("select[data-field=root_folder]").input_value() == ""
        page.click("[data-action=close-panel]")
        page.click("[data-add-menu=output]")
        page.click(".add-menu [data-add=collection]")
        panel = page.locator("[data-panel=collection1]")
        panel.locator("select[data-field=library]").select_option("2")
        panel.locator("input[data-field=name]").fill("Complete TV Shows")
        page.click("[data-action=close-panel]")
        drag(page, page.locator("[data-node=sonarr_library1] .react-flow__handle.source"),
             page.locator("[data-node=collection1] .react-flow__handle.target"))
        page.wait_for_selector("[data-checks=ok]")
        page.click("[data-action=save]")
        page.wait_for_selector("text=Unsaved", state="detached")
        page.click("[data-action=dry-run]")
        page.wait_for_url(re.compile(r".*/flows/runs/\d+$"))
        page.wait_for_selector(".output-card [data-output=collection1]")
        run_text = page.inner_text("main")
        assert "Complete TV Shows" in run_text and "Andor" in run_text, run_text
        assert "1 of 1 matched" in run_text, run_text
        page.set_viewport_size({"width": 390, "height": 844})
        assert not page.evaluate("() => document.documentElement.scrollWidth > window.innerWidth + 1"), (
            "Sonarr library run page overflows horizontally at phone width"
        )
        page.set_viewport_size({"width": 1360, "height": 900})
        steps.ok("Sonarr library: Complete TV Shows flow and dry run", page)

        # 42k3 — TMDB Discover: Swiss streaming provider, stale provider clearing, and Lists/Flows parity
        goto(page, "/lists")
        form.get_by_role("button", name="TMDB Discover", exact=True).click()
        region_sel = form.locator("select[data-field=region]")
        provider_sel = form.locator("select[data-field=provider]")
        assert provider_sel.is_disabled()

        region_sel.select_option("CH")
        provider_sel.locator("option[value='210']").wait_for(state="attached")  # Sky Show (CH-only)
        provider_sel.select_option("210")
        assert provider_sel.input_value() == "210"

        # Switching region to Germany (DE), where Sky Show (210) is absent, clears the stale provider selection.
        region_sel.select_option("DE")
        provider_sel.locator("option[value='30']").wait_for(state="attached")  # WOW (DE)
        wait_for(lambda: provider_sel.input_value() == "", timeout=5, what="stale watch provider cleared on region change")

        # Discover highly rated movies on Netflix (8) subscription in Switzerland (CH).
        region_sel.select_option("CH")
        provider_sel.locator("option[value='8']").wait_for(state="attached")
        provider_sel.select_option("8")
        form.locator("select[data-field=sort]").select_option("rating")
        form.locator("input[data-field=min_score]").fill("7.5")
        assert form.locator("select[data-field=monetization]").input_value() == "flatrate"

        page.set_viewport_size({"width": 390, "height": 844})
        assert not page.evaluate("() => document.documentElement.scrollWidth > window.innerWidth + 1"), (
            "TMDB Discover form overflows horizontally at phone width"
        )
        page.set_viewport_size({"width": 1360, "height": 900})

        swiss_hits = ["Guarding Stars", "Heartland"]
        assert preview("tmdb_discover") == swiss_hits

        # Same saved query in a flow dry run produces the exact same titles with zero external writes.
        goto(page, "/flows")
        page.click("[data-action=new-flow]")
        page.fill("[role=dialog] input", "Swiss Netflix Movies")
        page.click("[role=dialog] button[type=submit]")
        page.wait_for_url(re.compile(r".*/flows/\d+$"))
        discover_flow_id = int(page.url.rsplit("/", 1)[-1])
        page.click("[data-add-menu=source]")
        page.click(".add-menu [data-add=tmdb_discover]")
        panel = page.locator("[data-panel=tmdb_discover1]")
        panel.locator("select[data-field=region]").select_option("CH")
        panel.locator("select[data-field=provider] option[value='8']").wait_for(state="attached")
        panel.locator("select[data-field=provider]").select_option("8")
        panel.locator("select[data-field=sort]").select_option("rating")
        panel.locator("input[data-field=min_score]").fill("7.5")
        page.click("[data-action=close-panel]")
        add_node("radarr1", "output", "tmdb_discover1", "out", quality_profile="1", root_folder="/data/movies")
        page.wait_for_selector("[data-checks=ok]")
        page.click("[data-action=save]")
        page.wait_for_selector("text=Unsaved", state="detached")
        radarr_before = (world.radarr.writes, len(world.radarr.titles))
        page.click("[data-action=dry-run]")
        page.wait_for_url(re.compile(r".*/flows/runs/\d+$"))
        page.wait_for_selector(".output-card [data-output=radarr1]")
        flow_titles = [row.get_attribute("data-title") for row in page.locator(".flow-title").all()]
        assert flow_titles == swiss_hits, flow_titles
        assert (world.radarr.writes, len(world.radarr.titles)) == radarr_before
        page.request.delete(BASE + f"/api/flows/{discover_flow_id}", headers={"X-Programarr": "1"})
        steps.ok("TMDB Discover: Swiss Netflix movies, stale selection clearing, and Lists/Flows parity", page)

        # 42l — A set for the movies of a franchise, picked on the page of one of them
        from app.collections import franchise_sets

        franchise = db.get().one("SELECT * FROM franchises WHERE title='Dune Filmreihe'")
        drawn = world.plex.collections[franchise["plex_key"]]["poster"]
        series, first, second = franchise["tmdb_id"], key_of("Dune"), key_of("Dune: Part Two")

        def designer_of(key: str) -> str | None:
            return db.get().scalar("SELECT designer FROM slots WHERE id=?", (f"m:{key}",))

        goto(page, f"/item/{first}")
        section = page.locator(f"[data-franchise='{series}']")
        section.get_by_text("Filme, 2 of 2 movies").wait_for()
        assert section.locator("[aria-current=page]").get_attribute("href") == f"/item/{first}"
        section.get_by_role("button", name="Pick a set").click()
        page.wait_for_selector(".picker[data-open] .set-block")
        sets = page.locator(".picker .set-block")
        assert sorted(sets.locator("h3").all_inner_texts()) == ["DIIIVOY", "MrBunker", "fwlolx", "mikenobbs"]
        complete, partly, unread = (sets.filter(has_text=name) for name in ("fwlolx", "mikenobbs", "MrBunker"))
        assert complete.get_by_test_id("coverage").inner_text() == "2 of 2 movies"
        assert complete.locator("figure").count() == 2  # the designer's poster for the collection is not among them
        assert "Movies not loaded" in unread.get_by_test_id("coverage").inner_text()
        unread.get_by_role("button", name="Load full set").click()
        unread.get_by_text("Missing: Dune: Part Two").wait_for()
        assert "1 of 2 movies" in partly.get_by_test_id("coverage").inner_text()
        page.set_viewport_size({"width": 390, "height": 844})
        assert not page.evaluate("() => document.documentElement.scrollWidth > window.innerWidth + 1"), "too wide for a phone"
        page.set_viewport_size({"width": 1360, "height": 900})
        partly.get_by_role("button", name="Apply set").click()
        wait_for(lambda: designer_of(first) == "mikenobbs", what="the poster of the set")
        section.get_by_test_id("franchise-set").wait_for()
        section.locator("[data-movie='693134']").get_by_text("Pending").wait_for()
        assert world.plex.collections[franchise["plex_key"]]["poster"] == drawn
        goto(page, "/pending")
        entry = page.locator(f".pending-list [data-slot='m:{second}']").inner_text()
        assert "Dune: Part Two (2024)" in entry and "mikenobbs (MediUX)" in entry, entry
        steps.ok("Set for a franchise: a movie gets its poster, the one the set lacks is pending", page)

        # 42m
        poster_set = franchise_sets.get("1", series)["set_key"].split(":")[1]
        world.mediux.add_to_collection_set(poster_set, "693134", "Dune: Part Two", 2024)
        goto(page, f"/collections/franchises/{franchise['id']}")
        section.get_by_role("button", name="Check set").click()
        wait_for(lambda: designer_of(second) == "mikenobbs", what="the pending poster")
        section.locator("[data-movie='693134']").get_by_text("MediUX, mikenobbs").wait_for()
        assert section.get_by_text("Pending").count() == 0
        parts = [*world.tmdb.collections[series]["parts"], (1170608, "Dune: Part Three", "2026-12-16")]
        world.tmdb.add_collection(series, "Dune Filmreihe", parts)
        world.mediux.add_to_collection_set(poster_set, "1170608", "Dune: Part Three", 2026)
        third = world.plex.add_movie("Dune: Part Three", 2026, "1170608")
        goto(page, "/")
        page.get_by_role("button", name="Sync now").click()
        wait_for(lambda: designer_of(third) == "mikenobbs", what="the poster of the new movie")
        goto(page, f"/item/{third}")
        section.get_by_text("Filme, 3 of 3 movies").wait_for()
        section.get_by_role("button", name="Unlink").click()
        page.click("[role=dialog] button[type=submit]")
        section.get_by_text("No set linked").wait_for()
        assert not franchise_sets.links() and binding_of(third) is None
        assert Path(db.get().scalar("SELECT file FROM slots WHERE id=?", (f"m:{third}",))).exists()
        world.plex.items.pop(third)
        steps.ok("A new movie of the franchise gets its poster from the set; unlinked, the files stay", page)

        # 42n — Delayed save responses keep newer flow settings and serialize overlapping saves
        s_resp = page.request.post(
            BASE + "/api/flows",
            headers={"X-Programarr": "1"},
            data={"name": "Save race check"},
        )
        assert s_resp.ok, s_resp.text()
        s_flow_id = s_resp.json()["id"]
        save_page = browser.new_page(viewport={"width": 1360, "height": 900})
        save_page.on("pageerror", lambda exc: errors.append(str(exc)))
        save_page.add_init_script(
            f"""(() => {{
                const origFetch = window.fetch.bind(window);
                window.__holdNextPut = false;
                window.__putInFlight = 0;
                window.__maxPutInFlight = 0;
                window.__putCount = 0;
                window.__releases = [];
                window.fetch = async (input, init) => {{
                    const url = typeof input === "string" ? input : (input instanceof URL ? input.toString() : input.url);
                    const method = (init?.method || (input instanceof Request ? input.method : "GET")).toUpperCase();
                    if (method === "PUT" && url.includes("/api/flows/{s_flow_id}")) {{
                        window.__putCount += 1;
                        window.__putInFlight += 1;
                        window.__maxPutInFlight = Math.max(window.__maxPutInFlight, window.__putInFlight);
                        const res = await origFetch(input, init);
                        if (window.__holdNextPut) {{
                            window.__holdNextPut = false;
                            await new Promise((resolve) => window.__releases.push(resolve));
                        }}
                        window.__putInFlight -= 1;
                        return res;
                    }}
                    return origFetch(input, init);
                }};
            }})();"""
        )
        goto(save_page, f"/flows/{s_flow_id}")
        save_page.wait_for_selector("[data-action=settings]")
        save_page.click("[data-action=settings]")
        save_page.wait_for_selector("#flow-name")

        # (a) Keyboard Ctrl+S: typing while PUT is held preserves the newer edit and keeps Unsaved visible.
        save_page.fill("#flow-name", "First edit")
        save_page.evaluate("() => { window.__holdNextPut = true; }")
        save_page.keyboard.press("Control+s")
        save_page.wait_for_function("() => window.__releases.length === 1")
        save_page.fill("#flow-name", "Second edit")
        save_page.evaluate("() => { window.__releases.shift()(); }")
        save_page.wait_for_function("() => window.__putInFlight === 0")
        assert save_page.input_value("#flow-name") == "Second edit"
        assert save_page.locator("text=Unsaved").is_visible()
        assert not save_page.locator("[data-action=save]").is_disabled()
        save_page.keyboard.press("Control+s")
        save_page.wait_for_selector("text=Unsaved", state="detached")
        saved_after_a = page.request.get(BASE + f"/api/flows/{s_flow_id}", headers={"X-Programarr": "1"}).json()
        assert saved_after_a["name"] == "Second edit", saved_after_a

        # (b) Button save + overlapping Ctrl+S: serialized (max 1 PUT in flight) and newer edit persists.
        save_page.fill("#flow-name", "Third edit")
        save_page.evaluate("() => { window.__holdNextPut = true; window.__maxPutInFlight = 0; window.__putCount = 0; }")
        save_page.click("[data-action=save]")
        save_page.wait_for_function("() => window.__releases.length === 1")
        save_page.click("[data-action=settings]")
        save_page.wait_for_selector("#flow-name")
        save_page.fill("#flow-name", "Fourth edit")
        save_page.keyboard.press("Control+s")
        save_page.wait_for_timeout(150)
        assert save_page.evaluate("() => window.__putInFlight") == 1
        assert save_page.evaluate("() => window.__maxPutInFlight") == 1
        save_page.evaluate("() => { window.__releases.shift()(); }")
        save_page.wait_for_function("() => window.__putCount === 2 && window.__putInFlight === 0")
        save_page.wait_for_selector("text=Unsaved", state="detached")
        assert save_page.input_value("#flow-name") == "Fourth edit"
        saved_after_b = page.request.get(BASE + f"/api/flows/{s_flow_id}", headers={"X-Programarr": "1"}).json()
        assert saved_after_b["name"] == "Fourth edit", saved_after_b

        save_page.set_viewport_size({"width": 390, "height": 844})
        assert not save_page.evaluate("() => document.documentElement.scrollWidth > window.innerWidth + 1"), (
            "Flow editor overflows horizontally at phone width"
        )
        save_page.set_viewport_size({"width": 1360, "height": 900})
        steps.ok("Flow editor: delayed save keeps newer edits and serializes saves", save_page)
        save_page.close()
        page.request.delete(BASE + f"/api/flows/{s_flow_id}", headers={"X-Programarr": "1"})

        # 43
        visited: set[str] = set()
        for path in MAIN_PAGES:
            goto(page, path)
            links = page.locator("a[href^='/']").evaluate_all("els => els.map(e => e.getAttribute('href'))")
            for link in [path, *links][:60]:
                target = link.split("#")[0]
                if target in visited or target.startswith(("/api/", "/img/")):
                    continue
                visited.add(target)
                goto(page, target)
                text = page.inner_text("body")
                assert "Page not found" not in text and "Cannot load" not in text, target
                broken = page.locator("img").evaluate_all("els => els.filter(e => e.complete && e.naturalWidth === 0).map(e => e.src)")
                assert not broken, (target, broken)
        steps.ok(f"All links of the main pages work ({len(visited)} pages)", page)

        # 44
        goto(page, "/settings/database")
        page.click("[data-action=back-up-database]")
        saved = page.locator("[data-backup=manual]")
        saved.wait_for()
        assert "Next " in page.inner_text("[data-next-backup]") and "KB" in saved.inner_text()
        page.get_by_role("link", name="Files", exact=True).click()
        kept = page.locator("#f-archive_keep")
        before = kept.input_value()
        kept.fill("25")
        page.click("[data-settings] button[type=submit]")
        page.wait_for_selector("text=Saved")
        later = page.request.post(BASE + "/api/flows", headers={"X-Programarr": "1"}, data={"name": "Made after the backup"})
        assert later.ok and page.request.get(BASE + f"/api/flows/{later.json()['id']}").ok
        page.get_by_role("link", name="Database", exact=True).click()
        saved.get_by_role("button", name="Restore").click()
        dialog = page.get_by_role("dialog")
        assert "The current database is backed up first" in dialog.inner_text()
        dialog.get_by_role("button", name="Restore", exact=True).click()
        page.wait_for_selector("text=Database restored")
        page.locator("[data-backup=before-restore]").wait_for()
        page.get_by_role("link", name="Files", exact=True).click()
        wait_for(lambda: kept.input_value() == before, what="the setting of then")  # the page reads everything again
        assert page.request.get(BASE + f"/api/flows/{later.json()['id']}").status == 404
        wait_for(lambda: not page.request.get(BASE + "/api/status").json()["jobs"], 60, "the sync after the restore")
        page.set_viewport_size({"width": 390, "height": 844})
        goto(page, "/settings/database")
        assert not page.evaluate("() => document.documentElement.scrollWidth > window.innerWidth + 1")
        page.set_viewport_size({"width": 1360, "height": 900})
        steps.ok("Database: backed up, changed and restored without a restart", page)

        # 45
        from app import config

        config.APP_AUTH = ""  # no password and sign-in not switched off: locked
        goto(page, "/collections")
        page.wait_for_url(re.compile(r".*/login\?next=%2Fcollections$"))
        hint = page.locator("[data-password-missing]")
        hint.wait_for()
        assert "APP_PASSWORD" in hint.inner_text() and "APP_AUTH=off" in hint.inner_text()
        assert page.locator("input[type=password]").count() == 0
        assert page.request.get(BASE + "/api/status").status == 401
        config.APP_AUTH = "off"
        steps.ok("Without APP_PASSWORD the app stays locked and names the setting", page)

        # 46
        stop(*running)
        db.close()
        with closing(sqlite3.connect(config.DATA_DIR / "programarr.db")) as conn:
            conn.execute(f"PRAGMA user_version={db.SCHEMA_VERSION + 1}")
        config.APP_PASSWORD = "e2e"  # pragma: allowlist secret
        running[:] = serve()
        goto(page, "/flows")
        page.fill("input[type=password]", "e2e")
        page.click("button[type=submit]")
        recovery = page.locator("[data-recovery]")
        recovery.wait_for()
        assert "The database comes from a newer version of Programarr" in recovery.inner_text()
        assert page.locator("nav").count() == 0 and page.request.get(BASE + "/api/status").status == 503
        page.set_viewport_size({"width": 390, "height": 844})
        assert not page.evaluate("() => document.documentElement.scrollWidth > window.innerWidth + 1")
        page.set_viewport_size({"width": 1360, "height": 900})
        steps.ok("A database from a newer version: sign-in, then only the backups", page)
        recovery.locator("[data-backup=manual]").get_by_role("button", name="Restore").click()
        page.get_by_role("dialog").get_by_role("button", name="Restore", exact=True).click()
        page.wait_for_selector("[data-recovery]", state="detached")
        page.wait_for_selector(".flow-row")
        assert page.request.get(BASE + "/api/status").ok
        goto(page, "/settings/database")
        newer = page.locator("[data-backup=before-restore]").first
        assert "Made by a newer version of Programarr" in newer.inner_text()
        assert newer.get_by_role("button", name="Restore").is_disabled()
        config.APP_PASSWORD = ""
        steps.ok("A backup restored there: the app goes on with it, the newer database is kept", page)

        assert not errors, errors
        browser.close()
    print(f"\n{steps.done} steps passed.")
    if keep:
        print(f"Programarr keeps running: {BASE}  (Ctrl+C stops)")
        while True:
            time.sleep(3600)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--keep", action="store_true")
    parser.add_argument("--shots", type=Path, default=None, help="save a screenshot after each step")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="programarr-e2e-") as tmp:
        world, *running = start_server(Path(tmp))
        try:
            return run_browser(world, running, args.keep, args.shots)
        finally:
            stop(*running)
            from app import db

            db.get().close()
            logging.shutdown()


if __name__ == "__main__":
    sys.exit(main())
