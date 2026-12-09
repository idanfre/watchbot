"""Answer one Telegram update the moment it arrives (Telegram POSTs it to api/telegram.py)."""

import hmac
import json
import logging
from datetime import UTC, datetime
from typing import Any

import httpx

from .commands import handle_update
from .config import Settings
from .context import Context
from .store import USER_FIELDS, Conflict, GitHubStore, Store, load, save_users
from .telegram import Telegram, TelegramError
from .watchers import enabled_watchers

log = logging.getLogger(__name__)

ATTEMPTS = 3


async def serve(settings: Settings, secret: str, body: bytes) -> int:
    """Check that the request is from Telegram, handle it, and return the HTTP status."""
    if not settings.webhook_secret or not hmac.compare_digest(secret, settings.webhook_secret):
        return 403  # not Telegram: only Telegram knows the secret
    try:
        update = json.loads(body)
    except ValueError:
        return 400
    async with httpx.AsyncClient(timeout=20) as http:
        store = GitHubStore(http, settings.state_repo, settings.state_repo_token)
        await handle(settings, update, store, Telegram(settings.telegram_token, http), http)
    return 200


async def handle(
    settings: Settings, update: dict, store: Store, tg: Telegram, http: httpx.AsyncClient
) -> None:
    """Handle the update, save users.json if it changed, then send the replies.

    If someone else saved users.json meanwhile, start again from the new file. Replies are
    sent only after the save, so a retry never sends a reply twice.
    Raises if the state can't be read or saved: the webhook then answers 500, and Telegram
    sends the update again later.
    """
    for _ in range(ATTEMPTS):
        state, version, users_file_exists = await load(store)
        before = state.model_dump(include=USER_FIELDS)
        outbox = Outbox()
        ctx = Context(
            settings=settings,
            state=state,
            tg=outbox,  # type: ignore[arg-type]  # same methods as Telegram
            http=http,
            watchers=enabled_watchers(settings),
            now=datetime.now(UTC),
        )
        try:
            await handle_update(ctx, update)
        except Exception:
            # A bug, not a passing problem: don't make Telegram send it again and again.
            log.exception("failed to handle an update")
            return
        # users.json doesn't exist yet: create it, which moves the users out of state.json.
        if state.model_dump(include=USER_FIELDS) != before or not users_file_exists:
            try:
                await save_users(store, state, version)
            except Conflict:
                log.info("users.json changed meanwhile, trying again")
                continue
        await outbox.send(tg)
        return
    raise Conflict(f"users.json kept changing, gave up after {ATTEMPTS} tries")


class Outbox:
    """Collects what the handlers send to Telegram, to send it later."""

    dry_run = False

    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []

    async def send_message(self, *args: Any, **kwargs: Any) -> None:
        self.calls.append(("send_message", args, kwargs))

    async def answer_callback(self, *args: Any, **kwargs: Any) -> None:
        self.calls.append(("answer_callback", args, kwargs))

    async def edit_message_text(self, *args: Any, **kwargs: Any) -> None:
        self.calls.append(("edit_message_text", args, kwargs))

    async def send(self, tg: Telegram) -> None:
        """Send everything. Never raises: the change is already saved, and an error would make
        Telegram send the update again, which would send these replies twice."""
        for method, args, kwargs in self.calls:
            try:
                await getattr(tg, method)(*args, **kwargs)
            except TelegramError as exc:  # e.g. a user blocked the bot: still send the rest
                log.warning("could not send a %s: %s", method, exc)
            except Exception:
                log.exception("could not send a %s", method)
