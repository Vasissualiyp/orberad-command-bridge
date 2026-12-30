import json
import threading
import time

import pytest
from orberad.kernel.clock import FakeClock

from orberad_command_bridge.audit import AuditLog
from orberad_command_bridge.client import Client
from orberad_command_bridge.errors import Cancelled, Error

HANDLER = """
import time

from orberad_command_bridge.testing import FakeError

VERBS = {
    "list": {"ttl": 60},
    "add": {"write": True},
    "wait": {"stream": True},
}


def handle(verb, request, upload):
    params = request["params"]
    if verb == "wait":
        time.sleep(params.get("s", 30))
        return {"ok": True}
    if params.get("fail"):
        raise FakeError(params["fail"], "told to")
    return {"ok": True, "verb": verb, "n": params.get("n"), "dry_run": request.get("dry_run"),
            "if_rev": request.get("if_rev"), "invalidates": params.get("invalidates", [])}
"""


@pytest.fixture
def bridge(fake_bridge, tmp_path, monkeypatch):
    (tmp_path / "areas").mkdir()
    for name in ("fake_tasks", "fake_cal"):
        (tmp_path / "areas" / f"{name}.py").write_text(HANDLER)
    monkeypatch.syspath_prepend(str(tmp_path / "areas"))
    fake_bridge.area("tasks", "fake_tasks")
    fake_bridge.area("cal", "fake_cal")
    return fake_bridge


@pytest.fixture
def clock():
    return FakeClock()


@pytest.fixture
def client(bridge, clock):
    return bridge.client(clock=clock)


def runs(bridge, verb=None):
    return [c for c in bridge.calls() if c["verb"] != "describe" and verb in (None, c["verb"])]


def refused(kind, fn, *args, **kwargs):
    with pytest.raises(Error) as found:
        fn(*args, **kwargs)
    assert found.value.kind == kind, found.value
    return found.value


def test_not_configured(tmp_path, clock):
    client = Client(cache_dir=tmp_path / "c", audit=AuditLog(tmp_path / "a", clock=clock))
    refused("not_configured", client.call, "ask", {"text": "x"})
    refused("not_configured", client.describe)
    refused("not_configured", next, client.stream("ask"))
    assert client.status()["configured"] is False
    assert not client.available() and not client.supports("ask") and client.cached("") == []
    assert not (tmp_path / "c").exists() and not (tmp_path / "a").exists()
    assert client.Error is Error and client.Cancelled is Cancelled


def test_the_request(bridge, client):
    answer = client.call("tasks.add", {"n": 1}, write=True, dry_run=True, if_rev="3")
    assert answer["dry_run"] is True and answer["if_rev"] == "3"
    request = runs(bridge)[-1]["request"]
    assert request["v"] == 1 and request["write"] is True and request["verb"] == "tasks.add"
    assert len(request["id"]) == 16 and request["deadline_s"] == 2
    assert set(request["client"]) == {"name", "version", "tz", "lang"}
    assert request["client"]["name"] == "orberad" and request["client"]["version"] == "0.1.0"
    assert "stream" not in request and "bytes" not in request
    assert runs(bridge)[-1]["argv_extra"] == []
    client.call("tasks.list")
    assert runs(bridge)[-1]["request"]["params"] == {}
    assert "if_rev" not in runs(bridge)[-1]["request"]


def test_refusals_start_no_process(bridge, client):
    client.describe()
    before = len(bridge.calls())
    refused("unsupported", client.call, "tasks.nothing")
    refused("usage", client.call, "Tasks.list")
    refused("usage", client.call, "tasks.list", [1])
    refused("usage", client.call, "tasks.list", {"x": object()})
    refused("usage", client.call, "tasks.list", {"x": "\udcff"})
    refused("usage", client.call, "tasks.add")
    refused("usage", client.call, "tasks.list", write=True)
    refused("usage", client.call, "ask", write=True)
    refused("usage", client.call, "tasks.list", dry_run=True)
    refused("usage", client.call, "tasks.list", if_rev="1")
    assert len(bridge.calls()) == before


def test_ttl(bridge, client, clock):
    first = client.call("tasks.list", {"n": 1}, ttl=60)
    first["n"] = "changed by the caller"
    assert client.call("tasks.list", {"n": 1}, ttl=60)["n"] == 1
    assert len(runs(bridge)) == 1
    client.call("tasks.list", {"n": 2}, ttl=60)
    client.call("tasks.list", {"n": 1})
    client.call("tasks.list", {"n": 1}, ttl=0)
    assert len(runs(bridge)) == 4
    clock.advance(61)
    client.call("tasks.list", {"n": 1}, ttl=60)
    assert len(runs(bridge)) == 5


def together(count, fn):
    out = []

    def one():
        try:
            out.append(fn())
        except Error as error:
            out.append(error)

    threads = [threading.Thread(target=one) for _ in range(count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(20)
    return out


def test_single_flight(bridge):
    bridge.mode("tasks.list", "slow:0.5")
    client = bridge.client()
    client.describe()
    answers = together(5, lambda: client.call("tasks.list", ttl=60))
    assert [a["ok"] for a in answers] == [True] * 5
    assert len(runs(bridge)) == 1


def test_waiters_share_a_failure(bridge):
    bridge.mode("tasks.list", "slow:30")
    client = bridge.client(timeouts={"read": 1})
    client.describe()
    answers = together(4, lambda: client.call("tasks.list", ttl=60))
    assert [a.kind for a in answers] == ["upstream"] * 4
    log = (bridge.root / "audit.jsonl").read_text()
    assert log.count('"tasks.list"') == 1


def test_stale(bridge, client, clock):
    client.call("tasks.list", {"n": 1}, ttl=60)
    clock.advance(120)
    bridge.mode("tasks.list", "fail:upstream")
    answer = client.call("tasks.list", {"n": 1}, ttl=60)
    assert answer["n"] == 1 and answer["stale"]["error"] == "upstream"
    assert answer["stale"]["since"].startswith("2030-")
    refused("upstream", client.call, "tasks.list", {"n": 1}, ttl=60, stale_max=60)
    refused("upstream", client.call, "tasks.list", {"n": 1})
    for kind in ("not_found", "forbidden", "usage", "unsupported"):
        bridge.mode("tasks.list", f"fail:{kind}")
        refused(kind, client.call, "tasks.list", {"n": 1}, ttl=60)
    bridge.mode("tasks.list", "garbage")
    assert client.call("tasks.list", {"n": 1}, ttl=60)["stale"]["error"] == "upstream"


def test_stale_while_the_program_is_down(bridge, client, clock):
    client.call("tasks.list", {"n": 1}, ttl=3600)
    client.call("tasks.list", {"n": 2}, ttl=60)
    clock.advance(700)
    bridge.mode("*", "exit:3")
    assert "stale" not in client.call("tasks.list", {"n": 1}, ttl=3600)
    assert client.call("tasks.list", {"n": 2}, ttl=60)["stale"]["error"] == "unavailable"
    refused("unavailable", client.call, "tasks.list", {"n": 3}, ttl=60)
    refused("unavailable", client.call, "tasks.list", {"n": 1})
    restarted = bridge.client(clock=clock)
    assert restarted.call("tasks.list", {"n": 2}, ttl=60)["n"] == 2


def cached_keys(client):
    return sorted(key.split(" ")[0] for key, _ in client.cached("") if key != "describe")


def fill(client):
    client.call("tasks.list", ttl=60)
    client.call("cal.list", ttl=60)


def test_a_write_drops_its_area_and_the_named_ones(bridge, client):
    fill(client)
    client.call("tasks.add", write=True)
    assert cached_keys(client) == ["cal.list"]
    fill(client)
    client.call("tasks.add", write=True, invalidate=("cal",))
    assert cached_keys(client) == []
    fill(client)
    client.call("tasks.add", write=True, dry_run=True, invalidate=("cal",))
    client.call("tasks.add", {"invalidates": ["cal"]}, write=True, dry_run=True)
    assert cached_keys(client) == ["cal.list", "tasks.list"]
    refused("upstream", client.call, "tasks.add", {"fail": "upstream"}, write=True)
    assert cached_keys(client) == ["cal.list"]


def test_an_answer_can_invalidate(bridge, client):
    fill(client)
    client.call("ask", {"text": "x", "_invalidates": ["cal", "*", 3]})
    assert cached_keys(client) == ["tasks.list"]
    fill(client)
    client.call("tasks.list", {"invalidates": ["cal"]}, ttl=60)
    assert cached_keys(client) == ["tasks.list", "tasks.list"]
    client.invalidate("tasks")
    assert cached_keys(client) == []
    fill(client)
    client.invalidate()
    assert client.cached("") == []


def test_a_write_during_a_read_wins(bridge):
    bridge.mode("tasks.list", "slow:0.8")
    client = bridge.client()
    client.describe()
    reader = threading.Thread(target=client.call, args=("tasks.list",), kwargs={"ttl": 60})
    reader.start()
    time.sleep(0.3)
    client.call("tasks.add", write=True)
    reader.join(10)
    assert cached_keys(client) == []


def test_a_write_of_another_process_during_a_read_wins(bridge):
    """The web server reads while `orberad command-bridge call --write` runs in a terminal."""
    bridge.mode("tasks.list", "slow:0.8")
    server, terminal = bridge.client(), bridge.client()
    server.describe()
    reader = threading.Thread(target=server.call, args=("tasks.list",), kwargs={"ttl": 60})
    reader.start()
    time.sleep(0.3)
    terminal.call("tasks.add", write=True)
    reader.join(10)
    assert cached_keys(server) == [] and cached_keys(bridge.client()) == []


def test_cached_marks_old_answers(bridge, client, clock):
    client.call("tasks.list", ttl=60)
    [(key, answer)] = client.cached("tasks.")
    assert key == "tasks.list {}" and "stale" not in answer
    clock.advance(61)
    assert client.cached("tasks.")[0][1]["stale"]["error"] == "expired"


def test_another_command_drops_the_cache(bridge, client):
    client.call("tasks.list", ttl=60)
    bridge.command = [*bridge.command, "--other"]
    assert bridge.client().cached("tasks.") == []


def test_garbage(bridge, client):
    client.describe()
    bridge.mode("ask", "garbage")
    error = refused("upstream", client.call, "ask", {"text": "x"})
    assert error.message == "no answer"


def test_wrong_version(bridge, client):
    bridge.contract("2.0")
    for verb in ("ask", "tasks.list", "describe"):
        refused("unavailable", client.call, verb)
    status = client.status()
    assert status["error"].startswith("unavailable: speaks contract 2.0")
    assert status["ok"] is False and status["configured"] and status["checked"]
    assert not client.available() and len(runs(bridge)) == 0


def test_describe_is_remembered(bridge, client, clock):
    assert client.status() == {
        "configured": True,
        "ok": False,
        "areas": {},
        "verbs": [],
        "targets": [],
        "error": "",
        "program": None,
        "checked": None,
    }
    assert bridge.calls() == []
    client.describe()
    client.describe()["verbs"].clear()
    assert client.available("tasks") and not client.available("notes")
    assert client.supports("ask") and not client.supports("tasks.nothing")
    other = bridge.client(clock=clock)
    status = other.status()
    assert status["ok"] and status["areas"] == {"tasks": "1.0", "cal": "1.0"}
    assert "tasks.list" in status["verbs"] and status["targets"][0]["id"] == "coder"
    assert status["program"] == {"name": "fake-bridge", "version": "1"}
    other.describe()
    assert len(bridge.calls()) == 1
    clock.advance(601)
    client.describe()
    assert len(bridge.calls()) == 2
    client.describe(refresh=True)
    assert client.call("describe")["ok"] is True
    assert len(bridge.calls()) == 4


def test_a_failed_describe_is_remembered_for_a_minute(bridge, client, clock):
    bridge.mode("describe", "fail:forbidden")
    refused("unavailable", client.describe)
    refused("unavailable", client.describe)
    assert len(bridge.calls()) == 1
    clock.advance(61)
    bridge.mode("describe", "ok")
    assert client.describe()["ok"]


def test_concurrent_describe_runs_once(bridge):
    bridge.mode("describe", "slow:0.3")
    client = bridge.client()
    assert all(together(5, client.available))
    assert len(bridge.calls()) == 1


def test_busy(bridge):
    client = bridge.client(max_procs=1, timeouts={"read": 1})
    client.describe()
    cancel = threading.Event()
    hanging = threading.Thread(
        target=together,
        args=(1, lambda: client.call("tasks.wait", timeout=30, cancel=cancel)),
    )
    hanging.start()
    time.sleep(0.5)
    started = time.monotonic()
    error = refused("unavailable", client.call, "tasks.list")
    assert error.message == "busy" and 0.9 < time.monotonic() - started < 4
    given_up = threading.Event()
    given_up.set()
    with pytest.raises(Cancelled):
        client.call("tasks.list", cancel=given_up)
    cancel.set()
    hanging.join(10)
    assert client.call("tasks.list")["ok"]


def test_cancel(bridge, client):
    client.describe()
    cancel = threading.Event()
    threading.Timer(0.5, cancel.set).start()
    with pytest.raises(Cancelled):
        client.call("tasks.wait", cancel=cancel, timeout=30)
    assert '"outcome": "unavailable"' in (bridge.root / "audit.jsonl").read_text()


def test_time_outs(bridge, client):
    assert client.call("ask", {"text": "x"})["ok"]
    assert runs(bridge)[-1]["request"]["deadline_s"] == 5
    client.call("tasks.list", timeout=9999)
    assert runs(bridge)[-1]["request"]["deadline_s"] == 3600
    client._memo[1]["limits"]["ask_s"] = 3.0
    client.call("ask", {"text": "x"}, timeout=100)
    assert runs(bridge)[-1]["request"]["deadline_s"] == 3


def test_stream(bridge, client):
    items = list(client.stream("ask", {"text": "a longer message"}))
    assert [i["event"] for i in items[:-1]] == ["delta", "delta", "delta"]
    assert items[-1]["ok"] and "".join(i["text"] for i in items[:-1]) == items[-1]["reply"]
    assert runs(bridge)[-1]["request"]["stream"] is True
    plain = list(client.stream("tasks.list"))
    assert len(plain) == 1 and "stream" not in runs(bridge)[-1]["request"]
    refused("usage", next, client.stream("tasks.add"))
    bridge.mode("ask", "fail:lock")
    refused("lock", list, client.stream("ask", {"text": "x"}))


def test_closing_a_stream_ends_the_program(bridge):
    bridge.mode("tasks.wait", "slow:30")
    client = bridge.client(max_procs=1)
    events = client.stream("ask", {"text": "abc"})
    assert next(events)["event"] == "delta"
    events.close()
    assert client.call("tasks.list", timeout=1)["ok"]
    assert '"outcome": "unavailable"' in (bridge.root / "audit.jsonl").read_text()


def test_audit(bridge, client, clock):
    client.call("ask", {"text": "a private question"}, context_source="planner: refresh")
    client.call("tasks.list", {"n": 1}, ttl=60)
    clock.advance(61)
    bridge.mode("tasks.list", "fail:upstream")
    client.call("tasks.list", {"n": 1}, ttl=60)
    path = bridge.root / "audit.jsonl"
    text = path.read_text()
    assert "private" not in text and "echo" not in text
    lines = [json.loads(line) for line in text.splitlines()]
    assert [(x["verb"], x["outcome"], x["stale"]) for x in lines] == [
        ("describe", "ok", False),
        ("ask", "ok", False),
        ("tasks.list", "ok", False),
        ("tasks.list", "upstream", True),
    ]
    assert lines[1]["caller"] == "planner: refresh" and lines[1]["in"] > 0 and lines[1]["out"] > 0
    assert set(lines[0]) == {"ts", "verb", "caller", "ms", "outcome", "in", "out", "stale"}
    assert path.stat().st_mode & 0o777 == 0o600


def test_audit_rotates_and_never_raises(tmp_path, clock):
    audit = AuditLog(tmp_path / "audit.jsonl", clock=clock, max_bytes=10)
    for _ in range(3):
        audit.write(verb="ask", caller="", ms=1, outcome="ok", bytes_in=1, bytes_out=1)
    assert (tmp_path / "audit.jsonl.1").exists()
    assert len((tmp_path / "audit.jsonl").read_text().splitlines()) == 1
    (tmp_path / "file").write_text("")
    AuditLog(tmp_path / "file" / "a", clock=clock).write(
        verb="ask", caller="", ms=1, outcome="ok", bytes_in=1, bytes_out=1
    )
