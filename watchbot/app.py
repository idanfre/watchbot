import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx

from .commands import process_updates, sync_menus
from .config import Settings
from .context import Context
from .runner import run_watchers
from .state import load_state, save_state
from .telegram import Telegram, TelegramError
from .watchers import enabled_watchers

log = logging.getLogger(__name__)

SEEN_TTL = timedelta(days=30)
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
)


async def run_once(
    settings: Settings,
    state_path: Path,
    *,
    only: list[str] | None = None,
    force: bool = False,
    dry_run: bool = False,
) -> None:
    state = load_state(state_path)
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
            try:
                await process_updates(ctx)
            except TelegramError as exc:
                if "Unauthorized" in str(exc):
                    raise SystemExit(
                        "Telegram rejected TELEGRAM_TOKEN (401 Unauthorized). "
                        "Get the token from @BotFather and put it in .env / the GitHub secret."
                    ) from exc
                log.exception("could not process Telegram updates; running watchers anyway")
            except Exception:
                log.exception("could not process Telegram updates; running watchers anyway")
            await sync_menus(ctx)
            await run_watchers(ctx, only=only, force=force)
            state.prune_seen(ctx.now - SEEN_TTL)
        finally:
            save_state(state, state_path)
