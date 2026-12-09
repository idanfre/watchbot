"""Everything the bot remembers between runs. store.py keeps it in two JSON files."""

from datetime import datetime

from pydantic import BaseModel, Field


class User(BaseModel):
    name: str
    approved_at: datetime


class WatcherStatus(BaseModel):
    last_run: datetime | None = None
    last_ok: datetime | None = None
    last_error: str | None = None
    fail_count: int = 0
    alerted: bool = False


class State(BaseModel):
    # Written by the webhook (users.json)
    users: dict[int, User] = Field(default_factory=dict)
    pending: dict[int, str] = Field(default_factory=dict)  # user id -> display name
    # user id -> watcher name -> that user's filters for it ({} = no filters)
    subscriptions: dict[int, dict[str, dict]] = Field(default_factory=dict)
    # Written by the scheduled job (state.json)
    watchers: dict[str, WatcherStatus] = Field(default_factory=dict)
    # watcher name -> "<user id>:<item key>" -> when it was sent
    seen: dict[str, dict[str, datetime]] = Field(default_factory=dict)
    # watcher name -> the names users can pick from, as of its last successful fetch
    catalogs: dict[str, list[str]] = Field(default_factory=dict)
    # the "/" menus last sent to Telegram, so they're only re-sent when they change
    bot_commands: str = ""

    def subscribers(self, watcher: str) -> dict[int, dict]:
        return {uid: subs[watcher] for uid, subs in self.subscriptions.items() if watcher in subs}

    def remove_user(self, uid: int) -> None:
        self.users.pop(uid, None)
        self.pending.pop(uid, None)
        self.subscriptions.pop(uid, None)

    def is_seen(self, watcher: str, key: str) -> bool:
        return key in self.seen.get(watcher, {})

    def mark_seen(self, watcher: str, key: str, when: datetime) -> None:
        self.seen.setdefault(watcher, {})[key] = when

    def prune_seen(self, older_than: datetime) -> None:
        for keys in self.seen.values():
            for key in [k for k, when in keys.items() if when < older_than]:
                del keys[key]
