"""A small Telegram Bot API client: just the calls watchbot needs."""

import asyncio
import logging
from typing import Any

import httpx

from .watchers.base import Buttons, Item

log = logging.getLogger(__name__)

API = "https://api.telegram.org"

__all__ = ["Buttons", "Telegram", "TelegramError"]


class TelegramError(RuntimeError):
    pass


class Telegram:
    def __init__(self, token: str, http: httpx.AsyncClient, dry_run: bool = False) -> None:
        self._token = token
        self._http = http
        self.dry_run = dry_run

    async def _call(self, method: str, **params: Any) -> Any:
        params = {k: v for k, v in params.items() if v is not None}
        url = f"{API}/bot{self._token}/{method}"
        try:
            try:
                resp = await self._http.post(url, json=params)
            except httpx.ConnectError:
                # The connection failed before the request was sent: safe to try once more.
                await asyncio.sleep(1)
                resp = await self._http.post(url, json=params)
        except httpx.HTTPError as exc:
            # Only the type: some httpx messages contain the URL, and the URL has the token.
            raise TelegramError(f"{method}: {type(exc).__name__}") from None
        try:
            data = resp.json()
        except ValueError:
            raise TelegramError(f"{method}: HTTP {resp.status_code}") from None
        if not data.get("ok"):
            raise TelegramError(f"{method}: {data.get('description', resp.status_code)}")
        return data["result"]

    async def set_webhook(self, url: str, secret: str) -> None:
        """Make Telegram POST each message to `url`, with `secret` in a header."""
        await self._call(
            "setWebhook",
            url=url,
            secret_token=secret,
            allowed_updates=["message", "callback_query"],
        )

    async def send_message(self, chat_id: int, text: str, buttons: Buttons | None = None) -> None:
        if self.dry_run:
            print(f"[dry-run] -> {chat_id}: {text}  {buttons or ''}")
            return
        await self._call(
            "sendMessage",
            chat_id=chat_id,
            text=text,
            parse_mode="HTML",
            link_preview_options={"is_disabled": True},
            reply_markup=_keyboard(buttons),
        )

    async def send_item(self, chat_id: int, item: Item) -> None:
        if item.photo_url and not self.dry_run:
            try:
                await self._call(
                    "sendPhoto",
                    chat_id=chat_id,
                    photo=item.photo_url,
                    caption=item.text,
                    parse_mode="HTML",
                )
                return
            except TelegramError as exc:
                # e.g. Telegram can't download the image: still send the alert, as text
                log.warning("photo failed (%s), sending text instead", exc)
        await self.send_message(chat_id, item.text)

    async def answer_callback(self, callback_id: str, text: str | None = None) -> None:
        if self.dry_run:
            print(f"[dry-run] answer callback: {text}")
            return
        await self._call("answerCallbackQuery", callback_query_id=callback_id, text=text)

    async def edit_message_text(
        self, chat_id: int, message_id: int, text: str, buttons: Buttons | None = None
    ) -> None:
        if self.dry_run:
            print(f"[dry-run] edit {chat_id}/{message_id}: {text}  {buttons or ''}")
            return
        try:
            await self._call(
                "editMessageText",
                chat_id=chat_id,
                message_id=message_id,
                text=text,
                parse_mode="HTML",
                link_preview_options={"is_disabled": True},
                reply_markup=_keyboard(buttons),
            )
        except TelegramError as exc:
            if "message is not modified" not in str(exc):  # pressing the same button twice
                raise

    async def set_my_commands(self, commands: list[tuple[str, str]], chat_id: int | None = None):
        """Set the "/" menu: (command without the slash, description). chat_id: one chat only."""
        if self.dry_run:
            print(f"[dry-run] commands for {chat_id or 'everyone'}: {commands}")
            return
        await self._call(
            "setMyCommands",
            commands=[{"command": c, "description": d} for c, d in commands],
            scope={"type": "chat", "chat_id": chat_id} if chat_id else {"type": "default"},
        )


def _keyboard(buttons: Buttons | None) -> dict | None:
    if not buttons:
        return None
    return {
        "inline_keyboard": [
            [{"text": label, "callback_data": data} for label, data in row] for row in buttons
        ]
    }
