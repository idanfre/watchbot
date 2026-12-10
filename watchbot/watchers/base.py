from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

import httpx

# Inline keyboard: rows of (label, callback_data)
Buttons = list[list[tuple[str, str]]]


class LoginFailed(Exception):
    """A watcher couldn't log in to its source. The run finishes, then exits with an error."""


@dataclass(frozen=True)
class Reply:
    """A message to send back to a user: Telegram HTML, with optional inline buttons."""

    text: str
    buttons: Buttons | None = None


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
    # One line for the welcome message, telling a new user what to do first.
    intro: str = ""
    # True: a plain message (no /command) is handled as `/<name> <message>`.
    # Only used when exactly one enabled watcher sets it.
    takes_text: bool = False
    # Names users can pick from (e.g. every store). Set it in fetch(); the runner saves it in
    # the state, and command() gets the last saved one to spot typos.
    catalog: list[str] | None = None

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

    def command(self, filters: dict, args: list[str], catalog: list[str]) -> tuple[dict, Reply]:
        """Handle `/<name> ...` from a user. Return (new filters, reply).

        Calling it subscribes the user to this watcher. `catalog` is the last saved catalog
        ([] if none yet).
        """
        return filters, Reply(f"<b>{self.name}</b> has no settings. You're subscribed.")

    async def text(
        self, http: httpx.AsyncClient, filters: dict, text: str, catalog: list[str]
    ) -> tuple[dict, Reply]:
        """Handle words a user sent: a plain message (when `takes_text`) or `/<name> words`.

        Async so a watcher can look something up first (e.g. ask Gemini what the words mean).
        Must not raise for a passing problem: reply with it instead. Default: `command()`.
        """
        return self.command(filters, text.split(), catalog)

    def location(self, filters: dict, lat: float, lon: float) -> tuple[dict, Reply] | None:
        """Handle a location pin the user sent (when `takes_text`). None: this watcher doesn't
        use locations."""
        return None

    def button(self, filters: dict, data: str, catalog: list[str]) -> tuple[dict, Reply]:
        """Handle a press on a button this watcher sent, whose callback data was `<name>:<data>`.

        The reply replaces the message the button was on. Default: show the settings again.
        """
        return self.command(filters, [], catalog)
