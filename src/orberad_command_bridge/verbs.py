"""Verb names, their time-out classes and the default cache key."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import Any

from .errors import Error

AREA_VERB_RE = re.compile(r"^([a-z][a-z0-9-]{0,30})\.[a-z][a-z0-9-]{0,30}$")
AREA_RE = re.compile(r"^[a-z][a-z0-9-]{0,30}$")
CONTRACT_VERBS = ("describe", "ask", "complete", "submit", "status")
DEFAULT_TIMEOUTS = {
    "describe": 10.0,
    "complete": 3.0,
    "read": 8.0,
    "write": 20.0,
    "ask": 900.0,
    "file": 60.0,
}


def check_verb(verb: str) -> None:
    """Raise Error("usage") unless the verb is one of the contract's or `<area>.<verb>`."""
    # fullmatch: `$` alone would let a trailing newline through to the command line.
    if not isinstance(verb, str) or not (verb in CONTRACT_VERBS or AREA_VERB_RE.fullmatch(verb)):
        raise Error("usage", "invalid verb")


def area_of(verb: str) -> str:
    """The part before the dot; "" for the contract's own verbs."""
    head, dot, _ = verb.partition(".")
    return head if dot else ""


def timeout_class(verb: str, *, write: bool, file: bool) -> str:
    if verb in ("describe", "complete", "ask"):
        return verb
    if verb in ("submit", "status"):
        return "write"
    if file:
        return "file"
    return "write" if write else "read"


def canonical(params: Mapping[str, Any]) -> str:
    return json.dumps(params, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def default_key(verb: str, params: Mapping[str, Any]) -> str:
    return f"{verb} {canonical(params)}"
