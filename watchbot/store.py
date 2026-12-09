"""Where the State is kept: two JSON files, each written by only one part of the bot.

  users.json  users, access requests and their stores. Written by the webhook, on messages.
  state.json  sent alerts, watcher status, catalogs. Written by the scheduled job.

One writer per file, so the webhook and the job never overwrite each other's changes.
Both read both files. The job reads them from a checkout of the state repo (LocalStore);
the webhook reads and writes them through the GitHub API (GitHubStore).
"""

import base64
import json
from pathlib import Path
from typing import Protocol

import httpx

from .state import State

USERS_FILE = "users.json"
RUN_FILE = "state.json"
USER_FIELDS = {"users", "pending", "subscriptions"}


class Conflict(Exception):
    """The file changed since it was read: read it again and redo the change."""


class Store(Protocol):
    async def read(self, name: str) -> tuple[str | None, str | None]:
        """(file text or None if missing, version to pass to write())."""
        ...

    async def write(self, name: str, text: str, version: str | None) -> None:
        """Raise Conflict if the file is no longer at `version`."""
        ...


async def load(store: Store) -> tuple[State, str | None, bool]:
    """Read both files into one State. Returns (state, users.json version, users.json exists)."""
    run_text, _ = await store.read(RUN_FILE)
    users_text, users_version = await store.read(USERS_FILE)
    data = json.loads(run_text) if run_text else {}
    if users_text:
        # Before users.json existed, everything was in state.json: that's used until it exists.
        data.update(json.loads(users_text))
    return State.model_validate(data), users_version, users_text is not None


async def save_users(store: Store, state: State, version: str | None) -> None:
    await store.write(USERS_FILE, _dump(state, include=USER_FIELDS), version)


async def save_run(store: Store, state: State, users_file_exists: bool) -> None:
    # Until the webhook creates users.json, the users stay in state.json, as before.
    await store.write(
        RUN_FILE, _dump(state, exclude=USER_FIELDS if users_file_exists else set()), None
    )


def _dump(state: State, **fields: set[str]) -> str:
    return state.model_dump_json(indent=2, **fields) + "\n"


class LocalStore:
    """Files in a folder. No conflict checks: only the job uses it, and runs never overlap."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder

    async def read(self, name: str) -> tuple[str | None, str | None]:
        path = self.folder / name
        return (path.read_text(encoding="utf-8") if path.exists() else None), None

    async def write(self, name: str, text: str, version: str | None) -> None:
        path = self.folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(path)  # atomic: never leaves a half-written file


class GitHubStore:
    """Files in a GitHub repo, through the contents API. Each write is one commit.

    The version is the file's blob sha: GitHub refuses a write whose sha is no longer current,
    which is how two messages handled at the same moment don't lose each other's changes.
    """

    def __init__(self, http: httpx.AsyncClient, repo: str, token: str) -> None:
        self._http = http
        self._url = f"https://api.github.com/repos/{repo}/contents/"
        self._headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }

    async def read(self, name: str) -> tuple[str | None, str | None]:
        resp = await self._http.get(self._url + name, headers=self._headers)
        if resp.status_code == 404:
            return None, None
        resp.raise_for_status()
        body = resp.json()
        if body.get("content"):
            text = base64.b64decode(body["content"]).decode()
        else:  # over 1 MB: GitHub leaves the content out of the JSON, so fetch it raw
            raw = await self._http.get(
                self._url + name,
                headers={**self._headers, "Accept": "application/vnd.github.raw+json"},
            )
            raw.raise_for_status()
            text = raw.text
        return text, body["sha"]

    async def write(self, name: str, text: str, version: str | None) -> None:
        body = {
            "message": f"update {name}",
            "content": base64.b64encode(text.encode()).decode(),
        }
        if version:
            body["sha"] = version
        resp = await self._http.put(self._url + name, headers=self._headers, json=body)
        if resp.status_code in (409, 422):  # sha out of date, or the file appeared meanwhile
            raise Conflict(name)
        resp.raise_for_status()
