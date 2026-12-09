from datetime import timedelta

from watchbot.config import Settings
from watchbot.state import State

from .conftest import NOW


def test_prune_seen():
    state = State()
    state.mark_seen("w", "old", NOW - timedelta(days=40))
    state.mark_seen("w", "new", NOW)
    state.prune_seen(NOW - timedelta(days=30))
    assert list(state.seen["w"]) == ["new"]


def test_admin_ids_from_env(monkeypatch):
    monkeypatch.setenv("TELEGRAM_TOKEN", "t")
    monkeypatch.setenv("ADMIN_IDS", "111, 222")
    assert Settings(_env_file=None).admin_ids == [111, 222]
