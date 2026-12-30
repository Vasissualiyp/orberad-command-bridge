"""Asks of the web run in the background: an answer can take minutes, a request must not."""

from __future__ import annotations

import logging
import secrets
import threading
from dataclasses import dataclass
from typing import Any

from agentctl_core.kernel.clock import Clock, SystemClock
from agentctl_core.web.http import HttpError

from ..client import Client
from ..convstate import Conversations
from ..errors import Error

_LOG = logging.getLogger("actl_command_bridge")


@dataclass
class Job:
    id: str
    state: str  # "running" | "done" | "error"
    started: float
    answer: dict | None = None
    error: dict | None = None


class AskJobs:
    def __init__(
        self,
        *,
        max_running: int = 4,
        keep_s: float = 600.0,
        max_jobs: int = 50,
        clock: Clock | None = None,
    ) -> None:
        self.max_running = max_running
        self.keep_s = keep_s
        self.max_jobs = max_jobs
        self.clock = clock or SystemClock()
        self._jobs: dict[str, Job] = {}
        self._lock = threading.Lock()

    def start(self, client: Client, params: dict, conversations: Conversations) -> str:
        """`params` of the ask without "conversation": the web's last one is added unless
        a new one was wanted."""
        self.prune()
        params = dict(params)
        current = None if params.get("new") else conversations.current("web")
        if current:
            params["conversation"] = current
        with self._lock:
            if sum(job.state == "running" for job in self._jobs.values()) >= self.max_running:
                raise HttpError(429, "busy", "too many questions are waiting for an answer")
            job = Job(secrets.token_hex(8), "running", self.clock.now())
            self._jobs[job.id] = job
        threading.Thread(
            target=self._run, args=(job, client, params, conversations), daemon=True
        ).start()
        return job.id

    def get(self, job_id: str) -> Job | None:
        self.prune()
        with self._lock:
            return self._jobs.get(job_id)

    def prune(self) -> None:
        """Finished jobs go when older than keep_s, and the oldest ones beyond max_jobs."""
        now = self.clock.now()
        with self._lock:
            finished = [job for job in self._jobs.values() if job.state != "running"]
            over = len(self._jobs) - self.max_jobs
            for position, job in enumerate(sorted(finished, key=lambda job: job.started)):
                if position < over or now - job.started > self.keep_s:
                    del self._jobs[job.id]

    def _run(self, job: Job, client: Client, params: dict, conversations: Conversations) -> None:
        try:
            envelope = client.call("ask", params, context_source="web")
            conversation = envelope.get("conversation")
            if isinstance(conversation, str) and conversation:
                conversations.remember("web", conversation)
            job.answer = browser_answer(envelope)
            job.state = "done"
        except Error as error:
            job.error = {"kind": error.kind, "error": error.message}
            job.state = "error"
        except Exception:
            _LOG.exception("an ask of the web failed")
            job.error = {"kind": "upstream", "error": "the question could not be sent"}
            job.state = "error"


def _text(value: Any) -> str:
    return value if isinstance(value, str) else ""


def _dicts(value: Any) -> list[dict]:
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def browser_answer(envelope: dict) -> dict:
    """The answer as the sheet shows it: the contract's fields of it and nothing else, so that
    whatever else the program adds stays on the server."""
    found: dict[str, Any] = {
        "conversation": _text(envelope.get("conversation")),
        "reply": _text(envelope.get("reply")),
        "actions": [
            {
                "name": _text(a.get("name")),
                "status": _text(a.get("status")),
                "ms": a["ms"] if type(a.get("ms")) is int else None,
                "text": _text(a.get("text")),
            }
            for a in _dicts(envelope.get("actions"))
        ],
        "pending": [
            {"id": _text(p.get("id")), "label": _text(p.get("label"))}
            for p in _dicts(envelope.get("pending"))
        ],
        "warnings": [w for w in envelope.get("warnings") or [] if isinstance(w, str)]
        if isinstance(envelope.get("warnings"), list)
        else [],
    }
    stale = envelope.get("stale")
    if isinstance(stale, dict):
        found["stale"] = {"since": _text(stale.get("since")), "error": _text(stale.get("error"))}
    return found


JOBS = AskJobs()
