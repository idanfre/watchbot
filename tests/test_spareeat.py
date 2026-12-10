import copy
import json
from pathlib import Path

import httpx
import pytest

from watchbot.config import Settings
from watchbot.runner import run_watchers
from watchbot.watchers.base import LoginFailed
from watchbot.watchers.spareeat import SpareEatError, SpareEatWatcher, login, parse, short_id

from .conftest import ADMIN

SAMPLE = json.loads((Path(__file__).parent / "fixtures" / "spareeat_sample.json").read_text())


def watcher() -> SpareEatWatcher:
    return SpareEatWatcher(
        Settings(
            _env_file=None,
            telegram_token="t",
            admin_ids=[1],
            spareeat_email="a@b.c",
            spareeat_password="pw",
        )
    )


def fake_api(search_body=SAMPLE, login_body=None, calls=None) -> httpx.AsyncClient:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["User-Agent"].startswith("okhttp/")  # else Cloudflare says 403
        if calls is not None:
            calls.append((request.url.path, json.loads(request.content)))
        if request.url.path.endswith("/Login"):
            return httpx.Response(200, json=login_body or {"Token": "tok", "Message": ""})
        return httpx.Response(200, json=search_body)

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def with_tibi_basket(items_left: int = 2) -> dict:
    """The real sample, but Tibi (sold out in it) has baskets."""
    body = copy.deepcopy(SAMPLE)
    body["Results"][0]["ItemsLeft"] = items_left
    return body


def test_parse_keeps_only_orderable_baskets():
    # Sample is real data: Tibi and Cafe Shahar sold out, Patio has no basket (ProductId null).
    items = parse(SAMPLE)
    assert [i.key for i in items] == ["3942:2026-12-08", "542:2026-12-08", "436:2026-12-09"]

    meron = items[1]
    assert "מאפיית מירון" in meron.text and "5 left" in meron.text
    assert "₪35 (-50%)" in meron.text and "today 20:00-20:30" in meron.text
    assert meron.photo_url.startswith("http://api.spareeat.com/")
    assert "tomorrow 07:30-11:00" in items[2].text


def test_matches_favourites_in_hebrew_or_english():
    w = watcher()
    tibi = parse(with_tibi_basket())[0]
    assert w.matches(tibi, {"stores": ["טיבי"]})
    assert w.matches(tibi, {"stores": ["tibi"]})
    assert not w.matches(tibi, {"stores": ["מירון"]})
    assert not w.matches(tibi, {"stores": []})  # no favourites = no alerts


CATALOG = ["Meron Bakery - Carmel Center", "קונדיטורית טיבי", "מאפיית מירון - מרכז הכרמל"]


def test_command_add_remove_list():
    w = watcher()
    filters, reply = w.command({}, ["add", "טיבי"], [])
    assert filters == {"stores": ["טיבי"]} and "Added" in reply.text
    assert reply.buttons == [[("❌ טיבי", f"spareeat:rm:{short_id('טיבי')}")]]
    filters, _ = w.command(filters, ["add", "טיבי"], [])  # no duplicates
    filters, _ = w.command(filters, ["add", "Cafe", "Lu"], [])  # multi-word names
    assert filters == {"stores": ["טיבי", "Cafe Lu"]}
    filters, reply = w.command(filters, ["remove", "cafe lu"], [])
    assert filters == {"stores": ["טיבי"]} and "Removed" in reply.text
    filters, reply = w.command(filters, [], [])
    assert "טיבי" in reply.text
    filters, reply = w.command(filters, ["remove", "טיבי"], [])
    assert filters == {"stores": []} and "no alerts" in reply.text and reply.buttons is None


def test_command_without_add_keyword_adds():
    filters, reply = watcher().command({}, ["מאפיית", "מירון"], [])
    assert filters == {"stores": ["מאפיית מירון"]} and "Added" in reply.text


def test_known_store_has_no_warning():
    _, reply = watcher().command({}, ["טיבי"], CATALOG)
    assert "⚠️" not in reply.text


def test_typo_warns_and_suggests_a_fix():
    w = watcher()
    filters, reply = w.command({}, ["טיבו"], CATALOG)
    assert filters == {"stores": ["טיבו"]}  # kept: the store may just be missing right now
    assert "don't see a store called <b>טיבו</b>" in reply.text and "Did you mean" in reply.text
    fix_label, fix_data = reply.buttons[0][0]
    assert fix_label == "✏️ קונדיטורית טיבי"
    assert len(fix_data.encode()) <= 64  # Telegram's limit

    filters, reply = w.button(filters, fix_data.removeprefix("spareeat:"), CATALOG)
    assert filters == {"stores": ["קונדיטורית טיבי"]} and "Changed" in reply.text


def test_typo_with_nothing_close_still_warns():
    _, reply = watcher().command({}, ["zzzz"], CATALOG)
    assert "don't see" in reply.text and "Did you mean" not in reply.text


def test_remove_button():
    w = watcher()
    filters, reply = w.command({"stores": ["טיבי", "מירון"]}, [], [])
    remove_meron = reply.buttons[1][0][1].removeprefix("spareeat:")
    filters, reply = w.button(filters, remove_meron, [])
    assert filters == {"stores": ["טיבי"]} and "Removed <b>מירון</b>" in reply.text

    filters, reply = w.button(filters, remove_meron, [])  # pressed again: nothing to do
    assert filters == {"stores": ["טיבי"]}


async def test_fetch_saves_the_catalog(ctx):
    ctx.watchers = {"spareeat": watcher()}
    ctx.state.subscriptions = {ADMIN: {"spareeat": {"stores": ["טיבי"]}}}
    async with fake_api() as http:
        ctx.http = http
        await run_watchers(ctx)
    catalog = ctx.state.catalogs["spareeat"]
    assert "קונדיטורית טיבי" in catalog and "Tibi Conditory" in catalog  # sold out, still listed
    assert "Patio" in catalog


async def test_fetch_logs_in_and_sends_token():
    calls = []
    async with fake_api(calls=calls) as http:
        items = await watcher().fetch(http, {})
    assert calls == [
        ("/api/Users/Login", {"Email": "a@b.c", "Password": "pw"}),
        ("/api/Search/GetSearchResults", {"Token": "tok"}),
    ]
    assert len(items) == 3


async def test_bad_login_raises():
    async with fake_api(login_body={"Token": None, "Message": "wrong password"}) as http:
        with pytest.raises(LoginFailed, match="wrong password"):
            await login(http, "a@b.c", "nope")


async def test_wrong_password_says_so():
    def rejected(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"Message": "Password or email not match"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(rejected)) as http:
        with pytest.raises(LoginFailed, match=r"HTTP 400 \(Password or email not match\)"):
            await login(http, "a@b.c", "nope")


async def test_cloudflare_block_names_the_ray_id():
    def blocked(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, headers={"cf-ray": "a67b7f1ce99a2ec2-TLV"}, text="<html>")

    async with httpx.AsyncClient(transport=httpx.MockTransport(blocked)) as http:
        with pytest.raises(LoginFailed, match=r"blocked by Cloudflare \(Ray ID a67b7f1ce99a2ec2\)"):
            await login(http, "a@b.c", "pw")


async def test_failed_search_is_not_a_login_failure():
    async with fake_api(search_body={"error": "busy"}) as http:
        with pytest.raises(SpareEatError, match="unexpected response") as raised:
            await watcher().fetch(http, {})
    assert not isinstance(raised.value, LoginFailed)


async def test_alert_when_favourite_gets_a_basket(ctx):
    """The real use case: Tibi is sold out, later a basket appears, alert exactly once."""
    calls = []
    ctx.watchers = {"spareeat": watcher()}
    ctx.state.subscriptions = {
        ADMIN: {"spareeat": {"stores": ["טיבי"]}},
        2: {"spareeat": {"stores": ["מירון"]}},
    }

    async with fake_api(calls=calls) as http:  # Tibi sold out, Meron available
        ctx.http = http
        await run_watchers(ctx)
    assert ctx.tg.to(ADMIN) == []
    assert len(ctx.tg.to(2)) == 1 and "מירון" in ctx.tg.to(2)[0]
    assert len(calls) == 2  # one login + one search, shared by both users

    async with fake_api(search_body=with_tibi_basket()) as http:  # Tibi has baskets now
        ctx.http = http
        await run_watchers(ctx)
        await run_watchers(ctx)
    assert len(ctx.tg.to(ADMIN)) == 1 and "טיבי" in ctx.tg.to(ADMIN)[0]
    assert len(ctx.tg.to(2)) == 1  # Meron not repeated


def test_punctuation_around_names_is_ignored():
    w = watcher()
    filters, _ = w.command({}, ["טיבי."], [])
    assert filters == {"stores": ["טיבי"]}
    tibi = parse(with_tibi_basket())[0]
    assert w.matches(tibi, {"stores": ["טיבי."]})  # names saved before this fix still match
    assert not w.matches(tibi, {"stores": ["."]})
