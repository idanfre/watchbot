"""Wishes: Gemini turns a message into a filter, plain code matches baskets. Gemini is faked."""

import json

import httpx
import pytest

from watchbot.commands import handle_update
from watchbot.config import Settings
from watchbot.gemini import GeminiError, ask_json
from watchbot.runner import run_watchers
from watchbot.watchers.spareeat import SpareEatWatcher, parse, wishes_of
from watchbot.watchers.spareeat_ai import Place, Wish, describe, km_between, wish_matches

from .conftest import ADMIN, message
from .test_spareeat import SAMPLE, fake_api

BAKERY = "מאפיות ובתי קפה"
CARMEL = {"name": "מרכז הכרמל, חיפה", "lat": 32.806, "lon": 34.989, "km": 2}
CARMEL_PIN = (32.8002, 34.9834)  # where a user would drop a pin
NO_PLACE = {
    "categories": [BAKERY],
    "keywords": [],
    "max_price": 40,
    "min_rating": None,
    "near": None,
    "pickup_after": None,
    "pickup_before": None,
}
# Gemini's fields for "bakeries in Haifa up to 40 shekels"
HAIFA_BAKERIES = {
    **NO_PLACE,
    "near": {"said": "Haifa", "is_city": True, "lat": 32.794, "lon": 34.9896, "km": 5},
}
# ... and for "bakeries near Carmel Center": its real guess, 10 km off (near Atlit)
CARMEL_BAKERIES = {
    **NO_PLACE,
    "near": {"said": "מרכז הכרמל", "is_city": False, "lat": 32.71, "lon": 34.99, "km": 2},
}
ROLADIN = {**NO_PLACE, "categories": [], "keywords": ["רולדין", "Roladin"]}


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


def gemini_says(answer: dict | None = None, status: int = 200, body=None, requests=None):
    """A fake Gemini that answers `answer` (as Gemini wraps it), or `status`/`body` as given."""

    def handler(request: httpx.Request) -> httpx.Response:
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


def pin_message(update_id: int, uid: int, lat: float, lon: float) -> dict:
    update = message(update_id, uid, "")
    del update["message"]["text"]
    update["message"]["location"] = {"latitude": lat, "longitude": lon}
    return update


def press(w: SpareEatWatcher, filters: dict, reply, label: str):
    """Press the button labelled `label` on `reply`."""
    data = next(d for row in reply.buttons for lab, d in row if lab == label)
    return w.button(filters, data.removeprefix("spareeat:"), [])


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
    assert describe(wish) == (
        "🥐 Bakeries & cafés · up to ₪30 · 📍 within 2 km of מרכז הכרמל, חיפה"
        " · 🕒 pickup after 18:00"
    )


# ---- messages -------------------------------------------------------------------------------


async def test_a_city_is_confirmed_with_a_button():
    w = watcher()
    text = "bakeries in Haifa up to 40 shekels"
    async with gemini_says(answer("wish", wish=HAIFA_BAKERIES)) as http:
        filters, reply = await w.text(http, {"stores": ["טיבי"]}, text, [])
    assert wishes_of(filters) == []  # not yet: waiting for ✅
    assert "<b>Haifa</b>? I'll look within 5 km of its centre" in reply.text
    assert [label for label, _ in reply.buttons[0]] == ["✅ Yes", "✏️ No"]
    assert json.loads(json.dumps(filters)) == filters  # saved in users.json as is

    filters, reply = press(w, filters, reply, "✅ Yes")
    assert filters["stores"] == ["טיבי"] and "pending" not in filters
    (wish,) = wishes_of(filters)
    assert wish.text == text and wish.max_price == 40
    assert wish.near == Place(name="Haifa", lat=32.794, lon=34.9896, km=5)
    assert "Got it" in reply.text and "within 5 km of Haifa" in reply.text

    leket, meron, _ = parse(SAMPLE)
    assert w.matches(meron, filters) and not w.matches(leket, filters)  # leket: a greengrocer


async def test_a_wrong_city_then_a_pin():
    w = watcher()
    async with gemini_says(answer("wish", wish=HAIFA_BAKERIES)) as http:
        filters, reply = await w.text(http, {}, "bakeries in Haifa up to 40 shekels", [])
    filters, reply = press(w, filters, reply, "✏️ No")
    assert wishes_of(filters) == [] and "Send me a pin" in reply.text

    filters, reply = w.location(filters, *CARMEL_PIN)
    (wish,) = wishes_of(filters)
    assert wish.near == Place(name="your pin", lat=CARMEL_PIN[0], lon=CARMEL_PIN[1], km=2)
    assert "within 2 km of your pin" in reply.text


async def test_a_neighbourhood_asks_for_a_pin_instead_of_trusting_gemini():
    w = watcher()
    async with gemini_says(answer("wish", wish=CARMEL_BAKERIES)) as http:
        filters, reply = await w.text(http, {}, "מאפיות במרכז הכרמל", [])
    assert wishes_of(filters) == [] and reply.buttons is None
    assert "To find <b>מרכז הכרמל</b> exactly, send me a pin there" in reply.text

    filters, reply = w.location(filters, *CARMEL_PIN)
    (wish,) = wishes_of(filters)
    assert (wish.near.lat, wish.near.lon) == CARMEL_PIN  # the pin, not Gemini's guess
    assert wish.near.name == "מרכז הכרמל" and wish.near.km == 2
    assert w.matches(parse(SAMPLE)[1], filters)  # Meron, at Carmel Center


async def test_a_place_name_not_in_the_message_is_not_shown():
    """Gemini once wrote "Haifa" in Armenian letters: don't ask the user to confirm that."""
    garbled = {**HAIFA_BAKERIES, "near": {**HAIFA_BAKERIES["near"], "said": "հյոա"}}
    async with gemini_says(answer("wish", wish=garbled)) as http:
        filters, reply = await watcher().text(http, {}, "מאפיות בחיפה", [])
    assert "հյոա" not in reply.text and reply.buttons is None
    assert "To find the place you mean exactly, send me a pin" in reply.text
    filters, reply = watcher().location(filters, *CARMEL_PIN)
    assert "within 5 km of your pin" in reply.text  # a city, so a city's radius


async def test_a_hebrew_city_with_a_prefix_is_confirmed():
    hebrew = {**HAIFA_BAKERIES, "near": {**HAIFA_BAKERIES["near"], "said": "חיפה"}}
    async with gemini_says(answer("wish", wish=hebrew)) as http:
        _, reply = await watcher().text(http, {}, "מאפיות בחיפה", [])
    assert "<b>חיפה</b>?" in reply.text and reply.buttons


async def test_a_short_word_inside_store_names_is_not_a_store():
    """ "מה?" (what?) is inside 17 store names: it must reach Gemini, not become a store."""
    requests = []
    catalog = ["מהדרין", "קונדיטורית טיבי"]
    async with gemini_says(answer("unclear", question="?"), requests=requests) as http:
        filters, _ = await watcher().text(http, {}, "מה?", catalog)
    assert filters == {} and len(requests) == 1
    async with gemini_says(status=503) as http:  # Gemini down: still not a store
        filters, reply = await watcher().text(http, {}, "מה?", catalog)
    assert filters == {} and "couldn't understand" in reply.text


async def test_part_of_a_word_is_not_a_known_store():
    requests = []
    async with gemini_says(answer("store", store="טיב"), requests=requests) as http:
        await watcher().text(http, {}, "טיב", ["קונדיטורית טיבי"])
    assert len(requests) == 1  # "טיב" is only part of "טיבי": ask Gemini


async def test_no_place_asks_where_and_a_pin_answers():
    w = watcher()
    async with gemini_says(answer("wish", wish=NO_PLACE)) as http:
        filters, reply = await w.text(http, {}, "cheap bakeries near me", [])
    assert wishes_of(filters) == [] and "Where?" in reply.text
    filters, reply = w.location(filters, *CARMEL_PIN)
    assert len(wishes_of(filters)) == 1 and "Got it" in reply.text


async def test_a_chain_needs_no_place():
    async with gemini_says(answer("wish", wish=ROLADIN)) as http:
        filters, reply = await watcher().text(http, {}, "roladin", [])
    (wish,) = wishes_of(filters)
    assert wish.keywords == ["רולדין", "Roladin"] and wish.near is None
    assert "Got it" in reply.text


async def test_a_new_message_drops_the_waiting_wish():
    w = watcher()
    async with gemini_says(answer("wish", wish=HAIFA_BAKERIES)) as http:
        filters, old = await w.text(http, {}, "bakeries in Haifa", [])
    async with gemini_says(answer("store", store="Tibi")) as http:
        filters, _ = await w.text(http, filters, "Tibi please", [])
    assert "pending" not in filters

    filters, reply = press(w, filters, old, "✅ Yes")  # the old question's button
    assert wishes_of(filters) == [] and "expired" in reply.text
    filters, reply = w.location(filters, *CARMEL_PIN)
    assert wishes_of(filters) == [] and "don't know what you want" in reply.text


async def test_a_pin_outside_israel():
    w = watcher()
    async with gemini_says(answer("wish", wish=CARMEL_BAKERIES)) as http:
        filters, _ = await w.text(http, {}, "bakeries near Carmel Center", [])
    filters, reply = w.location(filters, 48.85, 2.35)  # Paris
    assert wishes_of(filters) == [] and "outside Israel" in reply.text
    filters, _ = w.location(filters, *CARMEL_PIN)  # still waiting: a second pin works
    assert len(wishes_of(filters)) == 1


async def test_same_wish_twice_replaces_it_and_button_removes_it():
    w = watcher()
    async with gemini_says(answer("wish", wish=ROLADIN)) as http:
        filters, _ = await w.text(http, {}, "roladin", [])
        filters, reply = await w.text(http, filters, "Roladin", [])
    assert len(wishes_of(filters)) == 1

    remove = reply.buttons[-1][0][1].removeprefix("spareeat:")
    assert len(remove.encode()) <= 64 - len("spareeat:")
    filters, reply = w.button(filters, remove, [])
    assert wishes_of(filters) == [] and "Removed that wish" in reply.text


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


async def test_messages_and_pins_reach_the_watcher(ctx):
    ctx.watchers = {"spareeat": watcher()}
    async with gemini_says(answer("wish", wish=CARMEL_BAKERIES)) as http:
        ctx.http = http
        await handle_update(ctx, message(1, ADMIN, "bakeries near Carmel Center"))
        await handle_update(ctx, pin_message(2, ADMIN, *CARMEL_PIN))
        await handle_update(ctx, message(3, ADMIN, "/spareeat cheap bakeries near the Carmel"))
    assert len(ctx.state.subscriptions[ADMIN]["spareeat"]["wishes"]) == 1
    asked, saved, asked_again = ctx.tg.to(ADMIN)
    assert "send me a pin" in asked and "Got it" in saved and "send me a pin" in asked_again


async def test_a_pin_from_a_stranger_is_refused(ctx):
    ctx.watchers = {"spareeat": watcher()}
    await handle_update(ctx, pin_message(1, 42, *CARMEL_PIN))
    assert ctx.state.subscriptions == {} and "private bot" in ctx.tg.to(42)[0]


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
