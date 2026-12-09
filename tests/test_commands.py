from watchbot.commands import process_updates
from watchbot.state import User

from .conftest import ADMIN, NOW, callback, message
from .test_runner import FakeWatcher

STRANGER = 42


async def run(ctx, *updates):
    ctx.tg.updates = list(updates)
    await process_updates(ctx)


async def test_stranger_start_asks_admin_for_approval(ctx):
    await run(ctx, message(1, STRANGER, "/start"))

    assert ctx.state.pending == {STRANGER: "Dana"}
    assert "asked the admin" in ctx.tg.to(STRANGER)[0]
    (admin_msg,) = [s for s in ctx.tg.sent if s[0] == ADMIN]
    assert "wants access" in admin_msg[1]
    assert admin_msg[2] == [
        [("✅ Approve", f"approve:{STRANGER}"), ("❌ Deny", f"deny:{STRANGER}")]
    ]
    assert ctx.state.tg_offset == 2


async def test_repeated_start_does_not_spam_admin(ctx):
    await run(ctx, message(1, STRANGER, "/start"), message(2, STRANGER, "/start"))
    assert len(ctx.tg.to(ADMIN)) == 1
    assert "still waiting" in ctx.tg.to(STRANGER)[1]


async def test_stranger_other_commands_are_refused(ctx):
    ctx.watchers = {"fake": FakeWatcher()}
    await run(ctx, message(1, STRANGER, "/subscribe fake"))
    assert ctx.state.subscriptions == {}
    assert ctx.state.pending == {}
    assert "private bot" in ctx.tg.to(STRANGER)[0]


async def test_admin_approves(ctx):
    await run(ctx, message(1, STRANGER, "/start"), callback(2, ADMIN, f"approve:{STRANGER}"))

    assert STRANGER in ctx.state.users
    assert ctx.state.pending == {}
    assert "You're in" in ctx.tg.to(STRANGER)[-1]
    assert "Approved" in ctx.tg.edited[0][2]


async def test_admin_denies(ctx):
    await run(ctx, message(1, STRANGER, "/start"), callback(2, ADMIN, f"deny:{STRANGER}"))
    assert STRANGER not in ctx.state.users
    assert ctx.state.pending == {}
    assert "declined" in ctx.tg.to(STRANGER)[-1]


async def test_non_admin_cannot_approve(ctx):
    await run(ctx, message(1, STRANGER, "/start"), callback(2, 77, f"approve:{STRANGER}"))
    assert STRANGER not in ctx.state.users
    assert ctx.tg.answered == [("cb2", "Admins only")]


async def test_subscribe_and_unsubscribe(ctx):
    ctx.watchers = {"fake": FakeWatcher()}
    await run(ctx, message(1, ADMIN, "/subscribe fake"), message(2, ADMIN, "/subscribe nope"))
    assert ctx.state.subscriptions == {ADMIN: {"fake": {}}}
    assert "Usage" in ctx.tg.to(ADMIN)[1]

    await run(ctx, message(3, ADMIN, "/unsubscribe fake"))
    assert ctx.state.subscriptions == {ADMIN: {}}


async def test_admin_commands_are_admin_only(ctx):
    ctx.state.users[STRANGER] = _user()
    await run(ctx, message(1, STRANGER, "/users"))
    assert ctx.tg.to(STRANGER) == ["⛔ Admins only."]


async def test_remove_user(ctx):
    ctx.state.users[STRANGER] = _user()
    ctx.state.subscriptions[STRANGER] = {"fake": {}}
    await run(ctx, message(1, ADMIN, f"/remove {STRANGER}"))
    assert STRANGER not in ctx.state.users
    assert STRANGER not in ctx.state.subscriptions


async def test_group_messages_are_ignored(ctx):
    update = message(1, STRANGER, "/start")
    update["message"]["chat"]["type"] = "group"
    await run(ctx, update)
    assert ctx.tg.sent == []


def _user():
    return User(name="Dana", approved_at=NOW)


async def test_watcher_command_subscribes_and_updates_filters(ctx):
    class Configurable(FakeWatcher):
        def command(self, filters, args):
            return {"words": [*filters.get("words", []), *args]}, "ok"

    ctx.watchers = {"fake": Configurable()}
    await run(ctx, message(1, ADMIN, "/fake hello world"))
    assert ctx.state.subscriptions == {ADMIN: {"fake": {"words": ["hello", "world"]}}}
    assert ctx.tg.to(ADMIN) == ["ok"]


async def test_strangers_cannot_use_watcher_commands(ctx):
    ctx.watchers = {"fake": FakeWatcher()}
    await run(ctx, message(1, STRANGER, "/fake"))
    assert ctx.state.subscriptions == {}
