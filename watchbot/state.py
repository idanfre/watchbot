"""Everything the bot remembers between runs, stored as one JSON file."""

from datetime import datetime
from pathlib import Path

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
    tg_offset: int = 0
    users: dict[int, User] = Field(default_factory=dict)
    pending: dict[int, str] = Field(default_factory=dict)  # user id -> display name
    # user id -> watcher name -> that user's filters for it ({} = no filters)
    subscriptions: dict[int, dict[str, dict]] = Field(default_factory=dict)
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


def load_state(path: Path) -> State:
    if not path.exists():
        return State()
    return State.model_validate_json(path.read_text(encoding="utf-8"))


def save_state(state: State, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(state.model_dump_json(indent=2), encoding="utf-8")
    tmp.replace(path)  # atomic: never leaves a half-written state file
