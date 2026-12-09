from ..config import Settings
from .base import Item, Watcher
from .spareeat import SpareEatWatcher

__all__ = ["Item", "Watcher", "enabled_watchers"]


def enabled_watchers(settings: Settings) -> dict[str, Watcher]:
    """Only the watchers that are configured. Users can subscribe only to these."""
    found: list[Watcher] = []
    if settings.spareeat_email and settings.spareeat_password:
        found.append(SpareEatWatcher(settings))
    return {w.name: w for w in found}
