"""The conversation each place last used, so that the next message continues it. Ids only."""

from __future__ import annotations

from agentctl_core.kernel.clock import iso
from agentctl_core.kernel.store import JsonStore

PLACES = ("cli", "web")
_ID_MAX = 200


class Conversations:
    def __init__(self, store: JsonStore) -> None:
        self.store = store

    def current(self, place: str) -> str | None:
        _check(place)
        found = self.store.read().get("places", {}).get(place, {}).get("conversation")
        return found if isinstance(found, str) and found else None

    def remember(self, place: str, conversation: str) -> None:
        _check(place)
        if not isinstance(conversation, str) or not 0 < len(conversation) <= _ID_MAX:
            return

        def change(data: dict) -> dict:
            places = data.setdefault("places", {})
            places[place] = {"conversation": conversation, "at": iso()}
            return data

        self.store.update(change)

    def forget(self, place: str | None = None) -> None:
        """Forget one place's conversation; None: every place's."""
        if place is not None:
            _check(place)

        def change(data: dict) -> dict | None:
            places = data.get("places", {})
            gone = list(places) if place is None else [p for p in (place,) if p in places]
            if not gone:
                return None
            for name in gone:
                del places[name]
            return data

        self.store.update(change)


def _check(place: str) -> None:
    if place not in PLACES:
        raise ValueError(f"not a place: {place!r}")
