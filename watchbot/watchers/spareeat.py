"""SpareEat: tell users when a store they like has a surprise basket available.

The API was taken from the Android app (v10.4, spareeat.com.spareeat):
  POST api/Users/Login              {"Email", "Password"}  -> {"Token", "Message"}
  POST api/Search/GetSearchResults  {"Token", ...}         -> {"Results": [shop...], "TotalResults"}
A shop has a basket on offer when ProductId > 0 and ItemsLeft > 0 (same rule as the app).
"""

import html
from typing import Any

import httpx

from ..config import Settings
from .base import Item, Watcher

BASE_URL = "https://api.spareeat.com/"


class SpareEatError(RuntimeError):
    pass


class SpareEatWatcher(Watcher):
    name = "spareeat"
    description = "Alert when your favourite stores have a basket"

    def __init__(self, settings: Settings) -> None:
        self.email = settings.spareeat_email
        self.password = settings.spareeat_password

    # ---- fetching ---------------------------------------------------------------------------

    async def fetch(self, http: httpx.AsyncClient, query: dict) -> list[Item]:
        token = await login(http, self.email, self.password)
        return parse(await search(http, token))

    def query(self, filters: dict) -> dict:
        return {}  # one search returns every store; favourites are matched locally

    def matches(self, item: Item, filters: dict) -> bool:
        # No favourites = no alerts: hundreds of stores have baskets at any moment.
        return any(store_matches(item.data, s) for s in filters.get("stores", []))

    # ---- /spareeat command --------------------------------------------------------------------

    def command(self, filters: dict, args: list[str]) -> tuple[dict, str]:
        stores: list[str] = list(filters.get("stores", []))
        if args and args[0].lower() not in ("add", "remove", "list"):
            args = ["add", *args]  # "/spareeat טיבי" means add
        action = args[0].lower() if args else "list"
        name = clean_name(" ".join(args[1:]))

        if action == "add" and name:
            if name.casefold() not in (s.casefold() for s in stores):
                stores.append(name)
            reply = f"⭐ Added <b>{html.escape(name)}</b>."
        elif action == "remove" and name:
            kept = [s for s in stores if s.casefold() != name.casefold()]
            reply = (
                f"🗑 Removed <b>{html.escape(name)}</b>."
                if len(kept) < len(stores)
                else f"<b>{html.escape(name)}</b> isn't in your list."
            )
            stores = kept
        elif action == "list":
            reply = ""
        else:
            return filters, SPAREEAT_HELP

        filters = {**filters, "stores": stores}
        listing = (
            "<b>Your stores:</b>\n" + "\n".join(f"• {html.escape(s)}" for s in stores)
            if stores
            else "No favourite stores yet, so no alerts. Add one below 👇"
        )
        return filters, "\n\n".join(p for p in (reply, listing, SPAREEAT_HELP) if p)


SPAREEAT_HELP = (
    "<b>/spareeat</b> settings:\n"
    "/spareeat &lt;store&gt; - add a favourite (part of the name is enough)\n"
    "/spareeat remove &lt;store&gt;\n"
    "/spareeat list"
)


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
    wanted = clean_name(wanted).casefold()
    if not wanted:
        return False
    names = (shop.get("HebrewRestaurantName"), shop.get("RestaurantName"), shop.get("BoxName"))
    return any(wanted in n.casefold() for n in names if n)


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
