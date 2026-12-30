"""One run of the external program: its own process group, bounded output, a deadline."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import selectors
import signal
import subprocess
import threading
import time
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path
from typing import BinaryIO

from agentctl_core.kernel import redact

from .errors import Cancelled, Error
from .settings import BridgeConfig

MAX_STDOUT = 4 * 1024 * 1024
MAX_LINE = 1024 * 1024
MAX_REQUEST = 1024 * 1024
STDERR_KEEP = 64 * 1024
KILL_GRACE_S = 2.0
ENV_ALLOW = (
    "PATH",
    "HOME",
    "USER",
    "LOGNAME",
    "LANG",
    "TZ",
    "TMPDIR",
    "XDG_RUNTIME_DIR",
    "SSH_AUTH_SOCK",
)
DEFAULT_PATH = "/usr/local/bin:/usr/bin:/bin"
_CHUNK = 64 * 1024
_SLICE_S = 0.1
# How long output may still arrive after the program exited, when something else holds the pipe.
_DRAIN_S = 0.5


def child_env(base: Mapping[str, str], cfg: BridgeConfig) -> dict[str, str]:
    """The reduced environment of the program: the allow-list, `env_pass`, then `env`."""
    env = {k: v for k, v in base.items() if k in ENV_ALLOW or k.startswith("LC_")}
    env.update({name: base[name] for name in cfg.env_pass if name in base})
    env.update(cfg.env)
    env.setdefault("PATH", DEFAULT_PATH)
    return env


class Process:
    """start(), then lines() or read_bytes(), then finish(); kill() ends it at any point."""

    def __init__(
        self,
        argv: Sequence[str],
        env: Mapping[str, str],
        *,
        timeout: float,
        cancel: threading.Event | None = None,
    ) -> None:
        self.argv, self.env = list(argv), dict(env)
        self.timeout, self.cancel = timeout, cancel
        self.stderr_tail = ""
        self.bytes_in = self.bytes_out = self.ms = 0
        self.returncode: int | None = None
        self.started = False
        self.closed = False
        self._proc: subprocess.Popen | None = None
        self._buffer = bytearray()
        self._eof = False
        self._start = 0.0
        self._exited_at: float | None = None
        self._errors = bytearray()
        self._errors_lock = threading.Lock()
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []

    def start(self, request: dict, upload: Path | None = None) -> None:
        line = _encode(request)
        size = request.get("bytes", 0) if upload else 0
        source = _open_upload(upload) if upload else None
        self._start = time.monotonic()
        self.started = True
        try:
            self._proc = subprocess.Popen(
                self.argv,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=self.env,
                cwd=self.env.get("HOME") or "/",
                start_new_session=True,
                close_fds=True,
                bufsize=0,
            )
        except (OSError, ValueError) as error:
            if source:
                source.close()
            reason = getattr(error, "strerror", None) or str(error)
            raise Error("unavailable", f"cannot run {self.argv[0]}: {reason}") from error
        self.bytes_in = len(line) + size
        for target, args in ((self._feed, (line, source, size)), (self._collect_stderr, ())):
            thread = threading.Thread(target=target, args=args, daemon=True)
            thread.start()
            self._threads.append(thread)

    def _feed(self, line: bytes, source: BinaryIO | None, size: int) -> None:
        assert self._proc is not None and self._proc.stdin is not None
        pipe = self._proc.stdin
        # The program may exit without reading; that is its answer's business, not an error here.
        with contextlib.suppress(OSError, ValueError):
            try:
                _write_all(pipe.fileno(), line)
                while source and size > 0:
                    chunk = source.read(min(_CHUNK, size))
                    if not chunk:
                        break
                    size -= len(chunk)
                    _write_all(pipe.fileno(), chunk)
            finally:
                if source:
                    source.close()
                pipe.close()

    def _collect_stderr(self) -> None:
        assert self._proc is not None and self._proc.stderr is not None
        pipe = self._proc.stderr
        with selectors.DefaultSelector() as selector, pipe:
            selector.register(pipe, selectors.EVENT_READ)
            while True:
                if not selector.select(_SLICE_S):
                    if self._stop.is_set():
                        return
                    continue
                chunk = os.read(pipe.fileno(), _CHUNK)
                if not chunk:
                    return
                with self._errors_lock:
                    self._errors += chunk
                    del self._errors[:-STDERR_KEEP]

    def lines(self) -> Iterator[bytes]:
        """Each line of stdout without its newline, an unterminated last one included."""
        while True:
            end = self._buffer.find(b"\n")
            if end >= 0:
                line = bytes(self._buffer[:end])
                del self._buffer[: end + 1]
                self._limit(len(line) > MAX_LINE)
                yield line
                continue
            self._limit(len(self._buffer) > MAX_LINE)
            if self._eof:
                break
            self._fill()
            self._limit(self.bytes_out > MAX_STDOUT)
        if self._buffer:
            line = bytes(self._buffer)
            self._buffer.clear()
            yield line

    def read_bytes(self, n: int, sink: BinaryIO) -> str:
        """Copy exactly n bytes of stdout into sink; returns their sha256 in hex."""
        digest = hashlib.sha256()
        while n > 0:
            if not self._buffer:
                if self._eof:
                    raise Error("upstream", "file cut short")
                self._fill()
                continue
            chunk = bytes(self._buffer[:n])
            del self._buffer[:n]
            digest.update(chunk)
            sink.write(chunk)
            n -= len(chunk)
        return digest.hexdigest()

    def at_eof(self) -> bool:
        while not self._buffer and not self._eof:
            self._fill()
        return not self._buffer

    def _limit(self, too_large: bool) -> None:
        if too_large:
            self.kill()
            raise Error("upstream", "answer too large")

    def _check(self) -> None:
        """Raise when cancelled, or past the deadline: also once the program has exited,
        since a child it left behind can hold stdout open and go on writing."""
        if self.cancel is not None and self.cancel.is_set():
            self.kill()
            raise Cancelled()
        assert self._proc is not None
        deadline = self._start + self.timeout
        if self._proc.poll() is not None:
            deadline += _DRAIN_S  # what it wrote before the exit may still be read
        if time.monotonic() > deadline:
            self.kill()
            raise Error("upstream", f"timed out after {self.timeout:g} s")

    def _fill(self) -> None:
        """Read what stdout has, waiting at most one slice."""
        self._check()
        assert self._proc is not None and self._proc.stdout is not None
        pipe = self._proc.stdout
        with selectors.DefaultSelector() as selector:
            selector.register(pipe, selectors.EVENT_READ)
            if selector.select(_SLICE_S):
                chunk = os.read(pipe.fileno(), _CHUNK)
                self._eof = not chunk
                self._buffer += chunk
                self.bytes_out += len(chunk)
                return
        if self._proc.poll() is not None:
            now = time.monotonic()
            self._exited_at = self._exited_at or now
            self._eof = now - self._exited_at > _DRAIN_S

    def finish(self) -> int:
        """Wait for the exit, end what is left of the group, and collect the numbers."""
        assert self._proc is not None
        while self._proc.poll() is None:
            self._check()
            if not self._eof:
                self._fill()  # a program that goes on writing must not block on a full pipe
                self._buffer.clear()
            else:
                with contextlib.suppress(subprocess.TimeoutExpired):
                    self._proc.wait(_SLICE_S / 2)
        self._close()
        assert self.returncode is not None
        return self.returncode

    def kill(self) -> None:
        if self._proc is not None and not self.closed:
            self._close()

    def _close(self) -> None:
        """Contract: the whole group ends, whether the program is still running or not."""
        if self.closed:
            return
        assert self._proc is not None
        self._end_group()
        self.closed = True
        try:
            self.returncode = self._proc.wait(KILL_GRACE_S)
        except subprocess.TimeoutExpired:
            self.returncode = -signal.SIGKILL  # it could not be ended: the call ends anyway
        self.ms = int((time.monotonic() - self._start) * 1000)
        self._stop.set()
        for thread in self._threads:
            thread.join(1.0)
        if self._proc.stdout is not None:
            self._proc.stdout.close()
        with self._errors_lock:
            errors = bytes(self._errors)
        self.stderr_tail = redact.text(errors.decode(errors="replace"))[-2000:]

    def _end_group(self) -> None:
        assert self._proc is not None
        if not self._signal_group(signal.SIGTERM):
            # Gone, or a group this user may not signal (a prefix that changes the user):
            # the program itself at least.
            with contextlib.suppress(OSError):
                self._proc.kill()
            return
        end = time.monotonic() + KILL_GRACE_S
        while time.monotonic() < end:
            self._proc.poll()  # reaps the leader, which would otherwise keep the group alive
            if not self._signal_group(0):
                return
            time.sleep(0.01)
        self._signal_group(signal.SIGKILL)

    def _signal_group(self, number: int) -> bool:
        """Signal the program's group (its id is the program's pid); False when it is gone."""
        assert self._proc is not None
        try:
            os.killpg(self._proc.pid, number)
        except (ProcessLookupError, PermissionError):
            return False
        return True


def _encode(request: dict) -> bytes:
    try:
        line = json.dumps(request, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        data = (line + "\n").encode()
    except (TypeError, ValueError) as error:
        raise Error("usage", "the request is not valid JSON") from error
    if len(data) > MAX_REQUEST:
        raise Error("usage", "request too large")
    return data


def _open_upload(path: Path) -> BinaryIO:
    try:
        return path.open("rb")
    except OSError as error:
        raise Error("usage", f"cannot read the file: {error.strerror}") from error


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        view = view[os.write(fd, view) :]
