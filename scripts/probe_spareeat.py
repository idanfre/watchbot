"""Sign in to SpareEat with the account in .env and show what the search returns right now.

    uv run scripts/probe_spareeat.py               # summary of every store
    uv run scripts/probe_spareeat.py --save tivi   # also save the raw response as a test fixture

The login token is never printed or saved.
"""

import argparse
import asyncio
import json
import sys
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from watchbot.app import USER_AGENT  # noqa: E402
from watchbot.config import Settings  # noqa: E402
from watchbot.watchers.spareeat import login, parse, search  # noqa: E402

FIXTURES = Path(__file__).resolve().parent.parent / "tests" / "fixtures"


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--save", metavar="NAME", help="save to tests/fixtures/spareeat_NAME.json")
    args = parser.parse_args()

    settings = Settings()
    if not (settings.spareeat_email and settings.spareeat_password):
        sys.exit("Put SPAREEAT_EMAIL and SPAREEAT_PASSWORD in .env first.")

    async with httpx.AsyncClient(timeout=30, headers={"User-Agent": USER_AGENT}) as http:
        token = await login(http, settings.spareeat_email, settings.spareeat_password)
        print("✅ signed in")
        body = await search(http, token)

    shops = body.get("Results") or []
    print(f"{len(shops)} stores (TotalResults={body.get('TotalResults')})\n")
    for shop in shops:
        name = shop.get("HebrewRestaurantName") or shop.get("RestaurantName")
        print(
            f"  {name!s:30.30}  items_left={shop.get('ItemsLeft')!s:>3}  "
            f"product={shop.get('ProductId')!s:>6}  pickup={shop.get('PickupDate')} "
            f"{shop.get('PickupTimeFrom')}-{shop.get('PickupTimeTo')}"
        )
    print(f"\n{len(parse(body))} basket(s) available now")

    if args.save:
        FIXTURES.mkdir(parents=True, exist_ok=True)
        path = FIXTURES / f"spareeat_{args.save}.json"
        path.write_text(json.dumps(body, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"saved -> {path}")


if __name__ == "__main__":
    asyncio.run(main())
