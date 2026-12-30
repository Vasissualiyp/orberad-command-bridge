"""The answer cache: memory in front of one 0600 file per key. Best effort on disk."""

from __future__ import annotations

import contextlib
import copy
import hashlib
import json
import os
import secrets
import threading
from collections import OrderedDict
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path

from agentctl_core.kernel.clock import Clock
from agentctl_core.kernel.store import ensure_dir

from .errors import Cancelled
from .verbs import AREA_RE

_COMMAND_FILE = "command"
# Replaced at every drop, so that another process sees the drop in `generation`.
_DROPPED = ".dropped-"


@dataclass
class Entry:
    key: str
    area: str
    ok_at: float  # epoch seconds of the answer
    ttl: float
    data: dict


def _digest(key: str) -> str:
    return hashlib.sha1(key.encode(errors="surrogatepass"), usedforsecurity=False).hexdigest()[:20]


def _signature(path: Path) -> tuple[int, int] | None:
    try:
        found = path.stat()
    except OSError:
        return None
    return found.st_mtime_ns, found.st_ino


class Cache:
    """Thread safe. What goes in and what comes out are copies."""

    def __init__(
        self, directory: Path, *, clock: Clock, max_memory: int = 200, max_files: int = 1000
    ) -> None:
        self.directory, self.clock = directory, clock
        self.max_memory, self.max_files = max_memory, max_files
        self._lock = threading.RLock()
        # key -> (entry, its file, the file's signature). The signature tells whether another
        # process has replaced or removed the file; None when the file could not be written.
        self._memory: OrderedDict[str, tuple[Entry, Path, tuple[int, int] | None]] = OrderedDict()
        self._flights: dict[str, tuple[threading.Lock, int]] = {}
        self._dropped: dict[str, int] = {}
        self._dropped_all = 0

    def _path(self, entry: Entry) -> Path:
        return self.directory / f"{entry.area or '_'}--{_digest(entry.key)}.json"

    def get(self, key: str) -> Entry | None:
        with self._lock:
            held = self._memory.get(key)
            if held:
                entry, path, signature = held
                if signature is None or signature == _signature(path):
                    self._memory.move_to_end(key)
                    return copy.deepcopy(entry)
                del self._memory[key]
            found = []
            for path in self._files(f"*--{_digest(key)}.json"):
                entry = self._load(path)
                if entry and entry.key == key:
                    found.append((entry, path))
            if not found:
                return None
            entry, path = max(found, key=lambda pair: pair[0].ok_at)
            self._remember(entry, path, _signature(path))
            return copy.deepcopy(entry)

    def put(self, entry: Entry) -> None:
        entry = copy.deepcopy(entry)
        path = self._path(entry)
        with self._lock:
            signature = None
            with contextlib.suppress(OSError, UnicodeError):
                self._write(path, json.dumps({"v": 1, **vars(entry)}, ensure_ascii=False))
                signature = _signature(path)
                self._prune()
            self._remember(entry, path, signature)

    def _remember(self, entry: Entry, path: Path, signature: tuple[int, int] | None) -> None:
        self._memory[entry.key] = (entry, path, signature)
        self._memory.move_to_end(entry.key)
        while len(self._memory) > self.max_memory:
            self._memory.popitem(last=False)

    def _write(self, path: Path, content: str) -> None:
        ensure_dir(self.directory)
        if self.directory.stat().st_mode & 0o077:
            self.directory.chmod(0o700)
        temporary = self.directory / f".{path.name}.{secrets.token_hex(4)}.tmp"
        try:
            fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as file:
                os.fchmod(file.fileno(), 0o600)
                file.write(content)
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)

    def _files(self, pattern: str) -> list[Path]:
        try:
            return list(self.directory.glob(pattern))
        except OSError:
            return []

    def _load(self, path: Path) -> Entry | None:
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            entry = Entry(
                raw["key"], raw["area"], float(raw["ok_at"]), float(raw["ttl"]), raw["data"]
            )
            if not (isinstance(entry.key, str) and isinstance(entry.data, dict)):
                raise ValueError("not a cache entry")
        except OSError:
            return None
        except (ValueError, KeyError, TypeError, RecursionError):
            with contextlib.suppress(OSError):
                path.unlink(missing_ok=True)
            return None
        return entry

    def _prune(self) -> None:
        files = self._files("*--*.json")
        if len(files) <= self.max_files:
            return
        files.sort(key=lambda p: (_signature(p) or (0, 0))[0])
        for path in files[: len(files) - self.max_files]:
            path.unlink(missing_ok=True)

    def generation(self, area: str) -> tuple:
        """Changes when the area is dropped, in this process or another: an answer asked for
        before that must not be put."""
        with self._lock:
            return (
                self._dropped_all,
                self._dropped.get(area, 0),
                _signature(self.directory / f"{_DROPPED}all"),
                _signature(self.directory / f"{_DROPPED}{area or '_'}"),
            )

    def drop_area(self, area: str) -> None:
        if area and not AREA_RE.fullmatch(area):
            return
        with self._lock:
            self._dropped[area] = self._dropped.get(area, 0) + 1
            for key in [k for k, held in self._memory.items() if held[0].area == area]:
                del self._memory[key]
            self._unlink(f"{area or '_'}--*.json")
            self._mark(area or "_")

    def drop_all(self) -> None:
        with self._lock:
            self._dropped_all += 1
            self._memory.clear()
            self._unlink("*--*.json")
            self._unlink(".*.tmp")
            self._mark("all")

    def _mark(self, name: str) -> None:
        with contextlib.suppress(OSError):
            self._write(self.directory / f"{_DROPPED}{name}", "")

    def _unlink(self, pattern: str) -> None:
        for path in self._files(pattern):
            with contextlib.suppress(OSError):
                path.unlink(missing_ok=True)

    def entries(self, prefix: str) -> list[Entry]:
        """Every entry whose key starts with prefix, newest first."""
        with self._lock:
            found = [self._load(path) for path in self._files("*--*.json")]
            found += [held[0] for held in self._memory.values() if held[2] is None]
            newest: dict[str, Entry] = {}
            for entry in sorted(filter(None, found), key=lambda e: e.ok_at):
                if entry.key.startswith(prefix):
                    newest[entry.key] = entry
            ordered = sorted(newest.values(), key=lambda e: e.ok_at, reverse=True)
            return copy.deepcopy(ordered)

    @contextlib.contextmanager
    def flight(self, key: str, cancel: threading.Event | None = None) -> Iterator[None]:
        """One holder per key at a time; a waiter gives up with Cancelled when `cancel` is set."""
        with self._lock:
            lock, users = self._flights.get(key, (threading.Lock(), 0))
            self._flights[key] = (lock, users + 1)
        try:
            with _held(lock, cancel):
                yield
        finally:
            with self._lock:
                lock, users = self._flights[key]
                if users == 1:
                    del self._flights[key]
                else:
                    self._flights[key] = (lock, users - 1)

    def check_command(self, command: Sequence[str]) -> None:
        """Drop everything when the answers came from another command."""
        wanted = hashlib.sha256("\0".join(command).encode(errors="surrogatepass")).hexdigest()
        path = self.directory / _COMMAND_FILE
        with self._lock:
            try:
                if path.read_text(encoding="utf-8") == wanted:
                    return
            except (OSError, UnicodeError):
                pass
            self.drop_all()
            with contextlib.suppress(OSError):
                self._write(path, wanted)


@contextlib.contextmanager
def _held(lock: threading.Lock, cancel: threading.Event | None) -> Iterator[None]:
    while not lock.acquire(timeout=0.1):
        if cancel is not None and cancel.is_set():
            raise Cancelled()
    try:
        yield
    finally:
        lock.release()
