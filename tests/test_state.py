from datetime import timedelta

from watchbot.config import Settings
from watchbot.state import State, User, WatcherStatus, load_state, save_state

from .conftest import NOW


def test_roundtrip(tmp_path):
    state = State(tg_offset=7)
    state.users[123] = User(name="Dana", approved_at=NOW)
    state.subscriptions[123] = {"spareeat": {}}
    state.watchers["spareeat"] = WatcherStatus(last_run=NOW)
    state.mark_seen("spareeat", "123:x", NOW)

    path = tmp_path / "sub" / "state.json"
    save_state(state, path)
    assert load_state(path) == state


def test_missing_file_gives_empty_state(tmp_path):
    assert load_state(tmp_path / "nope.json") == State()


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
