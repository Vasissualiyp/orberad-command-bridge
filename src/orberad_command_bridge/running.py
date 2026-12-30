"""One call of the program: a free slot, the request line, the answer, the audit line."""

from __future__ import annotations

import contextlib
import secrets
import threading
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from typing import Any

from . import envelope
from .audit import AuditLog
from .errors import Cancelled, Error
from .runner import Process, child_env
from .settings import BridgeConfig, client_info

_SLICE_S = 0.1


class Busy(Error):
    """No process slot became free: nothing was learned about the program."""

    def __init__(self) -> None:
        super().__init__("unavailable", "busy")


def build_request(
    verb: str,
    params: dict,
    limit: float,
    environ: Mapping[str, str],
    *,
    version: str,
    write: bool = False,
) -> dict:
    """The request line's object (contract, section 2)."""
    return {
        "v": 1,
        "verb": verb,
        "id": secrets.token_hex(8),
        "params": params,
        "write": write,
        "deadline_s": limit,
        "client": client_info(environ, version),
    }


class Sessions:
    """The runs of one configuration; at most `max_procs` at once."""

    def __init__(
        self, cfg: BridgeConfig, *, audit: AuditLog, environ: Mapping[str, str], version: str
    ) -> None:
        self.cfg = cfg
        self.audit, self.environ, self.version = audit, environ, version
        self.slots = threading.BoundedSemaphore(cfg.max_procs)

    def limit(self, klass: str, timeout: float | None, preferred: float | None = None) -> float:
        """The call's own time-out, else the class's; `preferred` can only shorten it."""
        limit = self.cfg.timeouts[klass] if timeout is None else min(max(timeout, 1.0), 3600.0)
        return float(min(limit, preferred) if preferred else limit)

    def _take_slot(self, limit: float, cancel: threading.Event | None) -> None:
        waited = 0.0
        while True:
            if cancel is not None and cancel.is_set():
                raise Cancelled()
            step = max(min(_SLICE_S, limit - waited), 0.0)
            if self.slots.acquire(timeout=step):
                return
            waited += step
            if waited >= limit:
                raise Busy()

    @contextlib.contextmanager
    def open(
        self,
        verb: str,
        params: dict,
        *,
        limit: float,
        write: bool = False,
        extra: Mapping[str, Any] | None = None,
        upload: Path | None = None,
        cancel: threading.Event | None = None,
        caller: str = "",
        stale: Callable[[str], bool] | None = None,
    ) -> Iterator[Process]:
        """A started program holding one slot; ended, and audited, when the block ends."""
        self._take_slot(limit, cancel)
        process = None
        outcome = "ok"
        try:
            request = build_request(
                verb, params, limit, self.environ, version=self.version, write=write
            )
            request.update({k: v for k, v in (extra or {}).items() if v is not None})
            argv = [*self.cfg.command, verb]
            env = child_env(self.environ, self.cfg)
            process = Process(argv, env, timeout=limit, cancel=cancel)
            process.start(request, upload)
            yield process
        except Error as error:
            outcome = error.kind
            raise
        except BaseException:
            outcome = "unavailable"  # interrupted, or the consumer closed the stream
            raise
        finally:
            try:
                if process is not None and process.started:
                    process.kill()
                    self.audit.write(
                        verb=verb,
                        caller=caller,
                        ms=process.ms,
                        outcome=outcome,
                        bytes_in=process.bytes_in,
                        bytes_out=process.bytes_out,
                        stale=stale is not None and outcome != "ok" and stale(outcome),
                    )
            finally:
                self.slots.release()

    def conclude(self, process: Process, found: dict | None) -> dict:
        """Wait for the exit; the envelope of a success, Error otherwise."""
        code = process.finish()
        return envelope.interpret(
            found, code, stderr=process.stderr_tail, argv0=self.cfg.command[0]
        )

    def exchange(self, process: Process) -> dict:
        """Read an ordinary answer: the last line that is not empty."""
        last = b""
        for line in process.lines():
            if line.strip():
                last = line
        return self.conclude(process, envelope.parse(last))
