"""Run each due watcher and send new items to its subscribers."""

import html
import json
import logging
from collections import defaultdict
from datetime import timedelta

from .context import Context
from .state import WatcherStatus
from .telegram import TelegramError
from .watchers.base import LoginFailed, Watcher

log = logging.getLogger(__name__)

FAIL_ALERT_AFTER = 3
# GitHub's cron fires late or early by a few minutes; don't skip an hourly check over that.
SCHEDULE_SLACK = timedelta(minutes=3)


async def run_watchers(ctx: Context, only: list[str] | None = None, force: bool = False) -> None:
    """Raises LoginFailed after running every watcher if one couldn't log in, so the job fails."""
    login_failed: LoginFailed | None = None
    for watcher in ctx.watchers.values():
        if only and watcher.name not in only:
            continue
        status = ctx.state.watchers.setdefault(watcher.name, WatcherStatus())
        if not force and not is_due(status, watcher, ctx):
            log.info("%s: not due yet", watcher.name)
            continue
        subscribers = ctx.state.subscribers(watcher.name)
        if not subscribers:
            log.info("%s: no subscribers, skipping", watcher.name)
            continue

        status.last_run = ctx.now
        try:
            await check(ctx, watcher, subscribers)
        except Exception as exc:
            log.exception("%s failed", watcher.name)
            await record_failure(ctx, watcher, status, exc)
            if isinstance(exc, LoginFailed):
                login_failed = login_failed or exc
        else:
            await record_success(ctx, watcher, status)
    if login_failed:
        raise login_failed


def is_due(status: WatcherStatus, watcher: Watcher, ctx: Context) -> bool:
    return status.last_run is None or ctx.now - status.last_run >= watcher.interval - SCHEDULE_SLACK


async def check(ctx: Context, watcher: Watcher, subscribers: dict[int, dict]) -> None:
    # Users whose filters need the same server query share one fetch.
    groups: dict[str, list[int]] = defaultdict(list)
    for uid, filters in subscribers.items():
        groups[json.dumps(watcher.query(filters), sort_keys=True)].append(uid)

    for query_json, uids in groups.items():
        items = await watcher.fetch(ctx.http, json.loads(query_json))
        if watcher.catalog:
            ctx.state.catalogs[watcher.name] = sorted(set(watcher.catalog))
        log.info("%s: %d item(s) for %d user(s)", watcher.name, len(items), len(uids))
        for item in items:
            for uid in uids:
                if not watcher.matches(item, subscribers[uid]):
                    continue
                seen_key = f"{uid}:{item.key}"
                if ctx.state.is_seen(watcher.name, seen_key):
                    continue
                try:
                    await ctx.tg.send_item(uid, item)
                except TelegramError as exc:
                    log.warning("could not send an alert to a user: %s", exc)
                    continue  # not marked as seen, so it's retried next run
                ctx.state.mark_seen(watcher.name, seen_key, ctx.now)


async def record_failure(ctx: Context, watcher: Watcher, status: WatcherStatus, exc: Exception):
    status.fail_count += 1
    status.last_error = f"{type(exc).__name__}: {exc}"[:300]
    if status.fail_count >= FAIL_ALERT_AFTER and not status.alerted:
        status.alerted = True
        await ctx.notify_admins(
            f"⚠️ <b>{watcher.name}</b> failed {status.fail_count} times in a row:\n"
            f"<code>{html.escape(status.last_error)}</code>"
        )


async def record_success(ctx: Context, watcher: Watcher, status: WatcherStatus) -> None:
    if status.alerted:
        await ctx.notify_admins(f"✅ <b>{watcher.name}</b> is working again.")
    status.fail_count = 0
    status.alerted = False
    status.last_error = None
    status.last_ok = ctx.now
