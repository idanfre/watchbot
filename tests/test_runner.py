from datetime import timedelta

import pytest

from watchbot.runner import run_watchers
from watchbot.watchers.base import Item, LoginFailed, Watcher

from .conftest import ADMIN


class FakeWatcher(Watcher):
    name = "fake"
    description = "test watcher"

    def __init__(self, items=(), interval=timedelta(0)):
        self.items = list(items)
        self.interval = interval
        self.error: Exception | None = None
        self.calls: list[dict] = []

    async def fetch(self, http, filters):
        self.calls.append(filters)
        if self.error:
            raise self.error
        return self.items


def setup(ctx, watcher, subscribers=(ADMIN,), filters=None):
    ctx.watchers = {watcher.name: watcher}
    for uid in subscribers:
        ctx.state.subscriptions[uid] = {watcher.name: filters or {}}


async def test_each_item_is_sent_once_per_user(ctx):
    setup(ctx, FakeWatcher([Item("a", "A"), Item("b", "B")]), subscribers=(1, 2))
    await run_watchers(ctx)
    ctx.now += timedelta(minutes=10)
    await run_watchers(ctx)
    assert sorted(ctx.tg.sent) == [(1, "A", None), (1, "B", None), (2, "A", None), (2, "B", None)]


async def test_no_subscribers_means_no_fetch(ctx):
    watcher = FakeWatcher([Item("a", "A")])
    ctx.watchers = {"fake": watcher}
    await run_watchers(ctx)
    assert watcher.calls == []


async def test_interval_is_respected(ctx):
    watcher = FakeWatcher(interval=timedelta(hours=1))
    setup(ctx, watcher)
    await run_watchers(ctx)
    ctx.now += timedelta(minutes=10)
    await run_watchers(ctx)
    assert len(watcher.calls) == 1

    await run_watchers(ctx, force=True)
    assert len(watcher.calls) == 2

    ctx.now += timedelta(minutes=58)  # a slightly early cron still counts as due
    await run_watchers(ctx)
    assert len(watcher.calls) == 3


async def test_same_filters_share_one_fetch(ctx):
    watcher = FakeWatcher()
    setup(ctx, watcher, subscribers=(1, 2), filters={"city": "tlv"})
    ctx.state.subscriptions[3] = {"fake": {"city": "haifa"}}
    await run_watchers(ctx)
    assert sorted(c["city"] for c in watcher.calls) == ["haifa", "tlv"]


async def test_failure_alerts_admin_once_then_recovery(ctx):
    watcher = FakeWatcher()
    watcher.error = RuntimeError("token expired")
    setup(ctx, watcher)

    for _ in range(5):
        await run_watchers(ctx)
    alerts = [t for t in ctx.tg.to(ADMIN) if "failed" in t]
    assert len(alerts) == 1 and "token expired" in alerts[0]
    assert ctx.state.watchers["fake"].fail_count == 5

    watcher.error = None
    await run_watchers(ctx)
    assert "working again" in ctx.tg.to(ADMIN)[-1]
    assert ctx.state.watchers["fake"].fail_count == 0


async def test_login_failure_fails_the_run_after_the_other_watchers(ctx):
    broken, working = FakeWatcher(), FakeWatcher([Item("a", "A")])
    broken.error = LoginFailed("wrong password")
    working.name = "other"
    ctx.watchers = {"fake": broken, "other": working}
    ctx.state.subscriptions[ADMIN] = {"fake": {}, "other": {}}

    with pytest.raises(LoginFailed, match="wrong password"):
        await run_watchers(ctx)
    assert ctx.tg.to(ADMIN) == ["A"]  # the other watcher still ran
    assert ctx.state.watchers["fake"].fail_count == 1  # and the failure was recorded


async def test_other_failures_dont_fail_the_run(ctx):
    watcher = FakeWatcher()
    watcher.error = RuntimeError("search timed out")
    setup(ctx, watcher)
    await run_watchers(ctx)  # doesn't raise
    assert ctx.state.watchers["fake"].fail_count == 1


async def test_failed_send_is_retried_next_run(ctx):
    setup(ctx, FakeWatcher([Item("a", "A")]), subscribers=(5,))
    ctx.tg.blocked.add(5)
    await run_watchers(ctx)
    assert not ctx.state.is_seen("fake", "5:a")
    assert ctx.state.watchers["fake"].fail_count == 0  # one user's problem isn't a watcher failure

    ctx.tg.blocked.clear()
    await run_watchers(ctx)
    assert ctx.tg.to(5) == ["A"]
