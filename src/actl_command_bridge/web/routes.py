"""The handlers behind the sheet. Core has checked session, role and origin before."""

from __future__ import annotations

from typing import Any

from agentctl_core.kernel.errors import NotFound
from agentctl_core.web.http import HttpError, Request

from .. import agentctx, contrib, settings
from ..errors import NOT_CONFIGURED_HINT
from .jobs import JOBS

_TEXT_MAX = 20000


def _bridge(req: Request) -> tuple[Any, settings.BridgeConfig]:
    cfg = settings.load(req.app.config)
    return req.app.services.get("command-bridge.client"), cfg


def status(req: Request) -> dict:
    client, cfg = _bridge(req)
    found = {
        "web": cfg.web,
        "configured": cfg.configured,
        "ok": False,
        "ask": False,
        "submit": False,
        "error": "",
        "hint": "" if cfg.configured else NOT_CONFIGURED_HINT,
    }
    if cfg.web and cfg.configured:
        client.available()  # may run `describe`
        known = client.status()
        verbs = known["verbs"]
        found.update(
            ok=known["ok"],
            ask="ask" in verbs,
            submit="submit" in verbs,
            error=known["error"] or "",
        )
    elif cfg.web:
        found["error"] = cfg.problem
    return found


def _enabled(req: Request) -> tuple[Any, settings.BridgeConfig]:
    client, cfg = _bridge(req)
    if not cfg.web:
        raise HttpError(404, "not_found", "not found")
    return client, cfg


def ask_start(req: Request) -> dict:
    client, cfg = _enabled(req)
    body = req.json if isinstance(req.json, dict) else {}
    text = body.get("text")
    if not isinstance(text, str) or not text.strip() or len(text) > _TEXT_MAX:
        raise HttpError(400, "bad_request", f"text must hold 1 to {_TEXT_MAX} characters")
    text = text.strip()
    if text == "/new":
        contrib.conversations().forget("web")
        return {"job": None, "new": True}
    params: dict = {"text": text, "new": body.get("new") is True, "source": "web"}
    agent = body.get("agent")
    if agent:
        if not isinstance(agent, str):
            raise HttpError(400, "bad_request", "agent must be a ref")
        try:
            view = req.app.backend.agent(agent)
        except NotFound as error:
            raise HttpError(404, "not_found", "no such agent") from error
        params["context"] = [agentctx.agent_context(view)]
    if not cfg.configured:
        said = cfg.problem or NOT_CONFIGURED_HINT
        raise HttpError(409, "not_configured", said, hint=NOT_CONFIGURED_HINT)
    if not client.supports("ask"):
        raise HttpError(501, "unsupported", "your assistant does not offer this")
    return {"job": JOBS.start(client, params, contrib.conversations())}


def ask_get(req: Request) -> dict:
    _enabled(req)
    job = JOBS.get(req.params["job"])
    if job is None:
        raise HttpError(404, "not_found", "no such question")
    found: dict = {"job": job.id, "state": job.state}
    if job.state == "done":
        found["answer"] = job.answer
    elif job.state == "error":
        found["error"] = job.error
    return found
