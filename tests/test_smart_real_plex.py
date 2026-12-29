"""Optional real-Plex smoke test for native smart collections (Task 07).

Skipped by default so automated runs never contact a live Plex server.
To run manually against a disposable test collection:

    PROGRAMARR_REAL_PLEX_URL=http://plex.local:32400 \
    PROGRAMARR_REAL_PLEX_TOKEN=... \
    PROGRAMARR_REAL_PLEX_SECTION=1 \
    PROGRAMARR_REAL_PLEX_ALLOW_WRITE=1 \
    pytest -q tests/test_smart_real_plex.py
"""
from __future__ import annotations

import os
import time

import pytest

from app.collections import smart
from app.plex import TYPE_MOVIE, Plex

_URL = os.environ.get("PROGRAMARR_REAL_PLEX_URL", "").strip()
_TOKEN = os.environ.get("PROGRAMARR_REAL_PLEX_TOKEN", "").strip()
_SECTION = os.environ.get("PROGRAMARR_REAL_PLEX_SECTION", "").strip()
_ALLOW_WRITE = os.environ.get("PROGRAMARR_REAL_PLEX_ALLOW_WRITE", "") == "1"

pytestmark = pytest.mark.skipif(
    not (_URL and _TOKEN and _SECTION and _ALLOW_WRITE),
    reason="Real-Plex smoke test requires PROGRAMARR_REAL_PLEX_{URL,TOKEN,SECTION} and ALLOW_WRITE=1",
)


async def test_real_plex_smart_collection_round_trip():
    plex = Plex(_URL, _TOKEN)
    ident = await plex.identity()
    supported, note = smart._support_status(ident.get("version"))
    assert supported, note

    title = f"Programarr Smart Smoke {int(time.time())}"
    rule_1 = smart.validate_rule({
        "conditions": [{"field": "unplayed", "op": "is", "value": True}],
        "sort": "added_desc",
        "limit": 5,
    })
    query_1 = smart.compile_smart_query(rule_1)
    created = await plex.create_smart_collection(_SECTION, TYPE_MOVIE, title, query_1)
    rating_key = str(created["ratingKey"])
    try:
        meta_1 = await plex.collection(rating_key)
        assert meta_1 is not None and smart._content_matches(meta_1, _SECTION, query_1)
        _ = await plex.collection_items(rating_key)

        rule_2 = smart.validate_rule({
            "conditions": [{"field": "unplayed", "op": "is", "value": False}],
            "sort": "title_asc",
            "limit": 3,
        })
        query_2 = smart.compile_smart_query(rule_2)
        await plex.update_smart_collection(rating_key, _SECTION, query_2)
        meta_2 = await plex.collection(rating_key)
        assert meta_2 is not None and smart._content_matches(meta_2, _SECTION, query_2)
    finally:
        await plex.delete_collection(rating_key)
