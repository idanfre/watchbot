"""SpareEat: tell users when a store they like has a surprise basket available.

The API was taken from the Android app (v10.4, spareeat.com.spareeat):
  POST api/Users/Login              {"Email", "Password"}  -> {"Token", "Message"}
  POST api/Search/GetSearchResults  {"Token", ...}         -> {"Results": [shop...], "TotalResults"}
A shop has a basket on offer when ProductId > 0 and ItemsLeft > 0 (same rule as the app).

Users pick favourite stores by name, and, with a Gemini key, can also describe what they want
("bakeries in Haifa under ₪30"): see spareeat_ai.py.
"""

import hashlib
import html
import json
import logging
import re
from difflib import SequenceMatcher
from typing import Any

import httpx

from ..config import Settings
from ..gemini import GeminiError
from .base import Buttons, Item, LoginFailed, Reply, Watcher
from .spareeat_ai import (
    MAX_WISHES,
    Wish,
    describe,
    interpret,
    to_place,
    to_wish,
    wish_matches,
)

log = logging.getLogger(__name__)

BASE_URL = "https://api.spareeat.com/"
# Cloudflare in front of the API blocks (403) python-httpx's User-Agent and a browser's one
# (a browser name without a browser's TLS looks like a bot), but lets the app's HTTP client in.
HEADERS = {"User-Agent": "okhttp/4.12.0"}


class SpareEatError(RuntimeError):
    pass


class SpareEatLoginError(SpareEatError, LoginFailed):
    pass


class SpareEatWatcher(Watcher):
    name = "spareeat"
    description = "Alert when your favourite stores have a basket"
    intro = (
        "🧺 Send me the name of a store you like (for example <i>טיבי</i>) and I'll message "
        "you when it has a surprise basket."
    )
    takes_text = True

    def __init__(self, settings: Settings) -> None:
        self.email = settings.spareeat_email
        self.password = settings.spareeat_password
        self.gemini_key = settings.gemini_api_key
        self.gemini_model = settings.gemini_model
        if self.gemini_key:
            self.intro = (
                "🧺 Tell me which baskets you want: a store name (for example <i>טיבי</i>) or "
                "a description (for example <i>bakeries in Haifa under ₪30, pickup after 6pm</i>)."
                " I'll message you when one is available."
            )

    # ---- fetching ---------------------------------------------------------------------------

    async def fetch(self, http: httpx.AsyncClient, query: dict) -> list[Item]:
        token = await login(http, self.email, self.password)
        body = await search(http, token)
        self.catalog = store_names(body)
        return parse(body)

    def query(self, filters: dict) -> dict:
        return {}  # one search returns every store; favourites are matched locally

    def matches(self, item: Item, filters: dict) -> bool:
        # No favourites or wishes = no alerts: hundreds of stores have baskets at any moment.
        return any(store_matches(item.data, s) for s in filters.get("stores", [])) or any(
            wish_matches(item.data, w) for w in wishes_of(filters)
        )

    # ---- plain messages: a store name, or a wish Gemini turns into a filter ------------------

    async def text(
        self, http: httpx.AsyncClient, filters: dict, text: str, catalog: list[str]
    ) -> tuple[dict, Reply]:
        words = text.split()
        filters = without_pending(filters)  # a new message: forget a wish waiting for its place
        if not self.gemini_key or words[0].lower() in ("add", "remove", "list"):
            return self.command(filters, words, catalog)
        if is_known_store(text, catalog):
            return self.command(filters, ["add", *words], catalog)  # a known store: no AI needed

        try:
            answer = await interpret(http, self.gemini_key, self.gemini_model, text)
        except GeminiError as exc:
            log.warning("gemini: %s", exc)
            if len(words) <= 3 and len(clean_name(text)) >= MIN_STORE_NAME:
                # probably a store name SpareEat doesn't list right now
                return self.command(filters, ["add", *words], catalog)
            return filters, Reply(
                "⚠️ I couldn't understand that right now. Try again in a minute, or send just "
                "a store name."
            )

        if answer.kind == "store" and answer.store:
            return self.command(filters, ["add", *answer.store.split()], catalog)
        if answer.kind == "list":
            return self.command(filters, ["list"], catalog)
        if answer.kind == "wish" and answer.wish is not None:
            return self.wish_reply(filters, text, answer.wish)
        question = html.escape(answer.question or "I didn't get that.")
        return filters, Reply(question + "\n\n" + spareeat_help(self.gemini_key))

    def wish_reply(self, filters: dict, text: str, fields: dict) -> tuple[dict, Reply]:
        """Save the wish, or keep it waiting for its place: a city to confirm, or a pin."""
        wish = to_wish(text, fields)
        if wish is None:
            return filters, Reply("I didn't get that. Could you say it another way?")
        near = fields.get("near") or {}
        km = near.get("km") or 2

        if not near:
            if wish.keywords:  # a chain or a kind of food: fine anywhere in Israel
                return self.add_wish(filters, wish)
            pending = {"wish": dump([wish])[0], "name": None, "km": 2}
            return {**filters, "pending": pending}, Reply(
                "📍 Where? SpareEat has baskets all over Israel. Send me a pin "
                f"({PIN_HOWTO}), or write it again with a city, for example "
                f"<i>{html.escape(text)} in Haifa</i>."
            )

        # The place in the user's own words. Gemini once answered with "Haifa" in Armenian letters,
        # so only show words that are really in the message.
        name = clean_name(str(near.get("said") or ""))
        if name.casefold() not in text.casefold():
            name = ""
        if name and near.get("is_city") and (place := to_place(name, near["lat"], near["lon"], km)):
            pending = {"wish": dump([wish])[0], "place": place.model_dump(mode="json")}
            pid = wish_id(wish)
            return {**filters, "pending": pending}, Reply(
                f"📍 <b>{html.escape(name)}</b>? I'll look within {place.km:g} km of its centre.",
                [[("✅ Yes", f"{self.name}:ok:{pid}"), ("✏️ No", f"{self.name}:no:{pid}")]],
            )

        # A neighbourhood or street: Gemini's coordinates can be kilometres off, so ask for a pin.
        pending = {"wish": dump([wish])[0], "name": name or None, "km": km}
        where = f"<b>{html.escape(name)}</b>" if name else "the place you mean"
        return {**filters, "pending": pending}, Reply(
            f"📍 To find {where} exactly, send me a pin there ({PIN_HOWTO})."
        )

    def location(self, filters: dict, lat: float, lon: float) -> tuple[dict, Reply]:
        """A location pin: the place for the wish that's waiting for one."""
        pending = filters.get("pending")
        if not pending:
            return filters, Reply(
                "📍 Got your pin, but I don't know what you want near it yet. Tell me first, "
                "for example <i>bakeries near me under ₪30</i>, then send the pin."
            )
        place = to_place(pending.get("name") or "your pin", lat, lon, pending.get("km") or 2)
        if place is None:
            return filters, Reply("📍 That pin is outside Israel. Send one in Israel.")
        wish = Wish.model_validate({**pending["wish"], "near": place})
        return self.add_wish(without_pending(filters), wish)

    def add_wish(self, filters: dict, wish: Wish) -> tuple[dict, Reply]:
        wishes = [w for w in wishes_of(filters) if w.text.casefold() != wish.text.casefold()]
        stores = list(filters.get("stores", []))
        if len(wishes) >= MAX_WISHES:
            note = f"You have {MAX_WISHES} wishes already. Tap ❌ to remove one first."
            return filters, self.view(stores, wishes, [note], [])
        wishes.append(wish)
        note = f"✨ Got it. I'll message you about baskets like this:\n{describe(wish)}"
        return {**filters, "wishes": dump(wishes)}, self.view(stores, wishes, [note], [])

    # ---- /spareeat command and its buttons ----------------------------------------------------

    def command(self, filters: dict, args: list[str], catalog: list[str]) -> tuple[dict, Reply]:
        stores: list[str] = list(filters.get("stores", []))
        if args and args[0].lower() not in ("add", "remove", "list"):
            args = ["add", *args]  # "/spareeat טיבי" (or just "טיבי") means add
        action = args[0].lower() if args else "list"
        name = clean_name(" ".join(args[1:]))
        notes: list[str] = []
        fixes: Buttons = []

        if action == "add" and name:
            if name.casefold() not in (s.casefold() for s in stores):
                stores.append(name)
            notes.append(f"⭐ Added <b>{html.escape(name)}</b>.")
            if catalog and not any(name_matches(c, name) for c in catalog):
                close = suggestions(name, catalog)
                notes.append(
                    f"⚠️ I don't see a store called <b>{html.escape(name)}</b> on SpareEat "
                    "right now, so check the spelling." + (" Did you mean:" if close else "")
                )
                fixes = [
                    [(f"✏️ {c}", f"{self.name}:fix:{short_id(name)}:{short_id(c)}")] for c in close
                ]
        elif action == "remove" and name:
            kept = [s for s in stores if s.casefold() != name.casefold()]
            notes.append(
                f"🗑 Removed <b>{html.escape(name)}</b>."
                if len(kept) < len(stores)
                else f"<b>{html.escape(name)}</b> isn't in your list."
            )
            stores = kept
        elif action != "list":
            return filters, self.view(stores, wishes_of(filters), [], [])

        return {**filters, "stores": stores}, self.view(stores, wishes_of(filters), notes, fixes)

    def button(self, filters: dict, data: str, catalog: list[str]) -> tuple[dict, Reply]:
        stores: list[str] = list(filters.get("stores", []))
        action, _, ids = data.partition(":")
        old_id, _, new_id = ids.partition(":")
        old = next((s for s in stores if short_id(s) == old_id), None)
        wishes = wishes_of(filters)
        notes: list[str] = []

        pending = filters.get("pending")
        waiting = Wish.model_validate(pending["wish"]) if pending else None
        if action in ("ok", "no") and (waiting is None or wish_id(waiting) != old_id):
            notes.append("That question has expired. Send me the wish again.")
        elif action == "ok" and pending.get("place"):
            wish = Wish.model_validate({**pending["wish"], "near": pending["place"]})
            return self.add_wish(without_pending(filters), wish)
        elif action in ("ok", "no"):
            pending = {"wish": pending["wish"], "name": None, "km": 2}
            return {**filters, "pending": pending}, Reply(
                f"OK. Send me a pin where you mean ({PIN_HOWTO}), or write the wish again "
                "with the place and its city."
            )
        elif action == "rmw":
            kept = [w for w in wishes if wish_id(w) != old_id]
            if len(kept) < len(wishes):
                notes.append("🗑 Removed that wish.")
            wishes = kept
            filters = {**filters, "wishes": dump(wishes)}
        elif action == "rm":
            if old is not None:
                stores.remove(old)
                notes.append(f"🗑 Removed <b>{html.escape(old)}</b>.")
        elif action == "fix":
            new = next((c for c in catalog if short_id(c) == new_id), None)
            if new is not None:
                stores = [s for s in stores if s is not old]
                if new.casefold() not in (s.casefold() for s in stores):
                    stores.append(new)
                notes.append(f"⭐ Changed to <b>{html.escape(new)}</b>.")

        return {**filters, "stores": stores}, self.view(stores, wishes, notes, [])

    def view(
        self, stores: list[str], wishes: list[Wish], notes: list[str], extra: Buttons
    ) -> Reply:
        """The user's stores and wishes, with a ❌ button for each."""
        sections = []
        if stores:
            sections.append(
                "<b>Your stores:</b>\n" + "\n".join(f"• {html.escape(s)}" for s in stores)
            )
        if wishes:
            sections.append(
                "<b>Your wishes:</b>\n"
                + "\n".join(f"{i}. {describe(w)}" for i, w in enumerate(wishes, 1))
            )
        if not sections:
            sections.append(
                "You have no favourite stores yet, so no alerts."
                if not self.gemini_key
                else "You have no stores or wishes yet, so no alerts."
            )
        text = "\n\n".join([*notes, *sections, spareeat_help(self.gemini_key)])
        buttons = extra + [[(f"❌ {s}", f"{self.name}:rm:{short_id(s)}")] for s in stores]
        buttons += [
            [(f"❌ Wish {i}", f"{self.name}:rmw:{wish_id(w)}")] for i, w in enumerate(wishes, 1)
        ]
        return Reply(text, buttons or None)


def spareeat_help(ai: bool | str) -> str:
    if not ai:
        return "Send me a store name to add it (part of the name is enough). Tap ❌ to remove one."
    return (
        "Send me a store name (part of the name is enough) or describe what you want, for "
        "example <i>bakeries in Haifa under ₪30, pickup after 6pm</i>. Tap ❌ to remove one."
    )


PIN_HOWTO = "tap 📎 → Location and pick the spot"


def without_pending(filters: dict) -> dict:
    return {k: v for k, v in filters.items() if k != "pending"}


def wishes_of(filters: dict) -> list[Wish]:
    """The user's saved wishes. One that no longer loads (an old format) is skipped."""
    wishes = []
    for raw in filters.get("wishes", []):
        try:
            wishes.append(Wish.model_validate(raw))
        except ValueError:
            log.warning("skipping a saved wish that doesn't load")
    return wishes


def dump(wishes: list[Wish]) -> list[dict]:
    return [w.model_dump(mode="json", exclude_defaults=True) for w in wishes]


def wish_id(wish: Wish) -> str:
    return short_id(json.dumps(wish.model_dump(mode="json"), sort_keys=True, ensure_ascii=False))


# ---- API calls ------------------------------------------------------------------------------


async def login(http: httpx.AsyncClient, email: str, password: str) -> str:
    resp = await http.post(
        BASE_URL + "api/Users/Login",
        json={"Email": email, "Password": password},
        headers=HEADERS,
    )
    try:
        body = _json(resp, "login")
    except SpareEatError as exc:
        raise SpareEatLoginError(str(exc)) from None
    token = body.get("Token") if isinstance(body, dict) else None
    if not token:
        message = body.get("Message") if isinstance(body, dict) else None
        raise SpareEatLoginError(f"login failed: {message or 'no token in response'}")
    return token


async def search(http: httpx.AsyncClient, token: str) -> dict:
    resp = await http.post(
        BASE_URL + "api/Search/GetSearchResults", json={"Token": token}, headers=HEADERS
    )
    body = _json(resp, "search")
    if not isinstance(body, dict) or "Results" not in body:
        raise SpareEatError(f"search: unexpected response {str(body)[:200]}")
    return body


def _json(resp: httpx.Response, what: str) -> Any:
    if resp.status_code == 403 and resp.headers.get("cf-ray"):
        # Cloudflare's block page: the request never reached SpareEat. The Ray ID lets
        # SpareEat look up which rule blocked it.
        ray = resp.headers["cf-ray"].split("-")[0]
        raise SpareEatError(f"{what}: blocked by Cloudflare (Ray ID {ray})")
    if resp.status_code != 200:
        try:  # a wrong password is HTTP 400 with {"Message": "Password or email not match"}
            message = resp.json().get("Message")
        except (ValueError, AttributeError):
            message = None
        raise SpareEatError(
            f"{what}: HTTP {resp.status_code}" + (f" ({message})" if message else "")
        )
    try:
        return resp.json()
    except ValueError:
        raise SpareEatError(f"{what}: response is not JSON") from None


# ---- parsing --------------------------------------------------------------------------------


def parse(body: dict) -> list[Item]:
    """Turn a search response into one Item per basket that can be ordered now."""
    items = []
    for shop in body.get("Results") or []:
        if (shop.get("ProductId") or 0) > 0 and (shop.get("ItemsLeft") or 0) > 0:
            items.append(
                Item(
                    # one alert per basket per pickup day
                    key=f"{shop['ProductId']}:{(shop.get('PickupDate') or '')[:10]}",
                    text=format_shop(shop),
                    photo_url=shop.get("BackgroundImage") or shop.get("Logo"),
                    data=shop,
                )
            )
    return items


MIN_STORE_NAME = 3  # shorter, and a store name matches too many stores ("מה" is in 17 of them)


def is_known_store(text: str, catalog: list[str]) -> bool:
    """Whether `text` is a whole word (or words) of a store's name, so Gemini isn't needed.

    "טיבי" is ("קונדיטורית טיבי"); "מה?" isn't, though some store names contain "מה".
    """
    wanted = clean_name(text).casefold()
    if len(wanted) < MIN_STORE_NAME:
        return False
    word = re.compile(rf"(?<!\w){re.escape(wanted)}(?!\w)")
    return any(word.search(name.casefold()) for name in catalog)


def clean_name(name: str) -> str:
    """Drop spaces and punctuation a phone keyboard adds around a name ("טיבי." -> "טיבי")."""
    return name.strip(" \t.,!?;:'\"`״׳-")


def store_matches(shop: dict, wanted: str) -> bool:
    names = (shop.get("HebrewRestaurantName"), shop.get("RestaurantName"), shop.get("BoxName"))
    return any(name_matches(n, wanted) for n in names if n)


def name_matches(name: str, wanted: str) -> bool:
    wanted = clean_name(wanted).casefold()
    return bool(wanted) and wanted in name.casefold()


def store_names(body: dict) -> list[str]:
    """Every store in a search response, in Hebrew and English, sold out or not."""
    names = set()
    for shop in body.get("Results") or []:
        for key in ("HebrewRestaurantName", "RestaurantName"):
            if name := " ".join((shop.get(key) or "").split()):
                names.add(name)
    return sorted(names)


def suggestions(wanted: str, catalog: list[str], limit: int = 3) -> list[str]:
    """Store names that look like a typo of `wanted`, best first.

    Compares with each word too, so "טיבו" finds "קונדיטורית טיבי".
    """
    wanted = wanted.casefold()
    scored = []
    for name in catalog:
        parts = [name, *name.split()]
        score = max(SequenceMatcher(None, wanted, p.casefold()).ratio() for p in parts)
        if score >= 0.6:
            scored.append((-score, name))
    return [name for _, name in sorted(scored)[:limit]]


def short_id(name: str) -> str:
    """A short, stable id for a name, for button data (Telegram allows only 64 bytes)."""
    return hashlib.sha1(name.casefold().encode()).hexdigest()[:8]


def format_shop(shop: dict) -> str:
    store = shop.get("HebrewRestaurantName") or shop.get("RestaurantName") or "?"
    lines = [f"🧺 <b>{html.escape(store)}</b>"]
    if box := shop.get("BoxName"):
        lines.append(html.escape(box))

    details = [f"{shop.get('ItemsLeft')} left"]
    if price := shop.get("Price"):
        discount = shop.get("DiscountPercent")
        details.append(f"₪{price:g}" + (f" (-{discount:g}%)" if discount else ""))
    lines.append(" · ".join(details))

    start, end = _hhmm(shop.get("PickupTimeFrom")), _hhmm(shop.get("PickupTimeTo"))
    if start or end:
        day = "tomorrow" if shop.get("TommorowBox") else "today"
        lines.append(f"🕒 Pickup {day} {start}-{end}")
    lines.append("\nOpen the SpareEat app to order.")
    return "\n".join(lines)


def _hhmm(value: str | None) -> str:
    return value[:5] if value and len(value) >= 5 else ""
