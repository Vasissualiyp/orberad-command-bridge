"""One line per run of the program: who, which verb, how long, how it ended. Never its content."""

from __future__ import annotations

import json
import os
from pathlib import Path

from agentctl_core.kernel import text
from agentctl_core.kernel.clock import Clock, iso
from agentctl_core.kernel.store import ensure_dir


class AuditLog:
    def __init__(self, path: Path, *, clock: Clock, max_bytes: int = 1024 * 1024) -> None:
        self.path, self.clock, self.max_bytes = path, clock, max_bytes

    def write(
        self,
        *,
        verb: str,
        caller: str,
        ms: int,
        outcome: str,
        bytes_in: int,
        bytes_out: int,
        stale: bool = False,
    ) -> None:
        """Never raises: a full disk must not fail the call."""
        line = {
            "ts": iso(clock=self.clock),
            "verb": verb,
            "caller": text.one_line(caller, 80),
            "ms": ms,
            "outcome": outcome,
            "in": bytes_in,
            "out": bytes_out,
            "stale": stale,
        }
        try:
            data = (json.dumps(line, ensure_ascii=False) + "\n").encode(errors="replace")
            ensure_dir(self.path.parent)
            self._rotate()
            fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
            try:
                os.write(fd, data)
            finally:
                os.close(fd)
        except (OSError, TypeError, ValueError):
            return

    def _rotate(self) -> None:
        try:
            if self.path.stat().st_size > self.max_bytes:
                os.replace(self.path, self.path.with_name(self.path.name + ".1"))
        except FileNotFoundError:
            return
