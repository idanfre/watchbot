"""Vercel serverless function: Telegram POSTs every message and button press here."""

import asyncio
import logging
import sys
from http.server import BaseHTTPRequestHandler
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from watchbot.config import Settings  # noqa: E402
from watchbot.webhook import serve  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
# httpx logs every request URL at INFO, and Telegram URLs contain the bot token.
logging.getLogger("httpx").setLevel(logging.WARNING)


class handler(BaseHTTPRequestHandler):  # noqa: N801  # Vercel looks for this name
    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        secret = self.headers.get("X-Telegram-Bot-Api-Secret-Token") or ""
        status = asyncio.run(serve(Settings(), secret, body))
        self._reply(status, "ok" if status == 200 else "no")

    def do_GET(self) -> None:
        self._reply(200, "watchbot webhook is running")  # to check the deploy in a browser

    def _reply(self, status: int, text: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", "text/plain")
        self.end_headers()
        self.wfile.write(text.encode())
