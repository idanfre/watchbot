import json

from watchbot.config import Settings
from watchbot.state import State, User
from watchbot.store import Conflict
from watchbot.webhook import handle, serve

from .conftest import ADMIN, NOW, FakeTelegram, callback, message

STRANGER = 42


class MemoryStore:
    """Files in memory, with versions like GitHub's: a write must name the current version."""

    def __init__(self, files: dict[str, str] | None = None) -> None:
        self.files = {name: (text, 1) for name, text in (files or {}).items()}
        self.writes: list[str] = []
        self.before_write = None  # called once before the next write: simulates another writer

    async def read(self, name):
        text, version = self.files.get(name, (None, None))
        return text, version

    async def write(self, name, text, version):
        if self.before_write:
            hook, self.before_write = self.before_write, None
            hook(self)
        current = self.files.get(name, (None, None))[1]
        if current != version:
            raise Conflict(name)
        self.files[name] = (text, (current or 0) + 1)
        self.writes.append(name)

    def json(self, name):
        return json.loads(self.files[name][0])


def settings(**extra) -> Settings:
    return Settings(
        _env_file=None,
        telegram_token="t",
        admin_ids=[ADMIN],
        spareeat_email="a@b.c",
        spareeat_password="pw",
        **extra,
    )


def users_file(**users) -> str:
    state = State(users={int(uid): User(name=n, approved_at=NOW) for uid, n in users.items()})
    return state.model_dump_json(include={"users", "pending", "subscriptions"})


async def test_new_user_request_is_saved_then_admin_is_asked():
    store, tg = MemoryStore(), FakeTelegram()
    await handle(settings(), message(1, STRANGER, "/start"), store, tg, None)
    assert store.json("users.json")["pending"] == {str(STRANGER): "Dana"}
    assert "asked the admin" in tg.to(STRANGER)[0]
    assert "wants access" in tg.to(ADMIN)[0]


async def test_adding_a_store_is_saved_and_answered_with_buttons():
    store = MemoryStore({"users.json": users_file(**{str(STRANGER): "Dana"})})
    tg = FakeTelegram()
    await handle(settings(), message(1, STRANGER, "טיבי"), store, tg, None)
    subs = store.json("users.json")["subscriptions"]
    assert subs == {str(STRANGER): {"spareeat": {"stores": ["טיבי"]}}}
    ((_, text, buttons),) = tg.sent
    assert "Added" in text and buttons[0][0][0] == "❌ טיבי"


async def test_nothing_changed_means_no_commit():
    store = MemoryStore({"users.json": users_file(**{str(STRANGER): "Dana"})})
    tg = FakeTelegram()
    await handle(settings(), message(1, STRANGER, "/help"), store, tg, None)
    assert store.writes == [] and "Commands" in tg.to(STRANGER)[0]


async def test_conflict_reloads_and_keeps_both_changes_and_replies_once():
    store = MemoryStore({"users.json": users_file(**{str(STRANGER): "Dana"})})
    tg = FakeTelegram()

    def admin_approved_someone_meanwhile(s):
        s.files["users.json"] = (users_file(**{str(STRANGER): "Dana", "77": "Noa"}), 2)

    store.before_write = admin_approved_someone_meanwhile
    await handle(settings(), message(1, STRANGER, "טיבי"), store, tg, None)

    saved = store.json("users.json")
    assert set(saved["users"]) == {str(STRANGER), "77"}  # the other change is kept
    assert saved["subscriptions"][str(STRANGER)] == {"spareeat": {"stores": ["טיבי"]}}
    assert len(tg.sent) == 1  # the reply wasn't sent twice


async def test_first_message_moves_users_out_of_the_old_state_file():
    old = State(users={STRANGER: User(name="Dana", approved_at=NOW)}).model_dump_json()
    store = MemoryStore({"state.json": old})
    await handle(settings(), message(1, STRANGER, "/help"), store, FakeTelegram(), None)
    assert store.writes == ["users.json"]
    assert str(STRANGER) in store.json("users.json")["users"]


async def test_typo_check_uses_the_catalog_the_job_saved():
    store = MemoryStore(
        {
            "users.json": users_file(**{str(STRANGER): "Dana"}),
            "state.json": json.dumps({"catalogs": {"spareeat": ["קונדיטורית טיבי"]}}),
        }
    )
    tg = FakeTelegram()
    await handle(settings(), message(1, STRANGER, "טיבו"), store, tg, None)
    assert "Did you mean" in tg.to(STRANGER)[0]
    assert store.writes == ["users.json"]  # the webhook never writes state.json


async def test_a_bug_in_a_handler_saves_and_sends_nothing():
    store, tg = MemoryStore(), FakeTelegram()
    await handle(settings(), callback(1, ADMIN, "approve:not-a-number"), store, tg, None)
    assert store.writes == [] and tg.sent == []


async def test_requests_without_the_secret_are_refused():
    body = json.dumps(message(1, ADMIN, "/start")).encode()
    assert await serve(settings(webhook_secret="s3cret-s3cret-s3cret"), "wrong", body) == 403
    assert await serve(settings(), "", body) == 403  # no secret set: refuse everything


async def test_a_network_error_after_saving_does_not_fail_the_request():
    """Telegram would send the update again and the user would get the reply twice."""
    store = MemoryStore({"users.json": users_file(**{str(STRANGER): "Dana"})})
    tg = FakeTelegram()

    async def broken(*args):
        raise ConnectionError("network down")

    tg.send_message = broken
    await handle(settings(), message(1, STRANGER, "טיבי"), store, tg, None)  # doesn't raise
    assert store.writes == ["users.json"]
