"""Ask the real Gemini what a message means, with GEMINI_API_KEY from .env.

    uv run scripts/try_gemini.py "bakeries in Haifa under 30 shekels, pickup after 6pm"
    uv run scripts/try_gemini.py "טיבי"

Shows Gemini's answer and what the bot would reply. The key is never printed.
"""

import asyncio
import json
import sys
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from watchbot.config import Settings  # noqa: E402
from watchbot.gemini import GeminiError  # noqa: E402
from watchbot.watchers.spareeat import SpareEatWatcher  # noqa: E402
from watchbot.watchers.spareeat_ai import interpret  # noqa: E402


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

    if answer.kind == "wish" and answer.wish is not None:
        _, reply = SpareEatWatcher(settings).wish_reply({}, text, answer.wish)
        print(f"\nThe bot would reply:\n{reply.text}")
        for row in reply.buttons or []:
            print("   " + "  ".join(f"[{label}]" for label, _ in row))


if __name__ == "__main__":
    asyncio.run(main())
