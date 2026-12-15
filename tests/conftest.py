import pytest

from app import config, db, http, settings
from app.arr import library as arr_library
from app.posters.sources import mediux, mediux_account
from tests.fakes.world import World

config.APP_AUTH = "off"  # tests about signing in set APP_PASSWORD or APP_AUTH themselves


@pytest.fixture
def world(tmp_path):
    config.set_data_dir(tmp_path / "data")
    config.ensure_dirs()
    db.init(tmp_path / "data" / "programarr.db")
    settings.reset_cache()
    arr_library.reset()  # Radarr's and Sonarr's lists belong to the test that read them
    mediux.reset()  # so do MediUX' renamed names and a pause
    mediux_account.reset()
    mediux_account.MIN_POLL = 0.01
    w = World(tmp_path)
    http.set_transport(w.router)
    w.configure()
    yield w
    http.set_transport(None)
    settings.reset_cache()
    from app.posters import backup, tasks

    tasks._named.clear()  # titles named by webhooks belong to this test's library
    tasks._named_keys.clear()
    backup.forget_stats()  # the counted backup folder belonged to another test
