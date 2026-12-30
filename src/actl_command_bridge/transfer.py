"""Files as bytes: a download into a file, and what may be uploaded."""

from __future__ import annotations

import os
import secrets
import stat
from collections.abc import Callable
from pathlib import Path
from typing import BinaryIO

from agentctl_core.kernel import text

from . import envelope
from .errors import Error
from .runner import Process

Conclude = Callable[[Process, "dict | None"], dict]


def upload_size(path: Path, limit: int) -> int:
    try:
        found = path.stat()
    except OSError as error:
        raise Error("usage", f"cannot read the file: {error.strerror}") from error
    if not stat.S_ISREG(found.st_mode):
        raise Error("usage", "not a regular file")
    if found.st_size > limit:
        raise Error("usage", "file too large")
    return found.st_size


def download(process: Process, out: BinaryIO | Path, limit: int, conclude: Conclude) -> dict:
    """Read the envelope on the first line and then its bytes into `out`.

    A path receives the file only when everything about it was right; `conclude(process,
    envelope)` waits for the exit and raises the error of a bad one.
    """
    head = envelope.parse(next(process.lines(), b""))
    if head is None or head.get("ok") is not True:
        return conclude(process, head)  # raises
    size = head.get("bytes")
    if not isinstance(size, int) or isinstance(size, bool) or size < 0:
        raise Error("upstream", "no size")
    if size > limit:
        raise Error("upstream", "file too large")
    if isinstance(head.get("name"), str):
        head["name"] = text.safe_name(head["name"])

    def receive(sink: BinaryIO) -> dict:
        digest = process.read_bytes(size, sink)
        wanted = head.get("sha256")
        if wanted is not None and str(wanted).lower() != digest:
            raise Error("upstream", "checksum mismatch")
        if not process.at_eof():
            raise Error("upstream", "extra output after the file")
        return conclude(process, head)

    try:
        if isinstance(out, (str, os.PathLike)):
            return _into_path(Path(out), receive)
        return receive(out)
    except OSError as error:
        raise Error("upstream", f"cannot write the file: {error.strerror}") from error


def _into_path(target: Path, receive: Callable[[BinaryIO], dict]) -> dict:
    part = target.with_name(f"{target.name[:200]}.part-{secrets.token_hex(4)}")
    fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as sink:
            os.fchmod(sink.fileno(), 0o600)
            answer = receive(sink)
        os.replace(part, target)
    finally:
        part.unlink(missing_ok=True)
    return answer
