import logging
from dataclasses import dataclass
from datetime import datetime

import httpx

from .config import Settings
from .state import State
from .telegram import Buttons, Telegram, TelegramError
from .watchers.base import Watcher

log = logging.getLogger(__name__)


@dataclass
class Context:
    """Everything one run needs, passed around instead of globals."""

    settings: Settings
    state: State
    tg: Telegram
    http: httpx.AsyncClient
    watchers: dict[str, Watcher]
    now: datetime

    def is_admin(self, uid: int) -> bool:
        return uid in self.settings.admin_ids

    def is_allowed(self, uid: int) -> bool:
        return self.is_admin(uid) or uid in self.state.users

    def local_time(self, when: datetime) -> str:
        return when.astimezone(self.settings.tz).strftime("%d/%m %H:%M")

    async def notify_admins(self, text: str, buttons: Buttons | None = None) -> None:
        for admin in self.settings.admin_ids:
            try:
                await self.tg.send_message(admin, text, buttons)
            except TelegramError as exc:
                log.warning("could not notify admin %s: %s", admin, exc)
