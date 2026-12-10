"""SpareEat wishes: a user describes what they want, Gemini turns it into a filter.

"bakeries in Haifa under ₪30, pickup after 6pm" -> Wish(categories=["מאפיות ובתי קפה"],
    max_price=30, near=Place("Haifa", ...), pickup_after="18:00")

Gemini is asked once, when the user sends the message. It names the place but doesn't give
coordinates (it guesses them from memory, sometimes kilometres off): OpenStreetMap finds the
place instead. Checking baskets against a wish is plain code (wish_matches), so the scheduled job
never calls Gemini.
"""

import html
import math
import re
from typing import Literal

import httpx
from pydantic import BaseModel, Field, ValidationError, field_validator

from ..gemini import GeminiError, ask_json
from ..geocode import find_place, map_link

# SpareEat's store types ("Type" in the API), with a label for the bot's messages.
# A type missing here can't be picked by category, but keywords and the other filters still work.
CATEGORIES = {
    "מאפיות ובתי קפה": "🥐 Bakeries & cafés",
    "אוכל מוכן": "🍲 Prepared food",
    "מעדנייה": "🧀 Deli",
    "Greengrocer": "🥬 Greengrocer",
}
MAX_WISHES = 10
TIME = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


class Place(BaseModel):
    name: str
    lat: float = Field(ge=29, le=34)  # Israel
    lon: float = Field(ge=34, le=36)
    km: float = 5

    @field_validator("km")
    @classmethod
    def _sane_radius(cls, km: float) -> float:
        return min(max(km, 0.3), 50)


class Wish(BaseModel):
    """One description of baskets a user wants. A basket matches when every set field matches."""

    text: str  # what the user wrote
    categories: list[str] = []  # any of these store types
    keywords: list[str] = []  # any of these in the store or basket name
    max_price: float | None = None
    min_rating: float | None = None
    near: Place | None = None
    pickup_after: str | None = None  # "HH:MM": the pickup window ends at this time or later
    pickup_before: str | None = None  # "HH:MM": the pickup window starts at this time or earlier

    @field_validator("categories")
    @classmethod
    def _known_categories(cls, values: list[str]) -> list[str]:
        return [v for v in values if v in CATEGORIES]

    @field_validator("keywords")
    @classmethod
    def _clean_keywords(cls, values: list[str]) -> list[str]:
        return [v.strip() for v in values if len(v.strip()) >= 2]

    @field_validator("pickup_after", "pickup_before")
    @classmethod
    def _valid_time(cls, value: str | None) -> str | None:
        return value if value and TIME.match(value) else None

    @field_validator("min_rating")
    @classmethod
    def _rating_range(cls, value: float | None) -> float | None:
        return None if value is None else min(max(value, 0), 5)

    @property
    def narrow_enough(self) -> bool:
        """SpareEat covers all of Israel: without a place or a name, a wish matches hundreds of
        baskets a day."""
        return self.near is not None or bool(self.keywords)


class Answer(BaseModel):
    kind: Literal["store", "wish", "list", "unclear"]
    store: str | None = None
    wish: dict | None = None
    question: str | None = None


# ---- asking Gemini --------------------------------------------------------------------------

SYSTEM = f"""\
You read messages sent to a Telegram bot that alerts users when SpareEat (an Israeli app that \
sells unsold food as discounted "surprise baskets") has baskets they want. Users write in Hebrew \
or English. Turn the message into one JSON answer:

- kind "store": the message is just a store name, maybe with "add". Put the name in "store" \
exactly as written, without words like "add".
- kind "wish": the message describes baskets the user wants. Fill "wish":
  - categories: store types that fit, only from: {", ".join(CATEGORIES)}. \
"מאפיות ובתי קפה" is bakeries and cafés. Empty if no type was asked for.
  - keywords: words to find in store or basket names, for things the categories can't express \
(a chain name, "sushi", "פיצה"). Give each in Hebrew and in English. Empty if not needed.
  - max_price: in shekels, or null.
  - min_rating: 0-5, or null. "Good"/"well rated" means 4.3.
  - near: the place the user named (a city, neighbourhood or street in Israel), or null if no \
place was named; never guess a place, and "near me" is not a place. "query": a search for \
OpenStreetMap, in Hebrew: the place, then its city, without words like "רחוב" or "שכונת" \
("מרכז הכרמל, חיפה", "הרצל, חיפה", "פלורנטין, תל אביב", "חיפה"). "km": a radius, 1-2 for a \
street, 2-3 for a neighbourhood, 5 for a city, more if the user asked.
  - pickup_after / pickup_before: "HH:MM", 24-hour, or null. "Evening" means after 17:00, \
"morning" before 12:00.
- kind "list": the user asks what they're subscribed to.
- kind "unclear": anything else, or a wish the bot can't filter on. The bot only knows each \
basket's store name, store type, price, rating, pickup time and location; it can't tell what's \
inside a basket, kosher or vegan. Put a short, friendly reply in "question", in the user's \
language, saying what it can filter on.

Leave every field that doesn't apply null (or empty for lists)."""

_NULLABLE_STR = {"type": ["string", "null"]}
_NULLABLE_NUM = {"type": ["number", "null"]}
SCHEMA = {
    "type": "object",
    "properties": {
        "kind": {"type": "string", "enum": ["store", "wish", "list", "unclear"]},
        "store": _NULLABLE_STR,
        "wish": {
            "anyOf": [
                {"type": "null"},
                {
                    "type": "object",
                    "properties": {
                        "categories": {
                            "type": "array",
                            "items": {"type": "string", "enum": list(CATEGORIES)},
                        },
                        "keywords": {"type": "array", "items": {"type": "string"}},
                        "max_price": _NULLABLE_NUM,
                        "min_rating": _NULLABLE_NUM,
                        "near": {
                            "anyOf": [
                                {"type": "null"},
                                {
                                    "type": "object",
                                    "properties": {
                                        "query": {"type": "string"},
                                        "km": {"type": "number"},
                                    },
                                    "required": ["query", "km"],
                                },
                            ]
                        },
                        "pickup_after": _NULLABLE_STR,
                        "pickup_before": _NULLABLE_STR,
                    },
                    "required": [
                        "categories",
                        "keywords",
                        "max_price",
                        "min_rating",
                        "near",
                        "pickup_after",
                        "pickup_before",
                    ],
                },
            ]
        },
        "question": _NULLABLE_STR,
    },
    "required": ["kind", "store", "wish", "question"],
}


async def interpret(http: httpx.AsyncClient, api_key: str, model: str, text: str) -> Answer:
    """What a plain message means.

    Raises GeminiError if Gemini can't be asked or answers nonsense.
    """
    raw = await ask_json(http, api_key, model, SYSTEM, text, SCHEMA)
    try:
        return Answer.model_validate(raw)
    except ValidationError as exc:
        raise GeminiError(f"unexpected answer: {exc.errors()[0]['msg']}") from None


class PlaceNotFound(Exception):
    """OpenStreetMap has no place in Israel by this name."""

    def __init__(self, query: str) -> None:
        super().__init__(query)
        self.query = query


async def locate(http: httpx.AsyncClient, near: dict | None) -> Place | None:
    """The Place for Gemini's `near` ({"query", "km"}), found on OpenStreetMap.

    Raises PlaceNotFound, or GeocodeError if OpenStreetMap can't be asked right now.
    """
    if not near or not str(near.get("query") or "").strip():
        return None
    query = str(near["query"]).strip()
    found = await find_place(http, query)
    if found is None:
        raise PlaceNotFound(query)
    try:
        return Place(name=query, lat=found[0], lon=found[1], km=float(near.get("km") or 5))
    except (ValidationError, ValueError):
        raise PlaceNotFound(query) from None  # e.g. matched something outside our bounds


def to_wish(text: str, fields: dict, place: Place | None) -> Wish | None:
    """A Wish from Gemini's fields and the place found for them; None if they don't make sense."""
    try:
        return Wish.model_validate({**fields, "near": place, "text": text[:200]})
    except ValidationError:
        return None


# ---- matching -------------------------------------------------------------------------------


def wish_matches(shop: dict, wish: Wish) -> bool:
    if wish.categories and shop.get("Type") not in wish.categories:
        return False
    if wish.keywords:
        names = " ".join(
            shop.get(k) or "" for k in ("HebrewRestaurantName", "RestaurantName", "BoxName")
        ).casefold()
        if not any(k.casefold() in names for k in wish.keywords):
            return False
    if wish.max_price is not None:
        price = shop.get("Price")
        if price is None or price > wish.max_price:
            return False
    if wish.min_rating is not None and (
        not shop.get("NumOfRates") or (shop.get("TotalRate") or 0) < wish.min_rating
    ):
        return False  # unrated stores don't count as well rated
    if wish.near is not None:
        lat, lon = shop.get("Latitude"), shop.get("Longitude")
        if lat is None or lon is None:
            return False
        if km_between(lat, lon, wish.near.lat, wish.near.lon) > wish.near.km:
            return False
    if wish.pickup_after and (shop.get("PickupTimeTo") or "")[:5] < wish.pickup_after:
        return False
    return not (
        wish.pickup_before and (shop.get("PickupTimeFrom") or "99")[:5] > wish.pickup_before
    )


def km_between(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Distance over the earth's surface (haversine)."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * 6371 * math.asin(math.sqrt(a))


# ---- showing --------------------------------------------------------------------------------


def describe(wish: Wish) -> str:
    """One line of Telegram HTML: what the bot understood."""
    parts = [CATEGORIES[c] for c in wish.categories]
    if wish.keywords:
        parts.append("🔤 " + " / ".join(f"“{html.escape(k)}”" for k in wish.keywords))
    if wish.max_price is not None:
        parts.append(f"up to ₪{wish.max_price:g}")
    if wish.min_rating is not None:
        parts.append(f"⭐ {wish.min_rating:g}+")
    if (near := wish.near) is not None:
        place = f'<a href="{map_link(near.lat, near.lon)}">{html.escape(near.name)}</a>'
        parts.append(f"📍 within {near.km:g} km of {place}")
    if wish.pickup_after and wish.pickup_before:
        parts.append(f"🕒 pickup between {wish.pickup_after} and {wish.pickup_before}")
    elif wish.pickup_after:
        parts.append(f"🕒 pickup after {wish.pickup_after}")
    elif wish.pickup_before:
        parts.append(f"🕒 pickup before {wish.pickup_before}")
    return " · ".join(parts) or "any basket"
