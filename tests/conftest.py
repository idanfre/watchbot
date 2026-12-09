from datetime import UTC, datetime

import pytest

from watchbot.config import Settings
from watchbot.context import Context
from watchbot.state import State
from watchbot.telegram import TelegramError

ADMIN = 1
NOW = datetime(2026, 12, 8, 10, 0, tzinfo=UTC)


class FakeTelegram:
    """Records what the bot would send, instead of calling Telegram."""

    def __init__(self) -> None:
        self.updates: list[dict] = []
        self.sent: list[tuple[int, str, object]] = []
        self.answered: list[tuple[str, str | None]] = []
        self.edited: list[tuple[int, int, str]] = []
        self.blocked: set[int] = set()  # chat ids that raise on send
        self.menus: dict[int | None, list[tuple[str, str]]] = {}  # chat id (None = all) -> menu
        self.dry_run = False

    async def get_updates(self, offset: int) -> list[dict]:
        return [u for u in self.updates if u["update_id"] >= offset]

    async def send_message(self, chat_id, text, buttons=None) -> None:
        if chat_id in self.blocked:
            raise TelegramError("Forbidden: bot was blocked by the user")
        self.sent.append((chat_id, text, buttons))

    async def send_item(self, chat_id, item) -> None:
        await self.send_message(chat_id, item.text)

    async def answer_callback(self, callback_id, text=None) -> None:
        self.answered.append((callback_id, text))

    async def edit_message_text(self, chat_id, message_id, text, buttons=None) -> None:
        self.edited.append((chat_id, message_id, text, buttons))

    async def set_my_commands(self, commands, chat_id=None) -> None:
        self.menus[chat_id] = commands

    def to(self, chat_id: int) -> list[str]:
        return [text for cid, text, _ in self.sent if cid == chat_id]


@pytest.fixture
def ctx() -> Context:
    settings = Settings(_env_file=None, telegram_token="test", admin_ids=[ADMIN])
    return Context(
        settings=settings, state=State(), tg=FakeTelegram(), http=None, watchers={}, now=NOW
    )


def message(update_id: int, uid: int, text: str, first_name: str = "Dana") -> dict:
    return {
        "update_id": update_id,
        "message": {
            "message_id": update_id,
            "from": {"id": uid, "first_name": first_name},
            "chat": {"id": uid, "type": "private"},
            "text": text,
        },
    }


def callback(update_id: int, uid: int, data: str) -> dict:
    return {
        "update_id": update_id,
        "callback_query": {
            "id": f"cb{update_id}",
            "from": {"id": uid},
            "data": data,
            "message": {"message_id": 99, "chat": {"id": uid}},
        },
    }
