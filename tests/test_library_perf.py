"""PERF-01 query plans and PERF-02 two-phase Library API paging."""
from __future__ import annotations

from app import db
from app.posters import views
from tests.test_web import client  # noqa: F401 - fixture


def _plan(database: db.Database, sql: str, params: tuple = ()) -> str:
    return " | ".join(row["detail"] for row in database.query(f"EXPLAIN QUERY PLAN {sql}", params))


def test_hot_lookup_query_plans_use_v19_indexes(world):
    database = db.get()
    database.executemany(
        "INSERT INTO items (key, library_key, type, title, sort_title, tmdb_id, tvdb_id, imdb_id, gone, added_at) "
        "VALUES (?,?,?,?,?,?,?,?,0,?)",
        [
            (
                f"k{i}", "1" if i < 600 else "2", "movie" if i < 600 else "show",
                f"Title {i}", f"title {i}", str(10000 + i), str(20000 + i) if i >= 600 else None,
                f"tt{i:07d}", i,
            )
            for i in range(1000)
        ],
    )
    database.executemany(
        "INSERT INTO reviews (item_key, kind, status) VALUES (?,?,?)",
        [(f"k{i}", "new_item", "open") for i in range(300)],
    )
    database.executemany(
        "INSERT INTO history (at, item_key, slot_id, action) VALUES (?,?,?,?)",
        [(i, f"k{i % 1000}", f"m:k{i % 1000}", "write") for i in range(3000)],
    )
    database.execute("ANALYZE")

    history_plan = _plan(
        database,
        "SELECT action FROM history WHERE slot_id=? AND action IN ('write','remove') ORDER BY id DESC LIMIT 1",
        ("m:k42",),
    )
    assert "history_slot_id" in history_plan and "SCAN history" not in history_plan

    review_plan = _plan(
        database,
        "SELECT COUNT(*) FROM reviews r WHERE r.item_key=? AND r.status='open'",
        ("k42",),
    )
    assert "COVERING INDEX reviews_item_status" in review_plan

    tmdb_plan = _plan(database, "SELECT key FROM items WHERE gone=0 AND type='movie' AND tmdb_id=?", ("10042",))
    assert "items_tmdb" in tmdb_plan

    tvdb_plan = _plan(database, "SELECT key FROM items WHERE gone=0 AND type='show' AND tvdb_id=?", ("20700",))
    assert "items_tvdb" in tvdb_plan

    imdb_plan = _plan(database, "SELECT key FROM items WHERE gone=0 AND type='movie' AND imdb_id=?", ("tt0000042",))
    assert "items_imdb" in imdb_plan

    or_plan = _plan(
        database,
        "SELECT key FROM items WHERE gone=0 AND type='movie' AND (tmdb_id=? OR imdb_id=?)",
        ("10042", "tt0000042"),
    )
    assert "MULTI-INDEX OR" in or_plan and "SCAN items" not in or_plan

    copies_plan = _plan(
        database,
        "SELECT m.id, i.key FROM media_cache m JOIN items i ON i.gone=0 AND i.type=m.kind "
        "AND ((m.tmdb_id IS NOT NULL AND i.tmdb_id=CAST(m.tmdb_id AS TEXT)) "
        "OR (m.tvdb_id IS NOT NULL AND i.tvdb_id=CAST(m.tvdb_id AS TEXT)) "
        "OR (m.imdb_id IS NOT NULL AND i.imdb_id=m.imdb_id)) "
        "WHERE m.id IN (1, 2)",
    )
    assert "MULTI-INDEX OR" in copies_plan and "SCAN i" not in copies_plan


def test_library_paging_folds_accents_filters_and_ties(world, client):  # noqa: F811
    database = db.get()
    database.execute("INSERT INTO libraries (key, title, type, enabled) VALUES ('1', 'Movies', 'movie', 1)")
    database.execute("INSERT INTO libraries (key, title, type, enabled) VALUES ('2', 'Shows', 'show', 1)")

    # Repeated titles, accents, search/original titles, tied added_at values, and show statuses.
    movies = [
        ("m1", "Café", "cafe", "Cafe Noir", None, 100),
        ("m2", "Café", "cafe", None, "Le Café", 100),
        ("m3", "Straße", "strasse", None, None, 100),
        ("m4", "Übung", "ubung", None, None, 200),
        ("m5", "Alpha", "alpha", None, None, 300),
        ("m6", "Beta", "beta", None, None, 50),
    ]
    for key, title, sort_title, search_title, original_title, added_at in movies:
        database.execute(
            "INSERT INTO items (key, library_key, type, title, sort_title, search_title, original_title, added_at, gone) "
            "VALUES (?, '1', 'movie', ?, ?, ?, ?, ?, 0)",
            (key, title, sort_title, search_title, original_title, added_at),
        )
        database.execute(
            "INSERT INTO slots (id, item_key, kind, file, plex_state, waiting) VALUES (?, ?, 'movie', ?, ?, ?)",
            (
                f"m:{key}", key,
                None if key == "m6" else f"/movies/{key}.jpg",
                "not_local" if key == "m5" else "ok",
                1 if key == "m4" else 0,
            ),
        )
    database.execute("INSERT INTO bindings (item_key, source, set_key) VALUES ('m1', 'mediux', 'set:1')")
    database.execute("INSERT INTO reviews (item_key, kind, status) VALUES ('m3', 'new_item', 'open')")

    shows = [
        ("s1", "Ended Show", "ended show", "ended", 100),
        ("s2", "Running Show", "running show", "running", 100),
        ("s3", "Unknown Show", "unknown show", None, 100),
    ]
    for key, title, sort_title, show_status, added_at in shows:
        database.execute(
            "INSERT INTO items (key, library_key, type, title, sort_title, show_status, added_at, gone) "
            "VALUES (?, '2', 'show', ?, ?, ?, ?, 0)",
            (key, title, sort_title, show_status, added_at),
        )
        database.execute(
            "INSERT INTO slots (id, item_key, kind, file) VALUES (?, ?, 'show', ?)",
            (f"s:{key}", key, f"/tv/{key}.jpg"),
        )

    # Adjacent pages with deterministic key tie-breaker for repeated titles and tied added_at.
    p1_cards, total, p1, pages = views.library_page_rows(type="movie", sort="title", page=1, page_size=2)
    p2_cards, _, p2, _ = views.library_page_rows(type="movie", sort="title", page=2, page_size=2)
    p3_cards, _, p3, _ = views.library_page_rows(type="movie", sort="title", page=3, page_size=2)
    assert (total, p1, p2, p3, pages) == (6, 1, 2, 3, 3)
    assert [c["key"] for c in p1_cards + p2_cards + p3_cards] == ["m5", "m6", "m1", "m2", "m3", "m4"]

    a1, _, _, _ = views.library_page_rows(type="movie", sort="added", page=1, page_size=2)
    a2, _, _, _ = views.library_page_rows(type="movie", sort="added", page=2, page_size=2)
    a3, _, _, _ = views.library_page_rows(type="movie", sort="added", page=3, page_size=2)
    assert [c["key"] for c in a1 + a2 + a3] == ["m5", "m4", "m1", "m2", "m3", "m6"]

    # Accent folding across title, search_title, and original_title.
    assert [c["key"] for c in client.get("/api/library?q=cafe").json()["cards"]] == ["m1", "m2"]
    assert [c["key"] for c in client.get("/api/library?q=strasse").json()["cards"]] == ["m3"]
    assert [c["key"] for c in client.get("/api/library?q=ubung").json()["cards"]] == ["m4"]
    assert [c["key"] for c in client.get("/api/library?q=noir").json()["cards"]] == ["m1"]
    assert [c["key"] for c in client.get("/api/library?q=le%20cafe&sort=added").json()["cards"]] == ["m2"]

    # Status filters.
    assert [c["key"] for c in client.get("/api/library?type=movie&status=linked").json()["cards"]] == ["m1"]
    assert [c["key"] for c in client.get("/api/library?type=movie&status=unlinked").json()["cards"]] == [
        "m5", "m6", "m2", "m3", "m4",
    ]
    assert [c["key"] for c in client.get("/api/library?type=movie&status=pending").json()["cards"]] == ["m4"]
    assert [c["key"] for c in client.get("/api/library?type=movie&status=review").json()["cards"]] == ["m3"]
    assert [c["key"] for c in client.get("/api/library?type=movie&status=problem").json()["cards"]] == ["m5"]
    assert [c["key"] for c in client.get("/api/library?type=movie&status=no_file").json()["cards"]] == ["m6"]
    assert [c["key"] for c in client.get("/api/library?type=show&status=complete").json()["cards"]] == ["s1"]

    # Show status filters.
    assert [c["key"] for c in client.get("/api/library?type=show&show_status=ended").json()["cards"]] == ["s1"]
    assert [c["key"] for c in client.get("/api/library?type=show&show_status=running").json()["cards"]] == ["s2"]
    assert [c["key"] for c in client.get("/api/library?type=show&show_status=unknown").json()["cards"]] == ["s3"]


def test_library_api_bounds_detail_query_to_page_size(world, client, monkeypatch):  # noqa: F811
    database = db.get()
    database.execute("INSERT INTO libraries (key, title, type, enabled) VALUES ('1', 'Movies', 'movie', 1)")
    database.executemany(
        "INSERT INTO items (key, library_key, type, title, sort_title, added_at, gone) VALUES (?, '1', 'movie', ?, ?, ?, 0)",
        [(f"m{i:03d}", f"Movie {i:03d}", f"movie {i:03d}", i) for i in range(250)],
    )

    detail_key_counts: list[int] = []
    orig_query_in = database.query_in
    orig_query = database.query

    def spy_query_in(sql, values, before=(), after=()):
        items = list(values)
        if "open_reviews" in sql:
            detail_key_counts.append(len(items))
        return orig_query_in(sql, items, before=before, after=after)

    def spy_query(sql, params=()):
        if "open_reviews" in sql:
            assert "AND i.key IN (" in sql, "Full LIBRARY_SQL must not run unpaged"
        return orig_query(sql, params)

    monkeypatch.setattr(database, "query_in", spy_query_in)
    monkeypatch.setattr(database, "query", spy_query)

    res = client.get("/api/library?type=movie&sort=added&page=2")
    assert res.status_code == 200
    body = res.json()
    assert body["total"] == 250 and len(body["cards"]) == 120 and body["page"] == 2
    assert detail_key_counts == [120]

    detail_key_counts.clear()
    res_title = client.get("/api/library?type=movie&sort=title&page=3")
    assert res_title.status_code == 200
    body_title = res_title.json()
    assert body_title["total"] == 250 and len(body_title["cards"]) == 10 and body_title["page"] == 3
    assert detail_key_counts == [10]
