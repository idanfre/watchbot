from watchbot.commands import process_updates, sync_menus
from watchbot.state import User
from watchbot.watchers.base import Reply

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
        def command(self, filters, args, catalog):
            return {"words": [*filters.get("words", []), *args]}, Reply("ok")

    ctx.watchers = {"fake": Configurable()}
    await run(ctx, message(1, ADMIN, "/fake hello world"))
    assert ctx.state.subscriptions == {ADMIN: {"fake": {"words": ["hello", "world"]}}}
    assert ctx.tg.to(ADMIN) == ["ok"]


async def test_strangers_cannot_use_watcher_commands(ctx):
    ctx.watchers = {"fake": FakeWatcher()}
    await run(ctx, message(1, STRANGER, "/fake"))
    assert ctx.state.subscriptions == {}


class TextWatcher(FakeWatcher):
    """Takes plain messages, and has a button that echoes its data."""

    intro = "Send me a word."
    takes_text = True

    def command(self, filters, args, catalog):
        return {"words": [*filters.get("words", []), *args]}, Reply("added", [[("x", "fake:x")]])

    def button(self, filters, data, catalog):
        return {"words": []}, Reply(f"pressed {data}")


async def test_plain_message_goes_to_the_text_watcher(ctx):
    ctx.watchers = {"fake": TextWatcher()}
    await run(ctx, message(1, ADMIN, "hello there"))
    assert ctx.state.subscriptions == {ADMIN: {"fake": {"words": ["hello", "there"]}}}
    assert ctx.tg.sent == [(ADMIN, "added", [[("x", "fake:x")]])]


async def test_plain_message_without_a_text_watcher_gets_help(ctx):
    ctx.watchers = {"fake": FakeWatcher()}
    await run(ctx, message(1, ADMIN, "hello"))
    assert ctx.state.subscriptions == {}
    assert "Commands" in ctx.tg.to(ADMIN)[0]


async def test_watcher_button_edits_the_message(ctx):
    ctx.watchers = {"fake": TextWatcher()}
    ctx.state.users[STRANGER] = _user()
    ctx.state.subscriptions[STRANGER] = {"fake": {"words": ["a"]}}
    await run(ctx, callback(1, STRANGER, "fake:rm:abc"))
    assert ctx.state.subscriptions[STRANGER] == {"fake": {"words": []}}
    assert ctx.tg.edited == [(STRANGER, 99, "pressed rm:abc", None)]
    assert ctx.tg.answered == [("cb1", None)]


async def test_strangers_cannot_press_watcher_buttons(ctx):
    ctx.watchers = {"fake": TextWatcher()}
    await run(ctx, callback(1, STRANGER, "fake:rm:abc"))
    assert ctx.state.subscriptions == {}
    assert ctx.tg.edited == []


async def test_welcome_starts_with_the_intro_and_hides_admin_commands(ctx):
    ctx.watchers = {"fake": TextWatcher()}
    await run(ctx, message(1, STRANGER, "/start"), callback(2, ADMIN, f"approve:{STRANGER}"))
    welcome = ctx.tg.to(STRANGER)[-1]
    assert welcome.startswith("✅ You're in!\n\nSend me a word.")
    assert "/fake" in welcome and "/users" not in welcome and "/subscribe" not in welcome


async def test_menus_are_set_once(ctx):
    ctx.watchers = {"fake": FakeWatcher()}
    await sync_menus(ctx)
    assert ("fake", "test watcher") in ctx.tg.menus[None]
    assert ("users", "List users") not in ctx.tg.menus[None]
    assert ("users", "List users") in ctx.tg.menus[ADMIN]

    ctx.tg.menus.clear()
    await sync_menus(ctx)
    assert ctx.tg.menus == {}  # unchanged, so not re-sent
