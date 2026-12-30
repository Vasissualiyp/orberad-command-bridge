"""Reading what the program printed: envelopes, events and the `describe` answer."""

from __future__ import annotations

import itertools
import json
import math
import os
import re
from typing import Any

from orberad.kernel import text

from .errors import EXIT_KIND, PROGRAM_KINDS, Error
from .verbs import AREA_RE, CONTRACT_VERBS, check_verb

_CONTRACT = re.compile(r"1\.\d+")
_VERB_KEYS = frozenset({"write", "stream", "output", "input", "ttl", "summary"})
_FLAG = re.compile(r"[a-z_]{1,40}")
_MAX_FLAGS = 16


def parse_object(line: bytes) -> dict | None:
    """The line as a JSON object, else None."""
    try:
        found = json.loads(line)
    except (ValueError, RecursionError):
        return None
    return found if isinstance(found, dict) else None


def parse(line: bytes) -> dict | None:
    """The line as an answer envelope (a JSON object with "ok"), else None."""
    found = parse_object(line)
    return found if found is not None and "ok" in found else None


def is_event(obj: dict | None) -> bool:
    return isinstance(obj, dict) and "event" in obj and "ok" not in obj


def interpret(envelope: dict | None, returncode: int, *, stderr: str, argv0: str) -> dict:
    """The envelope of a successful call; Error otherwise (contract, section 4)."""
    by_exit = EXIT_KIND.get(returncode, "upstream")
    if envelope is None:
        ssh_down = returncode == 255 and os.path.basename(argv0) == "ssh"
        kind = "unavailable" if returncode in (126, 127) or ssh_down else by_exit
        lines = [line for line in stderr.splitlines() if line.strip()]
        raise Error(kind, lines[-1] if lines else "no answer")
    if envelope.get("ok") is True:
        if returncode == 0:
            return envelope
        raise Error(by_exit, f"the program exited with code {returncode}")
    kind = envelope.get("kind")
    message = envelope.get("error")
    revision = envelope.get("current_rev")
    retry = envelope.get("retry_after")
    raise Error(
        kind if isinstance(kind, str) and kind in PROGRAM_KINDS else by_exit,
        message if isinstance(message, str) else "",
        current_rev=revision if isinstance(revision, str) else None,
        retry_after=retry if isinstance(retry, int) and not isinstance(retry, bool) else None,
    )


def check_describe(answer: dict) -> dict:
    """The `describe` answer in a fixed shape; Error("unavailable") when it cannot be used."""
    contract = answer.get("contract")
    if type(contract) is int and contract == 1:
        contract = "1.0"
    if not (isinstance(contract, str) and _CONTRACT.fullmatch(contract)):
        spoken = text.one_line(answer.get("contract"), 20) or "unknown"
        raise Error("unavailable", f"speaks contract {spoken}, this Orberad speaks 1")
    verbs = answer.get("verbs")
    if not isinstance(verbs, dict):
        raise Error("unavailable", "describe has no verbs")
    completion = answer.get("completion")
    limits = answer.get("limits")
    program = answer.get("program")
    program = program if isinstance(program, dict) else {}
    return {
        "ok": True,
        "v": 1,
        "contract": contract,
        "program": {key: _string(program.get(key)) for key in ("name", "version")},
        "verbs": _verbs(verbs),
        "areas": _areas(answer.get("areas")),
        "completion": completion
        if isinstance(completion, dict) and _flat(completion)
        else {"commands": [], "lists": {}},
        "targets": _targets(answer.get("targets")),
        "limits": {"ask_s": _seconds(limits.get("ask_s") if isinstance(limits, dict) else None)},
    }


def _flat(value: Any, levels: int = 8) -> bool:
    """Whether nothing is nested deeper than that: every answer of `describe` is copied, and a
    copy of something very deep fails."""
    if not isinstance(value, (dict, list)):
        return True
    inner = value.values() if isinstance(value, dict) else value
    return levels > 0 and all(_flat(item, levels - 1) for item in inner)


def _string(value: Any) -> str:
    return text.one_line(value, 100) if isinstance(value, str) else ""


def _seconds(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) and value >= 0 else None


def _verbs(given: dict) -> dict[str, dict]:
    out = {}
    for verb, entry in {"describe": {}, **given}.items():
        try:
            check_verb(verb)
        except Error:
            continue
        out[verb] = _verb(verb, entry if isinstance(entry, dict) else {})
    return out


def _flags(entry: dict) -> dict[str, bool]:
    """The verb's other switches (contract 8.1): what an area says about its own verbs."""
    found = (
        (key, value)
        for key, value in entry.items()
        if key not in _VERB_KEYS and type(value) is bool and _FLAG.fullmatch(key)
    )
    return dict(itertools.islice(found, _MAX_FLAGS))


def _verb(verb: str, entry: dict) -> dict:
    return {
        **_flags(entry),
        # The contract's own verbs are never writes.
        "write": entry.get("write") is True and verb not in CONTRACT_VERBS,
        "stream": entry.get("stream") is True,
        "output": "bytes" if entry.get("output") == "bytes" else None,
        "input": "bytes" if entry.get("input") == "bytes" else None,
        "ttl": _seconds(entry.get("ttl")),
        "summary": text.one_line(entry.get("summary"), 120)
        if isinstance(entry.get("summary"), str)
        else "",
    }


def _areas(given: Any) -> dict[str, str]:
    if not isinstance(given, dict):
        return {}
    return {k: v for k, v in given.items() if AREA_RE.fullmatch(k) and isinstance(v, str)}


def _targets(given: Any) -> list[dict[str, str]]:
    if not isinstance(given, list):
        return []
    return [
        {"id": t["id"], "label": t["label"]}
        for t in given
        if isinstance(t, dict) and isinstance(t.get("id"), str) and isinstance(t.get("label"), str)
    ]
