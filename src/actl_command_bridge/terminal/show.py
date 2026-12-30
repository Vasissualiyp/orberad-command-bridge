"""Printing answers, streams, jobs and errors. The program never drives the terminal."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Iterator
from typing import Any, TextIO

from agentctl_core.kernel import clock, text

from ..errors import NOT_CONFIGURED_HINT, Error

_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")


def clean(value: Any) -> str:
    """Program text without escape sequences or control characters; newlines and tabs stay."""
    return _CONTROL.sub("", text.strip_ansi(value)) if isinstance(value, str) else ""


def line(value: Any) -> str:
    return " ".join(clean(value).split())


def dim(value: str, colour: bool) -> str:
    return f"\x1b[2m{value}\x1b[0m" if colour else value


def wants_colour(out: TextIO) -> bool:
    return out.isatty() and not os.environ.get("NO_COLOR")


def _dicts(value: Any) -> list[dict]:
    return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


def _actions(answer: dict, colour: bool) -> list[str]:
    out = []
    for action in _dicts(answer.get("actions")):
        ms = action.get("ms")
        took = f" {ms}ms" if isinstance(ms, int) else ""
        out.append(dim(f"{line(action.get('name'))} {line(action.get('status'))}{took}", colour))
    return out


def _after(answer: dict, colour: bool) -> list[str]:
    out = []
    labels = [line(p.get("label") or p.get("id")) for p in _dicts(answer.get("pending"))]
    if labels:
        out.append(dim(f"running in the background: {', '.join(labels)}", colour))
    warnings = answer.get("warnings")
    out += [line(w) for w in warnings if isinstance(w, str)] if isinstance(warnings, list) else []
    stale = answer.get("stale")
    if isinstance(stale, dict):
        out.append(dim(f"out of date since {line(stale.get('since'))}", colour))
    return out


def _reply(answer: dict) -> str:
    if answer.get("accepted") and not answer.get("reply"):
        return "accepted: the answer will arrive in the conversation"
    return clean(answer.get("reply")).rstrip("\n") or "(no reply)"


def print_answer(answer: dict, out: TextIO, *, colour: bool, pager: bool) -> None:
    lines = [*_actions(answer, colour), _reply(answer), *_after(answer, colour)]
    body = "\n".join(lines) + "\n"
    tall = body.count("\n") >= shutil.get_terminal_size().lines - 2
    if pager and tall and shutil.which("less"):
        out.flush()
        subprocess.run(["less", "-RFX"], input=body, text=True, check=False)
    else:
        out.write(body)


def print_stream(
    events: Iterator[dict], out: TextIO, *, colour: bool, err: TextIO | None = None
) -> dict:
    """Progress on one line of stderr, the reply as it comes; returns the envelope."""
    err = err or sys.stderr
    status = False
    written = ""
    answer: dict = {}
    for item in events:
        if "ok" in item:
            answer = item
        elif item.get("event") == "progress":
            width = max(shutil.get_terminal_size().columns - 1, 10)
            err.write("\r" + dim(line(item.get("text"))[:width], colour) + "\x1b[K")
            err.flush()
            status = True
        elif item.get("event") == "delta":
            status = _end_status(err, status)
            piece = clean(item.get("text"))
            out.write(piece)
            out.flush()
            written += piece
    _end_status(err, status)
    rest = [] if written else [_reply(answer)]
    if written and not written.endswith("\n"):
        out.write("\n")
    for row in [*rest, *_actions(answer, colour), *_after(answer, colour)]:
        out.write(row + "\n")
    return answer


def _end_status(err: TextIO, status: bool) -> bool:
    if status:
        err.write("\r\x1b[K")
        err.flush()
    return False


def _age(started: Any, now: float) -> str:
    at = clock.parse(started if isinstance(started, str) else "")
    if not at:
        return "-"
    seconds = max(int(now - at), 0)
    for size, unit in ((86400, "d"), (3600, "h"), (60, "m")):
        if seconds >= size:
            return f"{seconds // size}{unit}"
    return f"{seconds}s"


def print_jobs(answer: dict, out: TextIO, *, now: float) -> None:
    jobs = _dicts(answer.get("jobs"))
    if not jobs:
        out.write("no jobs\n")
    for job in jobs:
        cells = [line(job.get(k)) for k in ("id", "state", "target")]
        cells += [_age(job.get("started"), now), line(job.get("label") or job.get("summary"))]
        out.write("  ".join(cells).rstrip() + "\n")


def explain(error: Error, config_file: str = "") -> str:
    """The error in words for the person at the terminal."""
    if error.kind == "not_configured":
        if error.message != NOT_CONFIGURED_HINT:
            return f"{error.message} (see: actl command-bridge check)"
        where = config_file or "the config file"
        return (
            "No assistant program is connected. Set [plugins.command-bridge] command in "
            f"{where}; see: actl command-bridge check"
        )
    if error.kind == "unsupported":
        return "your assistant does not offer this"
    return clean(error.message)


def print_error(
    error: Error, as_json: bool, err: TextIO | None = None, *, config_file: str = ""
) -> None:
    err = err or sys.stderr
    said = explain(error, config_file)
    if as_json:
        err.write(json.dumps({"error": said, "code": error.kind}, ensure_ascii=False) + "\n")
    else:
        err.write(said + "\n")
