"""The service `command-bridge.client`: every call of the program goes through here."""

from __future__ import annotations

import contextlib
import copy
import os
import threading
from collections.abc import Callable, Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any, BinaryIO

from orberad.kernel.clock import Clock, SystemClock, iso

from . import __version__, envelope, transfer
from .audit import AuditLog
from .cache import Cache, Entry
from .errors import KINDS, NOT_CONFIGURED_HINT, Cancelled, Error
from .refresh import Refresher, drop_named
from .running import Busy, Sessions
from .settings import BridgeConfig
from .verbs import area_of, canonical, check_verb, default_key, timeout_class

__all__ = ["KINDS", "Cancelled", "Client", "Error"]

_DESCRIBE_OK_S = 600.0
_DESCRIBE_FAILED_S = 60.0
_MIB = 1024 * 1024


class Client:
    """Thread safe: every method may be called from any thread at the same time."""

    Error = Error
    Cancelled = Cancelled

    def __init__(
        self,
        *,
        cache_dir: Path,
        audit: AuditLog,
        clock: Clock | None = None,
        environ: Mapping[str, str] | None = None,
    ) -> None:
        self._clock = clock or SystemClock()
        self._audit = audit
        self._environ = os.environ if environ is None else environ
        self._cache = Cache(cache_dir, clock=self._clock)
        self._refresher = Refresher(self._cache, self._clock)
        self._describe_lock = threading.Lock()
        self.configure(BridgeConfig())

    def configure(self, cfg: BridgeConfig) -> None:
        """Take a configuration. Writes nothing and starts nothing."""
        self._cfg = cfg
        self._sessions = Sessions(
            cfg, audit=self._audit, environ=self._environ, version=__version__
        )
        self._memo: tuple[float, dict | Error] | None = None
        self._refresher.clear()
        self._cache_checked = False

    # --- what is there -----------------------------------------------------------------

    def describe(self, *, refresh: bool = False) -> dict:
        self._require()
        self._use_cache()  # before anything is stored, or the first use would drop it
        with self._describe_lock:
            if not refresh:
                memo = self._remembered()
                if memo is not None:
                    at, found = memo
                    failed = isinstance(found, Error)
                    life = _DESCRIBE_FAILED_S if failed else _DESCRIBE_OK_S
                    if self._clock.now() - at < life:
                        if failed:
                            raise found.copy()
                        return copy.deepcopy(found)
            try:
                sessions = self._sessions
                limit = sessions.limit("describe", None)
                with sessions.open("describe", {}, limit=limit) as process:
                    answer = envelope.check_describe(sessions.exchange(process))
            except (Busy, Cancelled):
                raise
            except Error as error:
                failure = Error("unavailable", error.message)
                self._memo = (self._clock.now(), failure)
                raise failure.copy() from error
            now = self._clock.now()
            self._memo = (now, answer)
            self._cache.put(Entry("describe", "", now, _DESCRIBE_OK_S, answer))
            return copy.deepcopy(answer)

    def _remembered(self) -> tuple[float, dict | Error] | None:
        """The memo, else the answer another process left on disk."""
        if self._memo is None:
            self._use_cache()
            entry = self._cache.get("describe")
            if entry is not None and self._clock.now() - entry.ok_at < _DESCRIBE_OK_S:
                with contextlib.suppress(Error):
                    self._memo = (entry.ok_at, envelope.check_describe(entry.data))
        return self._memo

    def status(self) -> dict:
        """What the last `describe` said; never runs the program."""
        out: dict[str, Any] = {
            "configured": self._cfg.configured,
            "ok": False,
            "areas": {},
            "verbs": [],
            "targets": [],
            "error": "",
            "program": None,
            "checked": None,
        }
        if not self._cfg.configured:
            if self._cfg.problem:
                out["error"] = f"not_configured: {self._cfg.problem}"
            return out
        memo = self._remembered()
        if memo is None:
            return out
        at, found = memo
        out["checked"] = iso(at)
        if isinstance(found, Error):
            out["error"] = f"{found.kind}: {found.message}"
            return out
        found = copy.deepcopy(found)
        out.update(ok=True, verbs=list(found["verbs"]))
        out.update({key: found[key] for key in ("areas", "targets", "program")})
        return out

    def available(self, area: str | None = None) -> bool:
        if not self._cfg.configured:
            return False
        try:
            found = self.describe()
        except Error:
            return False
        return area is None or area in found["areas"]

    def supports(self, verb: str) -> bool:
        try:
            return self._cfg.configured and verb in self.describe()["verbs"]
        except Error:
            return False

    # --- calls -------------------------------------------------------------------------

    def call(
        self,
        verb: str,
        params: dict | None = None,
        *,
        ttl: float | None = None,
        key: str | None = None,
        write: bool = False,
        invalidate: Sequence[str] = (),
        timeout: float | None = None,
        stale_max: float | None = None,
        dry_run: bool = False,
        if_rev: str | None = None,
        context_source: str = "",
        cancel: threading.Event | None = None,
    ) -> dict:
        params = self._check(verb, params)
        if verb == "describe":
            return self.describe(refresh=True)
        cached = bool(ttl and ttl > 0 and not write)
        key = key or default_key(verb, params)
        try:
            entry = self._offered(verb)
        except Error as error:
            # The program is down: what it said before still serves.
            if not cached or error.kind != "unavailable":
                raise
            self._use_cache()
            return self._refresher.fallback(key, ttl=ttl, stale_max=stale_max, error=error)
        if entry["output"] == "bytes":
            raise Error("usage", f"{verb} answers with a file: use fetch")
        if entry["input"] == "bytes":
            raise Error("usage", f"{verb} takes a file: use push")
        _check_write(verb, entry, write)
        if (dry_run or if_rev is not None) and not write:
            raise Error("usage", "dry_run and if_rev need write")

        def run(stale: Callable[[str], bool] | None = None) -> dict:
            sessions = self._sessions
            with sessions.open(
                verb,
                params,
                limit=self._limit(verb, timeout, write=write),
                write=write,
                extra={"dry_run": dry_run or None, "if_rev": if_rev},
                cancel=cancel,
                caller=context_source,
                stale=stale,
            ) as process:
                return sessions.exchange(process)

        if not cached:
            return self._acting(run, verb, write, dry_run, invalidate)
        self._use_cache()
        return self._refresher.call(
            key,
            area=area_of(verb),
            ttl=ttl,
            stale_max=stale_max,
            run=run,
            cancel=cancel,
        )

    def stream(
        self,
        verb: str,
        params: dict | None = None,
        *,
        timeout: float | None = None,
        cancel: threading.Event | None = None,
        context_source: str = "",
    ) -> Iterator[dict]:
        """Each event, then the envelope. Closing the iterator ends the program."""
        params = self._check(verb, params)
        entry = self._offered(verb)
        if entry["output"] == "bytes" or entry["input"] == "bytes":
            raise Error("usage", f"{verb} moves a file: it cannot be streamed")
        _check_write(verb, entry, False)
        wanted = entry["stream"]
        sessions = self._sessions
        with sessions.open(
            verb,
            params,
            limit=self._limit(verb, timeout),
            extra={"stream": wanted or None},
            cancel=cancel,
            caller=context_source,
        ) as process:
            last = b""
            for line in process.lines():
                if not line.strip():
                    continue
                last = line
                event = envelope.parse_object(line)
                if wanted and envelope.is_event(event):
                    yield event
            answer = sessions.conclude(process, envelope.parse(last))
        drop_named(self._cache, answer)
        yield answer

    def fetch(
        self,
        verb: str,
        params: dict | None,
        *,
        out: BinaryIO | Path,
        max_bytes: int,
        timeout: float | None = None,
        cancel: threading.Event | None = None,
        context_source: str = "",
    ) -> dict:
        params = self._check(verb, params)
        entry = self._offered(verb)
        if entry["output"] != "bytes":
            raise Error("usage", f"{verb} does not answer with a file")
        limit = min(max_bytes, self._cfg.max_download_mb * _MIB)
        sessions = self._sessions
        with sessions.open(
            verb,
            params,
            limit=sessions.limit("file", timeout),
            write=entry["write"],
            cancel=cancel,
            caller=context_source,
        ) as process:
            answer = transfer.download(process, out, limit, sessions.conclude)
        drop_named(self._cache, answer)
        return answer

    def push(
        self,
        verb: str,
        params: dict | None,
        path: Path,
        *,
        write: bool = True,
        invalidate: Sequence[str] = (),
        timeout: float | None = None,
        cancel: threading.Event | None = None,
        context_source: str = "",
    ) -> dict:
        params = self._check(verb, params)
        entry = self._offered(verb)
        if entry["input"] != "bytes":
            raise Error("usage", f"{verb} does not take a file")
        _check_write(verb, entry, write)
        path = Path(path)
        size = transfer.upload_size(path, self._cfg.max_upload_mb * _MIB)

        def run() -> dict:
            sessions = self._sessions
            with sessions.open(
                verb,
                params,
                limit=sessions.limit("file", timeout),
                write=write,
                extra={"bytes": size},
                upload=path,
                cancel=cancel,
                caller=context_source,
            ) as process:
                return sessions.exchange(process)

        return self._acting(run, verb, write, False, invalidate)

    # --- the cache ---------------------------------------------------------------------

    def invalidate(self, area: str | None = None) -> None:
        if area is None:
            self._cache.drop_all()
        else:
            self._cache.drop_area(area)
        if not area:
            self._memo = None
            self._refresher.clear()

    def cached(self, prefix: str) -> list[tuple[str, dict]]:
        """Cached answers whose key starts with prefix, newest first, however old."""
        if not self._cfg.configured:
            return []
        self._use_cache()
        out = []
        for entry in self._cache.entries(prefix):
            if self._clock.now() - entry.ok_at > entry.ttl:
                entry.data["stale"] = {"since": iso(entry.ok_at), "error": "expired"}
            out.append((entry.key, entry.data))
        return out

    def _use_cache(self) -> None:
        """Once per configuration, before the first use: another command, another cache."""
        if not self._cache_checked:
            self._cache.check_command(self._cfg.command)
            self._cache_checked = True

    def _acting(
        self,
        run: Callable[[], dict],
        verb: str,
        write: bool,
        dry_run: bool,
        invalidate: Sequence[str],
    ) -> dict:
        try:
            answer = run()
        finally:
            # Also after a failure: the program may have changed something before it failed.
            if write and not dry_run:
                for area in (area_of(verb), *invalidate):
                    if area:
                        self._cache.drop_area(area)
        if not dry_run:
            drop_named(self._cache, answer)
        return answer

    # --- what a call needs -------------------------------------------------------------

    def _require(self) -> None:
        if not self._cfg.configured:
            raise Error("not_configured", self._cfg.problem or NOT_CONFIGURED_HINT)

    def _check(self, verb: str, params: dict | None) -> dict:
        self._require()
        check_verb(verb)
        if params is None:
            return {}
        if not isinstance(params, dict):
            raise Error("usage", "params must be an object")
        try:
            canonical(params).encode()
        except (TypeError, ValueError) as error:
            raise Error("usage", "params are not valid JSON") from error
        return params

    def _offered(self, verb: str) -> dict:
        entry = self.describe()["verbs"].get(verb)
        if entry is None:
            raise Error("unsupported", f"{verb} is not offered")
        return entry

    def _limit(self, verb: str, timeout: float | None, *, write: bool = False) -> float:
        preferred = None
        memo = self._memo
        if verb == "ask" and memo and isinstance(memo[1], dict):
            preferred = memo[1]["limits"]["ask_s"]
        klass = timeout_class(verb, write=write, file=False)
        return self._sessions.limit(klass, timeout, preferred)


def _check_write(verb: str, entry: dict, write: bool) -> None:
    if write != entry["write"]:
        raise Error("usage", f"{verb} {'needs' if entry['write'] else 'does not take'} write")
