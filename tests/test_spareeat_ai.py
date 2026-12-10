"""Wishes: Gemini turns a message into a filter, plain code matches baskets.

Gemini and OpenStreetMap are faked.
"""

import json

import httpx
import pytest

from watchbot.commands import handle_update
from watchbot.config import Settings
from watchbot.gemini import GeminiError, ask_json
from watchbot.geocode import GeocodeError, find_place
from watchbot.runner import run_watchers
from watchbot.watchers.spareeat import SpareEatWatcher, parse, wishes_of
from watchbot.watchers.spareeat_ai import Place, Wish, describe, km_between, wish_matches

from .conftest import ADMIN, message
from .test_spareeat import SAMPLE, fake_api

BAKERY = "מאפיות ובתי קפה"
CARMEL = {"name": "מרכז הכרמל, חיפה", "lat": 32.806, "lon": 34.989, "km": 2}
# What OpenStreetMap knows: query -> (lat, lon)
PLACES = {"מרכז הכרמל, חיפה": (32.806, 34.989)}
# Gemini's fields for "bakeries near Carmel Center under ₪40"
CHEAP_CARMEL_BAKERIES = {
    "categories": [BAKERY],
    "keywords": [],
    "max_price": 40,
    "min_rating": None,
    "near": {"query": "מרכז הכרמל, חיפה", "km": 2},
    "pickup_after": None,
    "pickup_before": None,
}


def watcher(key: str = "gkey") -> SpareEatWatcher:
    return SpareEatWatcher(
        Settings(
            _env_file=None,
            telegram_token="t",
            admin_ids=[ADMIN],
            spareeat_email="a@b.c",
            spareeat_password="pw",
            gemini_api_key=key,
        )
    )


def gemini_says(
    answer: dict | None = None, status: int = 200, body=None, requests=None, osm_status=200
):
    """A fake Gemini that answers `answer` (as Gemini wraps it), or `status`/`body` as given.

    OpenStreetMap requests get the places in PLACES (or `osm_status` if it isn't 200).
    """

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "nominatim.openstreetmap.org":
            if osm_status != 200:
                return httpx.Response(osm_status)
            found = PLACES.get(request.url.params["q"])
            return httpx.Response(
                200, json=[{"lat": str(found[0]), "lon": str(found[1])}] if found else []
            )
        if requests is not None:
            requests.append(request)
        if body is not None or status != 200:
            return httpx.Response(status, json=body or {"error": {"message": "quota exceeded"}})
        text = json.dumps(answer)
        return httpx.Response(
            200,
            json={"candidates": [{"content": {"parts": [{"text": text}]}, "finishReason": "STOP"}]},
        )

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def answer(kind: str, store=None, wish=None, question=None) -> dict:
    return {"kind": kind, "store": store, "wish": wish, "question": question}


# ---- the Gemini client ----------------------------------------------------------------------


async def test_ask_json_sends_key_in_header_and_parses_answer():
    requests = []
    async with gemini_says({"ok": True}, requests=requests) as http:
        got = await ask_json(http, "secret-key", "gemini-x", "be brief", "hi", {"type": "object"})
    assert got == {"ok": True}
    (req,) = requests
    assert "secret-key" not in str(req.url)  # URLs get logged; the key must not be in one
    assert req.headers["x-goog-api-key"] == "secret-key"
    assert req.url.path == "/v1beta/models/gemini-x:generateContent"
    body = json.loads(req.content)
    assert body["generationConfig"]["responseJsonSchema"] == {"type": "object"}
    assert body["systemInstruction"]["parts"][0]["text"] == "be brief"


@pytest.mark.parametrize(
    ("status", "body", "error"),
    [
        (429, None, "HTTP 429: quota exceeded"),
        (200, {"promptFeedback": {"blockReason": "SAFETY"}}, "blocked: SAFETY"),
        (200, {"candidates": [{"finishReason": "MAX_TOKENS"}]}, "stopped early: MAX_TOKENS"),
        (
            200,
            {"candidates": [{"content": {"parts": [{"text": "{nope"}]}, "finishReason": "STOP"}]},
            "not JSON",
        ),
    ],
)
async def test_ask_json_errors(status, body, error):
    async with gemini_says(status=status, body=body) as http:
        with pytest.raises(GeminiError, match=error):
            await ask_json(http, "k", "m", "s", "t", {})


# ---- matching -------------------------------------------------------------------------------


def test_wish_matches_real_baskets():
    leket, meron, abulafia = (i.data for i in parse(SAMPLE))  # greengrocer ₪15, bakeries ₪35/₪25
    near_carmel = Wish(text="t", categories=[BAKERY], near=CARMEL)
    assert wish_matches(meron, near_carmel)
    assert not wish_matches(leket, near_carmel)  # a greengrocer
    assert not wish_matches(abulafia, near_carmel)  # 2.4 km away

    assert wish_matches(abulafia, Wish(text="t", max_price=25, keywords=["abulafia"]))
    assert not wish_matches(meron, Wish(text="t", max_price=30, keywords=["מירון"]))
    assert wish_matches(meron, Wish(text="t", keywords=["מירון"], pickup_after="18:00"))
    assert not wish_matches(abulafia, Wish(text="t", keywords=["abulafia"], pickup_after="18:00"))
    assert wish_matches(abulafia, Wish(text="t", keywords=["abulafia"], pickup_before="09:00"))
    assert not wish_matches(meron, Wish(text="t", keywords=["מירון"], pickup_before="12:00"))


def test_min_rating_needs_a_rated_store():
    wish = Wish(text="t", keywords=["x"], min_rating=4.3)
    assert wish_matches({"RestaurantName": "x", "TotalRate": 4.5, "NumOfRates": 40}, wish)
    assert not wish_matches({"RestaurantName": "x", "TotalRate": 4.1, "NumOfRates": 40}, wish)
    assert not wish_matches({"RestaurantName": "x", "TotalRate": 0, "NumOfRates": 0}, wish)


def test_distance():
    assert km_between(32.0853, 34.7818, 31.7683, 35.2137) == pytest.approx(54, abs=1)  # TA-JLM


def test_bad_values_from_gemini_are_dropped():
    wish = Wish(
        text="t",
        categories=[BAKERY, "Sushi"],
        keywords=[" x", "pizza "],
        min_rating=9,
        pickup_after="6pm",
        near={**CARMEL, "km": 500},
    )
    assert wish.categories == [BAKERY]
    assert wish.keywords == ["pizza"]  # 1-letter words would match almost every store
    assert wish.min_rating == 5 and wish.pickup_after is None and wish.near.km == 50


def test_describe():
    wish = Wish(text="t", categories=[BAKERY], max_price=30, near=CARMEL, pickup_after="18:00")
    link = "https://www.openstreetmap.org/?mlat=32.80600&mlon=34.98900#map=15/32.80600/34.98900"
    assert describe(wish) == (
        f'🥐 Bakeries & cafés · up to ₪30 · 📍 within 2 km of <a href="{link}">מרכז הכרמל, חיפה</a>'
        " · 🕒 pickup after 18:00"
    )


# ---- messages -------------------------------------------------------------------------------


async def test_a_description_becomes_a_wish():
    w = watcher()
    text = "bakeries near Carmel Center up to 40 shekels"
    async with gemini_says(answer("wish", wish=CHEAP_CARMEL_BAKERIES)) as http:
        filters, reply = await w.text(http, {"stores": ["טיבי"]}, text, [])
    assert filters["stores"] == ["טיבי"]  # kept
    (wish,) = wishes_of(filters)
    assert wish.text == text and wish.max_price == 40
    assert wish.near == Place(name="מרכז הכרמל, חיפה", lat=32.806, lon=34.989, km=2)
    assert "Got it" in reply.text and "within 2 km of <a href=" in reply.text
    assert reply.buttons[-1][0][0] == "❌ Wish 1"
    assert json.loads(json.dumps(filters)) == filters  # saved in users.json as is

    meron = parse(SAMPLE)[1]
    assert w.matches(meron, filters)
    assert not w.matches(parse(SAMPLE)[0], filters)


async def test_same_wish_twice_replaces_it_and_button_removes_it():
    w = watcher()
    async with gemini_says(answer("wish", wish=CHEAP_CARMEL_BAKERIES)) as http:
        filters, _ = await w.text(http, {}, "bakeries in carmel", [])
        filters, reply = await w.text(http, filters, "Bakeries in Carmel", [])
    assert len(wishes_of(filters)) == 1

    remove = reply.buttons[-1][0][1].removeprefix("spareeat:")
    assert len(remove.encode()) <= 64 - len("spareeat:")
    filters, reply = w.button(filters, remove, [])
    assert wishes_of(filters) == [] and "Removed that wish" in reply.text


async def test_a_wish_without_a_place_asks_where():
    w = watcher()
    everywhere = {**CHEAP_CARMEL_BAKERIES, "near": None}
    async with gemini_says(answer("wish", wish=everywhere)) as http:
        filters, reply = await w.text(http, {}, "cheap bakeries", [])
    assert filters == {} and "Where?" in reply.text


async def test_place_not_on_the_map():
    nowhere = {**CHEAP_CARMEL_BAKERIES, "near": {"query": "שכונה שלא קיימת, חיפה", "km": 2}}
    async with gemini_says(answer("wish", wish=nowhere)) as http:
        filters, reply = await watcher().text(http, {}, "bakeries in the made-up place", [])
    assert filters == {}
    assert "couldn't find <b>שכונה שלא קיימת, חיפה</b> on the map" in reply.text


async def test_map_search_down():
    async with gemini_says(answer("wish", wish=CHEAP_CARMEL_BAKERIES), osm_status=503) as http:
        filters, reply = await watcher().text(http, {}, "bakeries near the carmel", [])
    assert filters == {} and "couldn't look up that place" in reply.text


async def test_find_place_identifies_the_app_and_searches_israel_only():
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=[{"lat": "32.8", "lon": "34.98", "display_name": "x"}])

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        assert await find_place(http, "מרכז הכרמל, חיפה") == (32.8, 34.98)
    (req,) = requests
    assert req.headers["User-Agent"] == "watchbot-telegram-bot/0.1"  # required by OSM's policy
    assert req.url.params["countrycodes"] == "il" and req.url.params["limit"] == "1"


async def test_find_place_bad_response():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"error": "?"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        with pytest.raises(GeocodeError):
            await find_place(http, "x")


async def test_store_name_from_gemini_is_added():
    async with gemini_says(answer("store", store="Tibi")) as http:
        filters, reply = await watcher().text(http, {}, "I'd like Tibi please", [])
    assert filters == {"stores": ["Tibi"]} and "Added" in reply.text


async def test_add_remove_list_keywords_skip_gemini():
    requests = []
    async with gemini_says(answer("unclear"), requests=requests) as http:
        filters, _ = await watcher().text(http, {}, "add Cafe Lu", [])
        filters, _ = await watcher().text(http, filters, "list", [])
    assert filters == {"stores": ["Cafe Lu"]} and requests == []


async def test_known_store_skips_gemini():
    requests = []
    async with gemini_says(answer("unclear"), requests=requests) as http:
        filters, _ = await watcher().text(http, {}, "טיבי", ["קונדיטורית טיבי"])
    assert filters == {"stores": ["טיבי"]} and requests == []


async def test_unclear_shows_geminis_reply():
    reply_text = "I can't see what's inside baskets, but I can filter by store type."
    async with gemini_says(answer("unclear", question=reply_text)) as http:
        filters, reply = await watcher().text(http, {}, "vegan baskets only", [])
    assert filters == {} and reply.text.startswith("I can&#x27;t see")


async def test_gemini_down():
    w = watcher()
    async with gemini_says(status=503) as http:
        filters, reply = await w.text(http, {}, "bakeries in haifa under 30 shekels", [])
        assert filters == {} and "couldn't understand" in reply.text
        filters, reply = await w.text(http, {}, "Cafe Lu", [])  # short: taken as a store
    assert filters == {"stores": ["Cafe Lu"]}


async def test_without_a_key_messages_are_store_names():
    async with gemini_says(answer("unclear"), requests=(requests := [])) as http:
        filters, reply = await watcher(key="").text(http, {}, "bakeries in haifa", [])
    assert filters == {"stores": ["bakeries in haifa"]} and requests == []
    assert "describe" not in reply.text


async def test_plain_message_goes_through_gemini(ctx):
    ctx.watchers = {"spareeat": watcher()}
    async with gemini_says(answer("wish", wish=CHEAP_CARMEL_BAKERIES)) as http:
        ctx.http = http
        await handle_update(ctx, message(1, ADMIN, "bakeries near the Carmel"))
        await handle_update(ctx, message(2, ADMIN, "/spareeat cheap bakeries near the Carmel"))
    assert len(ctx.state.subscriptions[ADMIN]["spareeat"]["wishes"]) == 2
    assert all("Got it" in text for text in ctx.tg.to(ADMIN))


async def test_wish_alert_end_to_end(ctx):
    ctx.watchers = {"spareeat": watcher()}
    wish = Wish(text="t", categories=[BAKERY], near=CARMEL)
    ctx.state.subscriptions = {ADMIN: {"spareeat": {"wishes": [wish.model_dump(mode="json")]}}}
    async with fake_api() as http:
        ctx.http = http
        await run_watchers(ctx)
        await run_watchers(ctx)
    (alert,) = ctx.tg.to(ADMIN)
    assert "מאפיית מירון" in alert
