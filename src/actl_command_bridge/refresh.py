"""Cached calls: fresh answers, one refresh per key at a time, stale answers on failure."""

from __future__ import annotations

import itertools
import threading
from collections.abc import Callable

from agentctl_core.kernel.clock import Clock, iso

from .cache import Cache, Entry
from .errors import Cancelled, Error
from .verbs import AREA_RE

# A failed refresh of one of these is an answer about the request, not about the source.
_NEVER_STALE = ("forbidden", "not_found", "usage", "unsupported")

# run(stale): `stale(kind)` says whether an older answer stands in for a failure of that kind.
Run = Callable[[Callable[[str], bool]], dict]


def drop_named(cache: Cache, answer: dict) -> None:
    """Drop the areas an answer lists under `invalidates`."""
    named = answer.get("invalidates")
    for area in named if isinstance(named, list) else ():
        if isinstance(area, str) and AREA_RE.fullmatch(area):
            cache.drop_area(area)


class Refresher:
    def __init__(self, cache: Cache, clock: Clock) -> None:
        self.cache, self.clock = cache, clock
        self._count = itertools.count(1)
        self._failures: dict[str, tuple[int, Error]] = {}

    def clear(self) -> None:
        self._failures.clear()

    def _fresh(self, key: str, ttl: float) -> dict | None:
        entry = self.cache.get(key)
        if entry is not None and self.clock.now() - entry.ok_at < ttl:
            return entry.data
        return None

    def _old(self, key: str, stale_max: float | None, kind: str) -> Entry | None:
        """The answer that may stand in for a refresh that failed with `kind`."""
        entry = None if kind in _NEVER_STALE else self.cache.get(key)
        if entry is None:
            return None
        if stale_max is not None and self.clock.now() - entry.ok_at > stale_max:
            return None
        return entry

    def _stale(self, key: str, stale_max: float | None, error: Error) -> dict:
        entry = self._old(key, stale_max, error.kind)
        if entry is None:
            raise error.copy() from error
        return {**entry.data, "stale": {"since": iso(entry.ok_at), "error": error.kind}}

    def fallback(self, key: str, *, ttl: float, stale_max: float | None, error: Error) -> dict:
        """What is cached, when the program cannot even say which verbs it has."""
        found = self._fresh(key, ttl)
        return found if found is not None else self._stale(key, stale_max, error)

    def call(
        self,
        key: str,
        *,
        area: str,
        ttl: float,
        stale_max: float | None,
        run: Run,
        cancel: threading.Event | None,
    ) -> dict:
        found = self._fresh(key, ttl)
        if found is not None:
            return found
        arrived = next(self._count)
        with self.cache.flight(key, cancel):
            found = self._fresh(key, ttl)
            if found is not None:
                return found
            # A failure of the call this one waited for is this one's answer too.
            failed = self._failures.get(key)
            if failed and failed[0] > arrived:
                return self._stale(key, stale_max, failed[1])
            before = self.cache.generation(area)
            try:
                answer = run(lambda kind: self._old(key, stale_max, kind) is not None)
            except Cancelled:
                raise
            except Error as error:
                self._failures[key] = (next(self._count), error)
                return self._stale(key, stale_max, error)
            # A write during the run makes the answer too old to keep.
            current = self.cache.generation(area) == before
            drop_named(self.cache, answer)
            if current:
                self.cache.put(Entry(key, area, self.clock.now(), ttl, answer))
            return answer
