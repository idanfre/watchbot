"""SpareEat: tell users when a store they like has a surprise basket available.

The API was taken from the Android app (v10.4, spareeat.com.spareeat):
  POST api/Users/Login              {"Email", "Password"}  -> {"Token", "Message"}
  POST api/Search/GetSearchResults  {"Token", ...}         -> {"Results": [shop...], "TotalResults"}
A shop has a basket on offer when ProductId > 0 and ItemsLeft > 0 (same rule as the app).
"""

import hashlib
import html
from difflib import SequenceMatcher
from typing import Any

import httpx

from ..config import Settings
from .base import Buttons, Item, Reply, Watcher

BASE_URL = "https://api.spareeat.com/"


class SpareEatError(RuntimeError):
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

    # ---- fetching ---------------------------------------------------------------------------

    async def fetch(self, http: httpx.AsyncClient, query: dict) -> list[Item]:
        token = await login(http, self.email, self.password)
        body = await search(http, token)
        self.catalog = store_names(body)
        return parse(body)

    def query(self, filters: dict) -> dict:
        return {}  # one search returns every store; favourites are matched locally

    def matches(self, item: Item, filters: dict) -> bool:
        # No favourites = no alerts: hundreds of stores have baskets at any moment.
        return any(store_matches(item.data, s) for s in filters.get("stores", []))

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
            return filters, self.view(stores, [], [])

        return {**filters, "stores": stores}, self.view(stores, notes, fixes)

    def button(self, filters: dict, data: str, catalog: list[str]) -> tuple[dict, Reply]:
        stores: list[str] = list(filters.get("stores", []))
        action, _, ids = data.partition(":")
        old_id, _, new_id = ids.partition(":")
        old = next((s for s in stores if short_id(s) == old_id), None)
        notes: list[str] = []

        if action == "rm":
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

        return {**filters, "stores": stores}, self.view(stores, notes, [])

    def view(self, stores: list[str], notes: list[str], extra: Buttons) -> Reply:
        """The user's store list, with a ❌ button per store."""
        listing = (
            "<b>Your stores:</b>\n" + "\n".join(f"• {html.escape(s)}" for s in stores)
            if stores
            else "You have no favourite stores yet, so no alerts."
        )
        text = "\n\n".join([*notes, listing, SPAREEAT_HELP])
        buttons = extra + [[(f"❌ {s}", f"{self.name}:rm:{short_id(s)}")] for s in stores]
        return Reply(text, buttons or None)


SPAREEAT_HELP = "Send me a store name to add it (part of the name is enough). Tap ❌ to remove one."


# ---- API calls ------------------------------------------------------------------------------


async def login(http: httpx.AsyncClient, email: str, password: str) -> str:
    resp = await http.post(
        BASE_URL + "api/Users/Login", json={"Email": email, "Password": password}
    )
    body = _json(resp, "login")
    token = body.get("Token") if isinstance(body, dict) else None
    if not token:
        message = body.get("Message") if isinstance(body, dict) else None
        raise SpareEatError(f"login failed: {message or 'no token in response'}")
    return token


async def search(http: httpx.AsyncClient, token: str) -> dict:
    resp = await http.post(BASE_URL + "api/Search/GetSearchResults", json={"Token": token})
    body = _json(resp, "search")
    if not isinstance(body, dict) or "Results" not in body:
        raise SpareEatError(f"search: unexpected response {str(body)[:200]}")
    return body


def _json(resp: httpx.Response, what: str) -> Any:
    if resp.status_code != 200:
        raise SpareEatError(f"{what}: HTTP {resp.status_code}")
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
