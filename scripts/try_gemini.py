"""Ask the real Gemini what a message means, with GEMINI_API_KEY from .env.

    uv run scripts/try_gemini.py "bakeries in Haifa under 30 shekels, pickup after 6pm"
    uv run scripts/try_gemini.py "טיבי"

Shows Gemini's answer and how the bot would show the wish. The key is never printed.
"""

import asyncio
import json
import sys
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from watchbot.config import Settings  # noqa: E402
from watchbot.gemini import GeminiError  # noqa: E402
from watchbot.geocode import GeocodeError  # noqa: E402
from watchbot.watchers.spareeat_ai import (  # noqa: E402
    PlaceNotFound,
    describe,
    interpret,
    locate,
    to_wish,
)


async def main() -> None:
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    text = " ".join(sys.argv[1:])
    settings = Settings()
    if not settings.gemini_api_key:
        sys.exit("Put GEMINI_API_KEY in .env first (aistudio.google.com → Get API key).")

    async with httpx.AsyncClient() as http:
        try:
            answer = await interpret(http, settings.gemini_api_key, settings.gemini_model, text)
        except GeminiError as exc:
            sys.exit(f"❌ {settings.gemini_model}: {exc}")

        print(f"✅ {settings.gemini_model} answered:")
        print(json.dumps(answer.model_dump(), ensure_ascii=False, indent=2))
        if answer.kind != "wish" or answer.wish is None:
            return
        try:
            place = await locate(http, answer.wish.get("near"))
        except PlaceNotFound as exc:
            sys.exit(f"\n📍 OpenStreetMap found no place called {exc.query!r} in Israel.")
        except GeocodeError as exc:
            sys.exit(f"\n❌ OpenStreetMap: {exc}")

    if place is not None:
        print(f"\n📍 OpenStreetMap: {place.name} = {place.lat:.5f}, {place.lon:.5f}")
    wish = to_wish(text, answer.wish, place)
    if wish is None:
        print("\n⚠️ The wish didn't load.")
        return
    print(f"\nThe bot would show: {describe(wish)}")
    if not wish.narrow_enough:
        print("(No place or name, so the bot would ask where.)")


if __name__ == "__main__":
    asyncio.run(main())
