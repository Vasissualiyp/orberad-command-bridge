import sys
import time

import pytest
from agentctl_core.kernel.clock import FakeClock
from agentctl_core.kernel.store import JsonStore
from agentctl_core.web.http import HttpError

from actl_command_bridge.convstate import Conversations
from actl_command_bridge.web.jobs import AskJobs


@pytest.fixture
def conversations(tmp_path):
    return Conversations(JsonStore(tmp_path / "state" / "conversations.json"))


def finished(jobs, job_id):
    for _ in range(500):
        job = jobs.get(job_id)
        if job.state != "running":
            return job
        time.sleep(0.02)
    raise AssertionError("the job did not finish")


def params(text="hi", new=False):
    return {"text": text, "new": new, "source": "web"}


def sent(bridge):
    return [c["request"]["params"] for c in bridge.calls() if c["verb"] == "ask"]


def test_running_then_done_and_the_conversation(fake_bridge, conversations):
    fake_bridge.mode("ask", "slow:0.3")
    client, jobs = fake_bridge.client(), AskJobs()
    first = jobs.start(client, params(), conversations)
    assert jobs.get(first).state == "running"
    job = finished(jobs, first)
    assert job.state == "done" and job.answer["reply"] == "echo: hi"
    assert set(job.answer) <= {"conversation", "reply", "actions", "pending", "warnings", "stale"}
    assert conversations.current("web") == "c-1" and conversations.current("cli") is None
    finished(jobs, jobs.start(client, params("again"), conversations))
    assert sent(fake_bridge)[-1]["conversation"] == "c-1"
    finished(jobs, jobs.start(client, params("fresh", new=True), conversations))
    assert "conversation" not in sent(fake_bridge)[-1]
    assert conversations.current("web") == "c-2"


def test_an_error_keeps_its_kind(fake_bridge, conversations):
    fake_bridge.mode("ask", "fail:forbidden")
    jobs = AskJobs()
    job = finished(jobs, jobs.start(fake_bridge.client(), params(), conversations))
    assert (job.state, job.error["kind"], job.answer) == ("error", "forbidden", None)


def test_busy(fake_bridge, conversations):
    fake_bridge.mode("ask", "hang")
    jobs = AskJobs(max_running=2)
    client = fake_bridge.client(timeouts={"ask": 1.5})
    ids = [jobs.start(client, params(), conversations) for _ in range(2)]
    with pytest.raises(HttpError) as raised:
        jobs.start(client, params(), conversations)
    assert (raised.value.status, raised.value.code) == (429, "busy")
    assert [finished(jobs, i).error["kind"] for i in ids] == ["upstream", "upstream"]


def test_prune_by_age_and_count(fake_bridge, conversations):
    clock = FakeClock()
    jobs = AskJobs(keep_s=600, max_jobs=2, clock=clock)
    client = fake_bridge.client()
    ids = []
    for _ in range(3):
        ids.append(jobs.start(client, params(), conversations))
        finished(jobs, ids[-1])
        clock.sleep(1)
    assert [jobs.get(i) is not None for i in ids] == [False, True, True]
    clock.sleep(600)
    assert [jobs.get(i) for i in ids] == [None, None, None]


EXTRA = """
import json, sys

json.loads(sys.stdin.readline())
answer = {"ok": True, "v": 1}
if sys.argv[-1] == "describe":
    answer.update(contract="1.0", verbs={"ask": {}})
else:
    answer.update(
        conversation="c-1",
        reply="hello",
        actions=[{"name": "cal.list", "status": "ok", "ms": 5, "raw": "x"}, "odd", {"ms": True}],
        pending=[{"id": "j-1", "label": "later", "path": "/srv/x"}, 7],
        warnings=["slow", {"no": 1}],
        stale={"since": "2030-01-01T00:00:00+00:00", "error": "upstream", "more": 1},
        context=[{"kind": "agent"}],
    )
print(json.dumps(answer))
"""


def test_the_browser_gets_the_contract_fields_only(fake_bridge, conversations, tmp_path):
    script = tmp_path / "program.py"
    script.write_text(EXTRA)
    fake_bridge.command = [sys.executable, str(script)]
    jobs = AskJobs()
    job = finished(jobs, jobs.start(fake_bridge.client(), params(), conversations))
    assert job.answer == {
        "conversation": "c-1",
        "reply": "hello",
        "actions": [
            {"name": "cal.list", "status": "ok", "ms": 5, "text": ""},
            {"name": "", "status": "", "ms": None, "text": ""},
        ],
        "pending": [{"id": "j-1", "label": "later"}],
        "warnings": ["slow"],
        "stale": {"since": "2030-01-01T00:00:00+00:00", "error": "upstream"},
    }
