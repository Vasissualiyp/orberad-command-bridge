"""The routes on a server in this process, with the fake program."""

import json
import time
import tomllib
from types import SimpleNamespace

import pytest
from agentctl_core.kernel.errors import NotFound
from agentctl_core.testing.web import InProcessServer, StubBackend

from actl_command_bridge import contributor
from actl_command_bridge.web import jobs as jobs_module
from actl_command_bridge.web import routes

REF = "box1/claude-0a1b2c3d4e5f"
STATUS = "/api/x/command-bridge/status"
ASK = "/api/x/command-bridge/ask"


class AgentsBackend(StubBackend):
    def agent(self, ref):
        if ref != REF:
            raise NotFound(f"no agent {ref}")
        card = SimpleNamespace(ref=REF, sid="0a1", kind="claude", title="Fix the build")
        return SimpleNamespace(card=card, record=SimpleNamespace(task="", last_output="done"))


@pytest.fixture(autouse=True)
def own_jobs(monkeypatch):
    monkeypatch.setattr(routes, "JOBS", jobs_module.AskJobs())


@pytest.fixture
def serve(isolated):
    servers = []

    def start(config=""):
        servers.append(
            InProcessServer([contributor], AgentsBackend(), settings=tomllib.loads(config))
        )
        return servers[-1]

    yield start
    for server in servers:
        server.stop()


@pytest.fixture
def server(serve, fake_bridge):
    return serve(fake_bridge.config_toml())


def ask(session, **body):
    return session.post(ASK, {"via": "click", **body})


def answered(session, job):
    for _ in range(500):
        found = session.get(f"{ASK}/{job}").json()
        if found["state"] != "running":
            return found
        time.sleep(0.02)
    raise AssertionError("no answer")


def test_status(server):
    assert server.session().get(STATUS).json() == {
        "web": True,
        "configured": True,
        "ok": True,
        "ask": True,
        "submit": True,
        "error": "",
        "hint": "",
    }


def test_ask_and_follow_up(server, fake_bridge):
    session = server.session()
    without = session.post(ASK, {"text": "hi"})
    assert (without.status, without.json()["code"]) == (403, "human_only")
    job = ask(session, text="hi").json()["job"]
    found = answered(session, job)
    assert found["state"] == "done" and found["answer"]["reply"] == "echo: hi"
    assert "v" not in found["answer"] and "ok" not in found["answer"]
    answered(session, ask(session, text="more", via="key").json()["job"])
    assert fake_bridge.calls()[-1]["request"]["params"] == {
        "text": "more",
        "new": False,
        "source": "web",
        "conversation": "c-1",
    }
    assert ask(session, text="/new").json() == {"job": None, "new": True}
    answered(session, ask(session, text="x").json()["job"])
    assert "conversation" not in fake_bridge.calls()[-1]["request"]["params"]


def test_agent_context_reaches_the_program_only(server, fake_bridge):
    session = server.session()
    found = answered(session, ask(session, text="why", agent=REF).json()["job"])
    [context] = fake_bridge.calls()[-1]["request"]["params"]["context"]
    assert context["kind"] == "agent" and "Fix the build" in context["label"] + context["text"]
    assert "context" not in found["answer"] and "Fix the build" not in json.dumps(found)
    unknown = ask(session, text="why", agent="box1/claude-ffffffffffff")
    assert unknown.status == 404


def test_bad_requests(server):
    session = server.session()
    for body in ({}, {"text": ""}, {"text": "  "}, {"text": 5}, {"text": "x" * 20001}):
        assert ask(session, **body).status == 400, body
    assert ask(session, text="x", agent=5).status == 400
    assert session.get(f"{ASK}/0000000000000000").status == 404


def test_the_audit_line_holds_no_text(server, isolated):
    session = server.session()
    answered(session, ask(session, text="secret words").json()["job"])
    logs = [p for p in isolated.rglob("*.jsonl") if "command-bridge.ask" in p.read_text()]
    assert logs and not any("secret words" in p.read_text() for p in isolated.rglob("*.jsonl"))


def test_a_viewer_is_refused(server):
    viewer = server.session(role="viewer")
    assert viewer.get(STATUS).status == 403
    assert ask(viewer, text="hi").status == 403
    assert viewer.get(f"{ASK}/0000000000000000").status == 403


def test_nothing_configured(serve):
    session = serve().session()
    found = session.get(STATUS).json()
    assert (found["web"], found["configured"], found["ask"]) == (True, False, False)
    assert "[plugins.command-bridge] command" in found["hint"]
    refused = ask(session, text="hi")
    assert (refused.status, refused.json()["code"]) == (409, "not_configured")
    assert "command-bridge" in refused.json()["hint"]


def test_a_program_without_ask(serve, fake_bridge):
    fake_bridge.hide("ask")
    session = serve(fake_bridge.config_toml()).session()
    assert session.get(STATUS).json()["ask"] is False
    refused = ask(session, text="hi")
    assert (refused.status, refused.json()["code"]) == (501, "unsupported")


def test_web_off(serve, fake_bridge):
    text = fake_bridge.config_toml().replace(
        "[plugins.command-bridge]\n", "[plugins.command-bridge]\nweb = false\n"
    )
    session = serve(text).session()
    found = session.get(STATUS).json()
    assert (found["web"], found["ask"]) == (False, False)
    assert ask(session, text="hi").status == 404
    assert session.get(f"{ASK}/0000000000000000").status == 404
    assert fake_bridge.calls() == []


def test_the_rate_of_questions(server):
    session = server.session()
    codes = [ask(session, text="/new").status for _ in range(21)]
    assert codes == [200] * 20 + [429]
