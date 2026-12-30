"""One agent as a context item for the program, and the short line a person sees of it."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from agentctl_core.kernel import redact, text

CONTEXT_MAX = 4000


def _field(source: Any, name: str) -> str:
    found = source.get(name) if isinstance(source, Mapping) else getattr(source, name, None)
    return "" if found is None else str(found)


def _clean(source: Any, name: str, limit: int = 300) -> str:
    """The field as one redacted line. Redacted first: a cut must not hide half a secret."""
    return text.one_line(redact.text(_field(source, name)), limit)


def agent_context(view: Any) -> dict:
    """{"kind": "agent", "label", "text"} from an AgentView (card and record)."""
    card, record = view.card, view.record
    ref = _clean(card, "ref")
    detail = ", ".join(
        part
        for part in (
            f"sid {_clean(card, 'sid')}" if _field(card, "sid") else "",
            _clean(card, "kind"),
        )
        if part
    )
    word, since = _clean(card, "word"), _clean(card, "state_since")
    task = _clean(record, "task")
    title = _clean(card, "title")
    output = redact.text(_field(record, "last_output")).strip()[-400:]
    lines = (
        ("agent", f"{ref} ({detail})" if ref and detail else ref),
        ("state", f"{word} since {since}" if word and since else word),
        ("place", _clean(card, "place")),
        ("title", title if title != task else ""),
        ("task", task),
        ("attention", _clean(card, "attention")),
        ("last prompt", _clean(record, "last_prompt")),
        ("last output", output),
    )
    body = "\n".join(f"{name}: {value}" for name, value in lines if value)
    return {"kind": "agent", "label": ref, "text": text.cap(body, CONTEXT_MAX)[0]}


def agent_header(view: Any) -> str:
    """ "<sid> <host> <place> <word>"."""
    parts = (_clean(view.card, name, 100) for name in ("sid", "host", "place", "word"))
    return text.strip_ansi(" ".join(part for part in parts if part))
