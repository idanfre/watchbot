"""Find where a place in Israel is, with OpenStreetMap's free place search (Nominatim).

Usage policy (https://operations.osmfoundation.org/policies/nominatim/): at most one request a
second, and a User-Agent naming the app. The bot asks once per wish a user sends, far below that.
"""

import httpx

URL = "https://nominatim.openstreetmap.org/search"
USER_AGENT = "watchbot-telegram-bot/0.1"
TIMEOUT = 10


class GeocodeError(RuntimeError):
    pass


async def find_place(http: httpx.AsyncClient, query: str) -> tuple[float, float] | None:
    """(latitude, longitude) of the best match in Israel, or None if nothing matches.

    Raises GeocodeError if the search can't be done right now.
    """
    try:
        resp = await http.get(
            URL,
            params={"q": query, "countrycodes": "il", "format": "jsonv2", "limit": 1},
            headers={"User-Agent": USER_AGENT},
            timeout=TIMEOUT,
        )
    except httpx.HTTPError as exc:
        raise GeocodeError(f"request failed: {type(exc).__name__}") from None
    if resp.status_code != 200:
        raise GeocodeError(f"HTTP {resp.status_code}")
    try:
        results = resp.json()
        if not results:
            return None
        return float(results[0]["lat"]), float(results[0]["lon"])
    except (ValueError, KeyError, TypeError, IndexError):
        raise GeocodeError("unexpected response") from None


def map_link(lat: float, lon: float) -> str:
    return (
        f"https://www.openstreetmap.org/?mlat={lat:.5f}&mlon={lon:.5f}#map=15/{lat:.5f}/{lon:.5f}"
    )
