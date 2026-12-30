"""What the interactive prompt offers for the last word typed."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from agentctl_core.kernel import text as texts

from ..client import Client
from ..errors import Error

MAX_CANDIDATES = 200
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")


@dataclass(frozen=True)
class Candidate:
    insert: str  # replaces the whole text before the cursor
    label: str
    desc: str


def _clean(value: Any) -> str:
    """Text of the program on one line, without anything that drives a terminal."""
    return _CONTROL.sub(" ", texts.strip_ansi(value)) if isinstance(value, str) else ""


def rank_match(word, name):
    """0 exact, 1 prefix, 2 word-start prefix, 3 subsequence; None = no match."""
    w, n = word.lower(), name.lower()
    if w == n:
        return 0
    if n.startswith(w):
        return 1
    if any(part.startswith(w) for part in re.split(r"[-_/ .:]", n) if part):
        return 2
    it = iter(n)
    return 3 if all(ch in it for ch in w) else None


def _items(value: Any) -> list:
    return value if isinstance(value, list) else []


def _commands(completion: Mapping) -> list[tuple[str, str]]:
    pool = []
    for c in _items(completion.get("commands")):
        if not (isinstance(c, dict) and isinstance(c.get("name"), str)):
            continue
        pool.append(("/" + c["name"], c.get("summary", "")))
        pool += [
            ("/" + a, f"alias of /{c['name']}")
            for a in _items(c.get("aliases"))
            if isinstance(a, str)
        ]
    return pool


def _list_name(completion: Mapping, before: list[str]) -> str:
    """The list that the command typed (by name or alias) takes its arguments from."""
    typed = before[0][1:]
    for c in _items(completion.get("commands")):
        if isinstance(c, dict) and typed in (c.get("name"), *_items(c.get("aliases"))):
            args = c.get("args")
            if isinstance(args, dict):
                sub = before[1] if len(before) > 1 else ""
                args = args.get(sub, args.get(""))
            return args if isinstance(args, str) else ""
    return ""


def _arguments(completion: Mapping, before: list[str]) -> list[tuple[str, str]]:
    lists = completion.get("lists")
    lists = lists if isinstance(lists, dict) else {}
    pool = []
    for it in _items(lists.get(_list_name(completion, before))):
        if isinstance(it, dict):
            pool.append(
                (it.get("name") or it.get("id") or "", it.get("desc") or it.get("title") or "")
            )
        else:
            pool.append((str(it), ""))
    return pool


def candidates(text: str, completion: Mapping) -> list[Candidate]:
    """Commands for a first word that is empty or starts with "/", otherwise the list the
    command typed names (contract, 8.3)."""
    words = text.split(" ")
    word, before = words[-1], [w for w in words[:-1] if w]
    start = len(text) - len(word)
    pool = []
    if not before and (word == "" or word.startswith("/")):
        pool = _commands(completion)
    elif before and before[0].startswith("/"):
        pool = _arguments(completion, before)
    ranked = []
    for given, desc in pool:
        name = _clean(given)
        r = rank_match(word.lstrip("/"), name.lstrip("/")) if name else None
        if r is not None:
            ranked.append((r, len(name), name, _clean(desc)))
    ranked.sort()
    return [
        Candidate(text[:start] + name + " ", name, desc)
        for _, _, name, desc in ranked[:MAX_CANDIDATES]
    ]


def find(text: str, client: Client) -> list[Candidate]:
    """The candidates from `describe`; only when there are none is the program asked."""
    try:
        described = client.describe()
        found = candidates(text, described["completion"])
        if found or "complete" not in described["verbs"]:
            return found
        answer = client.call("complete", {"text": text, "cursor": len(text)})
    except Error:
        return []
    return [
        Candidate(_clean(i["insert"]), _clean(i.get("label")), _clean(i.get("desc")))
        for i in _items(answer.get("items"))[:MAX_CANDIDATES]
        if isinstance(i, dict) and isinstance(i.get("insert"), str)
    ]


def rows(text: str, client: Client) -> list[str]:
    """One line per candidate for fzf: what to insert, a tab, what to show."""
    return [f"{c.insert}\t{c.label}  \x1b[2m{c.desc}\x1b[0m" for c in find(text, client)]
