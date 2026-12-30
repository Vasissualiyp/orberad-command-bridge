import json
import os
import subprocess
import tomllib

import pytest

from orberad_command_bridge.testing import FAKE_PROGRAM, fake_command

MODULE = """
from orberad_command_bridge.testing import FakeError

VERBS = {"list": {"ttl": 5}, "add": {"write": True}}


def handle(verb, request, upload):
    if request["params"].get("kind"):
        raise FakeError(request["params"]["kind"], "refused by the handler")
    return {"tasks": [verb]} if verb == "add" else {"ok": True, "tasks": [verb]}
"""


@pytest.fixture
def bridge(fake_bridge, tmp_path, monkeypatch):
    (tmp_path / "pkg" / "fakes").mkdir(parents=True)
    (tmp_path / "pkg" / "fakes" / "__init__.py").write_text("")
    (tmp_path / "pkg" / "fakes" / "tasks.py").write_text(MODULE)
    directory = tmp_path / "cal"
    directory.mkdir()
    (directory / "list.json").write_text(json.dumps({"events": []}))
    (directory / "add.json").write_text("{}")
    (directory / "file.bin").write_bytes(b"abc")
    (directory / "show.json").write_text("{}")
    (directory / "_verbs.json").write_text(json.dumps({"show": {"ttl": 9}, "gone": {}}))
    monkeypatch.syspath_prepend(str(tmp_path / "pkg"))
    fake_bridge.area("tasks", "fakes.tasks")
    fake_bridge.area("cal", directory)
    return fake_bridge


def run(bridge, verb, params=None, **more):
    request = {"v": 1, "verb": verb, "params": params or {}, "write": False, **more}
    env = {"PATH": "/usr/bin:/bin", **bridge.env}
    done = subprocess.run(
        [*bridge.command, verb],
        input=(json.dumps(request) + "\n").encode(),
        capture_output=True,
        env=env,
        cwd="/",
        timeout=30,
        check=False,
    )
    return done.returncode, done.stdout


def answer(bridge, verb, params=None, **more):
    code, out = run(bridge, verb, params, **more)
    return code, json.loads(out.splitlines()[-1])


def test_command():
    assert fake_command()[1] == str(FAKE_PROGRAM) and os.path.isfile(FAKE_PROGRAM)


def test_describe_lists_modules_and_directories(bridge):
    code, found = answer(bridge, "describe")
    assert code == 0 and found["contract"] == "1.0"
    verbs = found["verbs"]
    assert verbs["ask"] == {"stream": True} and {"complete", "submit", "status"} <= set(verbs)
    assert verbs["tasks.list"] == {"ttl": 5} and verbs["tasks.add"] == {"write": True}
    assert verbs["cal.list"] == {} and verbs["cal.add"] == {"write": True}
    assert verbs["cal.file"] == {"output": "bytes"} and verbs["cal.show"] == {"ttl": 9}
    assert verbs["cal.gone"] == {}
    assert found["areas"] == {"tasks": "1.0", "cal": "1.0"}
    bridge.hide("ask", "submit")
    assert {"ask", "submit"}.isdisjoint(answer(bridge, "describe")[1]["verbs"])
    assert answer(bridge, "ask")[0] == 7
    bridge.contract("1.7")
    assert answer(bridge, "describe")[1]["contract"] == "1.7"


def test_areas_answer(bridge):
    assert answer(bridge, "tasks.list") == (0, {"ok": True, "tasks": ["list"]})
    assert answer(bridge, "cal.list") == (0, {"events": [], "ok": True})
    code, out = run(bridge, "cal.file")
    head, data = out.split(b"\n", 1)
    assert code == 0 and data == b"abc" and json.loads(head)["bytes"] == 3
    assert answer(bridge, "tasks.nothing")[1]["kind"] == "unsupported"
    assert answer(bridge, "nothing")[0] == 7
    assert answer(bridge, "tasks.add")[1]["kind"] == "usage"
    assert answer(bridge, "tasks.add", write=True)[0] == 0


@pytest.mark.parametrize(
    "kind,code",
    [
        ("usage", 2),
        ("upstream", 3),
        ("not_found", 4),
        ("lock", 5),
        ("forbidden", 6),
        ("unsupported", 7),
    ],
)
def test_errors_exit_with_their_code(bridge, kind, code):
    returned, found = answer(bridge, "tasks.list", {"kind": kind})
    assert returned == code
    assert found == {"ok": False, "kind": kind, "error": "refused by the handler"}
    bridge.mode("*", f"fail:{kind}")
    assert answer(bridge, "ask")[0] == code


def test_an_area_that_cannot_be_imported(bridge):
    bridge.area("notes", "no.such.module")
    code, found = answer(bridge, "describe")
    assert code == 3 and "no.such.module" in found["error"]


def test_modes(bridge):
    bridge.mode("ask", "exit:9")
    assert run(bridge, "ask") == (9, b"")
    bridge.mode("ask", "garbage")
    assert run(bridge, "ask")[1] == b"this is not the contract\n"
    bridge.mode("ask", "huge")
    assert len(run(bridge, "ask")[1]) > 8 * 1024 * 1024
    bridge.mode("ask", "short-bytes")
    head, data = run(bridge, "ask")[1].split(b"\n", 1)
    assert json.loads(head)["bytes"] == 2 * len(data)
    bridge.mode("ask", "slow:0.1")
    assert answer(bridge, "ask")[1]["ok"]
    bridge.mode("*", "wrong-version")
    bridge.mode("ask", "ok")
    assert answer(bridge, "describe")[1]["contract"] == "2.0"
    assert answer(bridge, "tasks.list")[1]["ok"]
    for mode in ("hang", "child"):
        bridge.mode("*", mode)
        bridge.mode("ask", mode)
        with pytest.raises(subprocess.TimeoutExpired):
            run_briefly(bridge)


def run_briefly(bridge):
    env = {"PATH": "/usr/bin:/bin", **bridge.env}
    with subprocess.Popen(
        [*bridge.command, "ask"], stdin=subprocess.PIPE, env=env, start_new_session=True
    ) as proc:
        try:
            proc.communicate(b"{}\n", timeout=1.5)
        finally:
            os.killpg(proc.pid, 9)


def test_conversations_and_jobs(bridge):
    first = answer(bridge, "ask", {"text": "hello"})[1]
    assert (first["reply"], first["conversation"]) == ("echo: hello", "c-1")
    assert answer(bridge, "ask", {"conversation": "c-1"})[1]["conversation"] == "c-1"
    assert answer(bridge, "ask", {"conversation": "c-1", "new": True})[1]["conversation"] == "c-2"
    assert answer(bridge, "ask", {"detach": True})[1]["accepted"] is True
    assert answer(bridge, "submit", {"text": "fix it"})[1]["id"] == "j-1"
    assert answer(bridge, "submit", {"text": "more", "target": "default"})[1]["id"] == "j-2"
    jobs = answer(bridge, "status")[1]["jobs"]
    assert [(j["id"], j["state"], j["target"]) for j in jobs] == [
        ("j-2", "running", "default"),
        ("j-1", "running", "coder"),
    ]
    assert answer(bridge, "status", {"id": "j-1"})[1]["jobs"][0]["state"] == "done"
    assert answer(bridge, "status", {"id": "j-9"})[0] == 4
    items = answer(bridge, "complete", {"text": "/ne"})[1]["items"]
    assert [i["insert"] for i in items] == ["/new "]


def test_log(bridge):
    assert bridge.calls() == []
    run(bridge, "ask", {"text": "x", "context": [{"kind": "text", "label": "l", "text": "t"}]})
    [call] = bridge.calls()
    assert call["verb"] == "ask" and call["upload_bytes"] == 0 and call["argv_extra"] == []
    assert call["request"]["params"]["context"][0]["label"] == "l"


def test_the_config_is_toml_and_follows_later_changes(bridge, tmp_path):
    path = bridge.write_config(tmp_path / "home2")
    section = tomllib.loads(path.read_text())["plugins"]["command-bridge"]
    assert section["command"] == bridge.command and section["env"] == bridge.env
    assert section["env_pass"] == ["PYTHONPATH"]
    assert section["timeouts"] == {
        "read": 2,
        "write": 2,
        "ask": 5,
        "describe": 2,
        "complete": 2,
        "file": 5,
    }
    client = bridge.client()
    client.describe()
    bridge.mode("ask", "fail:lock")
    assert answer_with(section["env"], bridge, "ask")[0] == 5
    with pytest.raises(client.Error):
        client.call("ask", {"text": "x"})
    with pytest.raises(TypeError):
        bridge.client(nothing=1)


def answer_with(env, bridge, verb):
    done = subprocess.run(
        [*bridge.command, verb],
        input=b"{}\n",
        capture_output=True,
        env=env,
        timeout=30,
        check=False,
    )
    return done.returncode, done.stdout
