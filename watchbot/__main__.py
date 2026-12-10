import argparse
import asyncio
import logging
from pathlib import Path

from .app import run_once, set_webhook
from .config import Settings
from .watchers.base import LoginFailed


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="watchbot")
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run-once", help="run the watchers that are due")
    run.add_argument(
        "--state-dir", type=Path, default=Path("state"), help="folder with the state files"
    )
    run.add_argument("--only", action="append", metavar="WATCHER", help="run only this watcher")
    run.add_argument("--force", action="store_true", help="ignore watcher intervals")
    run.add_argument("--dry-run", action="store_true", help="print messages instead of sending")
    hook = sub.add_parser("set-webhook", help="tell Telegram where to send messages")
    hook.add_argument("url", help="e.g. https://your-project.vercel.app/api/telegram")
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    # httpx logs every request URL at INFO, and Telegram URLs contain the bot token.
    logging.getLogger("httpx").setLevel(logging.WARNING)

    settings = Settings()
    if args.command == "set-webhook":
        asyncio.run(set_webhook(settings, args.url))
        print(f"✅ Telegram now sends messages to {args.url}")
        return
    try:
        asyncio.run(
            run_once(
                settings, args.state_dir, only=args.only, force=args.force, dry_run=args.dry_run
            )
        )
    except LoginFailed as exc:
        # The traceback is logged already; exit 1 so the job shows as failed.
        raise SystemExit(f"{type(exc).__name__}: {exc}") from None


if __name__ == "__main__":
    main()
