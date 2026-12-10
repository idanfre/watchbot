"""Handle a Telegram message or button press (the webhook calls handle_update)."""

import html
import json
import logging
from collections.abc import Awaitable, Callable

from .context import Context
from .state import User
from .telegram import TelegramError
from .watchers.base import Watcher

log = logging.getLogger(__name__)

Handler = Callable[[Context, int, list[str]], Awaitable[None]]


async def handle_update(ctx: Context, update: dict) -> None:
    if msg := update.get("message"):
        await on_message(ctx, msg)
    elif cb := update.get("callback_query"):
        await on_callback(ctx, cb)


async def on_message(ctx: Context, msg: dict) -> None:
    if msg.get("chat", {}).get("type") != "private":
        return  # ignore groups
    sender = msg.get("from") or {}
    uid = sender["id"]
    parts = (msg.get("text") or "").split()
    cmd = parts[0].split("@")[0].lower() if parts else ""
    args = parts[1:]

    if not ctx.is_allowed(uid):
        await on_stranger(ctx, uid, display_name(sender), cmd)
        return
    if cmd in ADMIN_COMMANDS and not ctx.is_admin(uid):
        await ctx.tg.send_message(uid, "⛔ Admins only.")
        return
    if watcher := ctx.watchers.get(cmd.removeprefix("/")):
        if args:
            await cmd_text(ctx, uid, watcher, " ".join(args))
        else:
            await cmd_watcher(ctx, uid, watcher, args)
        return
    if parts and not cmd.startswith("/") and (watcher := text_watcher(ctx)):
        await cmd_text(ctx, uid, watcher, " ".join(parts))  # e.g. a store name or a wish
        return
    if (pin := msg.get("location")) and (watcher := text_watcher(ctx)):
        subs = ctx.state.subscriptions.setdefault(uid, {})
        result = watcher.location(
            dict(subs.get(watcher.name, {})), pin["latitude"], pin["longitude"]
        )
        if result is not None:
            subs[watcher.name], reply = result
            await ctx.tg.send_message(uid, reply.text, reply.buttons)
            return
    handler = USER_COMMANDS.get(cmd) or ADMIN_COMMANDS.get(cmd) or cmd_help
    await handler(ctx, uid, args)


async def on_stranger(ctx: Context, uid: int, name: str, cmd: str) -> None:
    if cmd != "/start":
        await ctx.tg.send_message(uid, "🔒 This is a private bot. Send /start to ask for access.")
        return
    if uid in ctx.state.pending:
        await ctx.tg.send_message(uid, "⏳ Your request is still waiting for approval.")
        return
    ctx.state.pending[uid] = name
    await ctx.tg.send_message(
        uid, "👋 I asked the admin for access. I'll message you here once you're approved."
    )
    await ctx.notify_admins(
        f"🙋 <b>{html.escape(name)}</b> (<code>{uid}</code>) wants access.",
        buttons=[[("✅ Approve", f"approve:{uid}"), ("❌ Deny", f"deny:{uid}")]],
    )


async def on_callback(ctx: Context, cb: dict) -> None:
    prefix, _, rest = cb.get("data", "").partition(":")
    if prefix in ("approve", "deny"):
        await on_approval(ctx, cb, prefix, rest)
        return

    uid = cb["from"]["id"]
    watcher = ctx.watchers.get(prefix)
    if watcher is None or not ctx.is_allowed(uid):
        await ctx.tg.answer_callback(cb["id"], "This button doesn't work anymore")
        return
    subs = ctx.state.subscriptions.setdefault(uid, {})
    filters, reply = watcher.button(
        dict(subs.get(watcher.name, {})), rest, ctx.state.catalogs.get(watcher.name, [])
    )
    subs[watcher.name] = filters
    await ctx.tg.answer_callback(cb["id"])
    if msg := cb.get("message"):
        await ctx.tg.edit_message_text(
            msg["chat"]["id"], msg["message_id"], reply.text, reply.buttons
        )


async def on_approval(ctx: Context, cb: dict, action: str, target: str) -> None:
    if not ctx.is_admin(cb["from"]["id"]):
        await ctx.tg.answer_callback(cb["id"], "Admins only")
        return
    target_id = int(target)
    name = ctx.state.pending.pop(target_id, None)
    if name is None:
        await ctx.tg.answer_callback(cb["id"], "Already handled")
        return

    if action == "approve":
        ctx.state.users[target_id] = User(name=name, approved_at=ctx.now)
        await ctx.tg.send_message(target_id, "✅ You're in!\n\n" + help_text(ctx, target_id))
        result = f"✅ Approved <b>{html.escape(name)}</b>"
    else:
        await ctx.tg.send_message(target_id, "Sorry, your access request was declined.")
        result = f"❌ Denied <b>{html.escape(name)}</b>"

    await ctx.tg.answer_callback(cb["id"])
    if msg := cb.get("message"):
        await ctx.tg.edit_message_text(msg["chat"]["id"], msg["message_id"], result)


# ---- commands -------------------------------------------------------------------------------


async def cmd_start(ctx: Context, uid: int, args: list[str]) -> None:
    if ctx.is_admin(uid) and uid not in ctx.state.users:
        ctx.state.users[uid] = User(name="admin", approved_at=ctx.now)
    await cmd_help(ctx, uid, args)


async def cmd_help(ctx: Context, uid: int, args: list[str]) -> None:
    await ctx.tg.send_message(uid, help_text(ctx, uid))


async def cmd_subscribe(ctx: Context, uid: int, args: list[str]) -> None:
    name = args[0].lower() if args else ""
    if name not in ctx.watchers:
        await ctx.tg.send_message(uid, "Usage: /subscribe &lt;name&gt;\n\n" + watcher_list(ctx))
        return
    ctx.state.subscriptions.setdefault(uid, {}).setdefault(name, {})
    await ctx.tg.send_message(uid, f"🔔 Subscribed to <b>{name}</b>.")


async def cmd_unsubscribe(ctx: Context, uid: int, args: list[str]) -> None:
    name = args[0].lower() if args else ""
    subs = ctx.state.subscriptions.get(uid, {})
    if subs.pop(name, None) is None:
        await ctx.tg.send_message(uid, "You're not subscribed to that. See /status.")
        return
    await ctx.tg.send_message(uid, f"🔕 Unsubscribed from <b>{name}</b>.")


async def cmd_status(ctx: Context, uid: int, args: list[str]) -> None:
    mine = ", ".join(ctx.state.subscriptions.get(uid, {})) or "nothing yet"
    lines = [f"<b>Your subscriptions:</b> {mine}", ""]
    for name in ctx.watchers:
        st = ctx.state.watchers.get(name)
        if st is None or st.last_run is None:
            lines.append(f"• <b>{name}</b>: not checked yet")
        elif st.fail_count:
            err = html.escape(st.last_error or "")
            lines.append(f"• <b>{name}</b>: ⚠️ failing ({st.fail_count}x): <code>{err}</code>")
        else:
            lines.append(f"• <b>{name}</b>: ✅ last checked {ctx.local_time(st.last_run)}")
    await ctx.tg.send_message(uid, "\n".join(lines))


async def cmd_watcher(ctx: Context, uid: int, watcher: Watcher, args: list[str]) -> None:
    subs = ctx.state.subscriptions.setdefault(uid, {})
    filters, reply = watcher.command(
        dict(subs.get(watcher.name, {})), args, ctx.state.catalogs.get(watcher.name, [])
    )
    subs[watcher.name] = filters
    await ctx.tg.send_message(uid, reply.text, reply.buttons)


async def cmd_text(ctx: Context, uid: int, watcher: Watcher, text: str) -> None:
    subs = ctx.state.subscriptions.setdefault(uid, {})
    filters, reply = await watcher.text(
        ctx.http, dict(subs.get(watcher.name, {})), text, ctx.state.catalogs.get(watcher.name, [])
    )
    subs[watcher.name] = filters
    await ctx.tg.send_message(uid, reply.text, reply.buttons)


async def cmd_users(ctx: Context, uid: int, args: list[str]) -> None:
    lines = ["<b>Users:</b>"]
    lines += [f"• {html.escape(u.name)} <code>{i}</code>" for i, u in ctx.state.users.items()]
    if ctx.state.pending:
        lines += ["", "<b>Pending:</b>"]
        lines += [f"• {html.escape(n)} <code>{i}</code>" for i, n in ctx.state.pending.items()]
    await ctx.tg.send_message(uid, "\n".join(lines))


async def cmd_remove(ctx: Context, uid: int, args: list[str]) -> None:
    if not args or not args[0].isdigit():
        await ctx.tg.send_message(uid, "Usage: /remove &lt;user id&gt; (see /users)")
        return
    target = int(args[0])
    if ctx.is_admin(target):
        await ctx.tg.send_message(uid, "That's an admin: remove them from ADMIN_IDS instead.")
        return
    ctx.state.remove_user(target)
    await ctx.tg.send_message(uid, f"🗑 Removed <code>{target}</code>.")


USER_COMMANDS: dict[str, Handler] = {
    "/start": cmd_start,
    "/help": cmd_help,
    "/subscribe": cmd_subscribe,
    "/unsubscribe": cmd_unsubscribe,
    "/status": cmd_status,
}
ADMIN_COMMANDS: dict[str, Handler] = {
    "/users": cmd_users,
    "/remove": cmd_remove,
}


# ---- helpers --------------------------------------------------------------------------------


def help_text(ctx: Context, uid: int) -> str:
    if not ctx.watchers:
        return "No watchers are enabled yet."
    intros = [w.intro for w in ctx.watchers.values() if w.intro]
    commands = "\n".join(
        f"/{name} - {html.escape(desc)}" for name, desc in menu(ctx, ctx.is_admin(uid))
    )
    return "\n\n".join([*intros, "<b>Commands</b>\n" + commands])


def menu(ctx: Context, admin: bool) -> list[tuple[str, str]]:
    """The commands to show: (name without the slash, description)."""
    items = [(w.name, w.description) for w in ctx.watchers.values()]
    items += [("status", "When I last checked"), ("help", "How to use me")]
    if admin:
        items += [("users", "List users"), ("remove", "Remove a user (/remove <id>)")]
    return items


async def sync_menus(ctx: Context) -> None:
    """Fill in Telegram's "/" menu (admins get theirs too). Only calls Telegram when it changed."""
    admins = {admin: menu(ctx, admin=True) for admin in ctx.settings.admin_ids}
    wanted = json.dumps({"everyone": menu(ctx, admin=False), "admins": admins})
    if wanted == ctx.state.bot_commands:
        return
    try:
        await ctx.tg.set_my_commands(menu(ctx, admin=False))
        for admin, commands in admins.items():
            await ctx.tg.set_my_commands(commands, chat_id=admin)
    except TelegramError as exc:
        log.warning("could not set the command menu: %s", exc)  # retried next run
        return
    if not ctx.tg.dry_run:
        ctx.state.bot_commands = wanted


def text_watcher(ctx: Context) -> Watcher | None:
    """The watcher that plain messages go to, if exactly one takes them."""
    takers = [w for w in ctx.watchers.values() if w.takes_text]
    return takers[0] if len(takers) == 1 else None


def watcher_list(ctx: Context) -> str:
    if not ctx.watchers:
        return "No watchers are enabled yet."
    return "<b>Available</b> (send the command for its settings):\n" + "\n".join(
        f"• /{w.name} - {w.description}" for w in ctx.watchers.values()
    )


def display_name(user: dict) -> str:
    name = " ".join(p for p in (user.get("first_name"), user.get("last_name")) if p)
    if username := user.get("username"):
        name = f"{name} (@{username})" if name else f"@{username}"
    return name or str(user.get("id"))
