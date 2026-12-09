import httpx
import pytest

from watchbot.telegram import Telegram, TelegramError


def client(handler) -> Telegram:
    return Telegram("123:SECRET", httpx.AsyncClient(transport=httpx.MockTransport(handler)))


async def test_a_failed_connection_is_tried_once_more(monkeypatch):
    monkeypatch.setattr("asyncio.sleep", lambda _: _noop())
    calls = []

    def handler(request):
        calls.append(request)
        if len(calls) == 1:
            raise httpx.ConnectError("tls handshake failed")
        return httpx.Response(200, json={"ok": True, "result": True})

    await client(handler).answer_callback("cb1")
    assert len(calls) == 2


async def test_network_errors_become_telegram_errors_without_the_token(monkeypatch):
    monkeypatch.setattr("asyncio.sleep", lambda _: _noop())

    def handler(request):
        raise httpx.ConnectError(f"cannot reach {request.url}")

    with pytest.raises(TelegramError) as info:
        await client(handler).send_message(1, "hi")
    assert "ConnectError" in str(info.value) and "SECRET" not in str(info.value)


async def _noop():
    pass
