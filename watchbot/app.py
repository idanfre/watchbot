import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx

from .commands import sync_menus
from .config import Settings
from .context import Context
from .runner import run_watchers
from .store import LocalStore, load, save_run
from .telegram import Telegram
from .watchers import enabled_watchers

log = logging.getLogger(__name__)

SEEN_TTL = timedelta(days=30)
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
)


async def run_once(
    settings: Settings,
    state_dir: Path,
    *,
    only: list[str] | None = None,
    force: bool = False,
    dry_run: bool = False,
) -> None:
    """Run the watchers that are due. Messages are handled by the webhook, not here."""
    store = LocalStore(state_dir)
    state, _, users_file_exists = await load(store)
    async with httpx.AsyncClient(
        timeout=30, follow_redirects=True, headers={"User-Agent": USER_AGENT}
    ) as http:
        ctx = Context(
            settings=settings,
            state=state,
            tg=Telegram(settings.telegram_token, http, dry_run=dry_run),
            http=http,
            watchers=enabled_watchers(settings),
            now=datetime.now(UTC),
        )
        try:
            await sync_menus(ctx)
            await run_watchers(ctx, only=only, force=force)
            state.prune_seen(ctx.now - SEEN_TTL)
        finally:
            await save_run(store, state, users_file_exists)


async def set_webhook(settings: Settings, url: str) -> None:
    if len(settings.webhook_secret) < 16:
        raise SystemExit("Put a long random WEBHOOK_SECRET in .env first (openssl rand -hex 32).")
    async with httpx.AsyncClient(timeout=30) as http:
        await Telegram(settings.telegram_token, http).set_webhook(url, settings.webhook_secret)
