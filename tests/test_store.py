import base64
import json

import httpx
import pytest

from watchbot.state import State, User, WatcherStatus
from watchbot.store import Conflict, GitHubStore, LocalStore, load, save_run, save_users

from .conftest import NOW


def full_state() -> State:
    state = State()
    state.users[123] = User(name="Dana", approved_at=NOW)
    state.subscriptions[123] = {"spareeat": {"stores": ["טיבי"]}}
    state.watchers["spareeat"] = WatcherStatus(last_run=NOW)
    state.mark_seen("spareeat", "123:x", NOW)
    state.catalogs["spareeat"] = ["קונדיטורית טיבי"]
    return state


async def test_each_file_holds_its_own_part(tmp_path):
    store = LocalStore(tmp_path)
    state = full_state()
    await save_users(store, state, None)
    await save_run(store, state, users_file_exists=True)

    users = json.loads((tmp_path / "users.json").read_text())
    run = json.loads((tmp_path / "state.json").read_text())
    assert set(users) == {"users", "pending", "subscriptions"}
    assert "users" not in run and "subscriptions" not in run and run["catalogs"]

    loaded, _, exists = await load(store)
    assert loaded == state and exists


async def test_missing_files_give_empty_state(tmp_path):
    state, version, exists = await load(LocalStore(tmp_path / "nope"))
    assert state == State() and version is None and not exists


async def test_old_single_file_still_loads_and_keeps_its_users(tmp_path):
    """Before users.json, everything was in state.json. The job must not drop the users."""
    old = full_state().model_dump(mode="json") | {"tg_offset": 5}  # old field: ignored
    (tmp_path / "state.json").write_text(json.dumps(old))
    store = LocalStore(tmp_path)

    state, _, exists = await load(store)
    assert not exists and 123 in state.users

    await save_run(store, state, exists)
    assert "123" in json.loads((tmp_path / "state.json").read_text())["users"]


def github(handler) -> GitHubStore:
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return GitHubStore(http, "me/watchbot-state", "tok")


def contents(text: str, sha: str = "abc") -> httpx.Response:
    return httpx.Response(
        200, json={"content": base64.b64encode(text.encode()).decode(), "sha": sha}
    )


async def test_github_read():
    def handler(request):
        assert request.headers["Authorization"] == "Bearer tok"
        if request.url.path.endswith("/users.json"):
            return httpx.Response(404, json={})
        return contents('{"catalogs": {"spareeat": ["טיבי"]}}', sha="s1")

    store = github(handler)
    assert await store.read("users.json") == (None, None)
    assert await store.read("state.json") == ('{"catalogs": {"spareeat": ["טיבי"]}}', "s1")


async def test_github_write_sends_the_version_and_detects_conflicts():
    sent = []

    def handler(request):
        sent.append(json.loads(request.content))
        return httpx.Response(409 if len(sent) > 1 else 200, json={})

    store = github(handler)
    await store.write("users.json", "{}", "s1")
    assert sent[0]["sha"] == "s1" and base64.b64decode(sent[0]["content"]) == b"{}"
    with pytest.raises(Conflict):
        await store.write("users.json", "{}", "s1")
