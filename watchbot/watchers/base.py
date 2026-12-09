from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

import httpx


@dataclass(frozen=True)
class Item:
    """One thing worth notifying about."""

    key: str  # stable id: the same item must always get the same key (used to avoid repeats)
    text: str  # Telegram HTML
    photo_url: str | None = None
    data: dict[str, Any] = field(default_factory=dict, compare=False)  # raw fields, for matches()


class Watcher(ABC):
    """A data source. Subclass it, then register it in watchers/__init__.py.

    Each subscriber has a `filters` dict. The runner:
      1. groups subscribers by `query(filters)` and calls `fetch()` once per group,
      2. sends each user the unseen items where `matches(item, filters)` is true.
    """

    name: str
    description: str
    interval: timedelta = timedelta(0)  # 0 = check on every run

    @abstractmethod
    async def fetch(self, http: httpx.AsyncClient, query: dict) -> list[Item]:
        """Return everything currently available for `query`.

        Return all of it, even items already sent: the runner skips the ones each user already got.
        Raise on errors; the runner counts failures and alerts the admins.
        """

    def query(self, filters: dict) -> dict:
        """The part of a user's filters the server needs. Users with equal queries share a fetch.

        Default: all of them. Override to return {} when the server returns everything and
        filtering happens in `matches()`.
        """
        return filters

    def matches(self, item: Item, filters: dict) -> bool:
        """Whether this user wants this item. Default: everything their query returned."""
        return True

    def command(self, filters: dict, args: list[str]) -> tuple[dict, str]:
        """Handle `/<name> ...` from a user. Return (new filters, reply as Telegram HTML).

        Calling it subscribes the user to this watcher.
        """
        return filters, f"<b>{self.name}</b> has no settings. You're subscribed."
