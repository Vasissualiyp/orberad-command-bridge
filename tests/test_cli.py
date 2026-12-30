"""`orberad` as a real process, with the plugin loaded from this tree and the fake program."""

import json
import os
import pty
import subprocess
import sys
from pathlib import Path

import pytest
from orberad.testing import plugins
from orberad.testing.web import PERSON

TREE = Path(__file__).resolve().parent.parent


class Orberad:
    def __init__(self, home):
        self.home = home

    def __call__(self, *args, code=0, stdin=None, **env):
        # PERSON: the tests may run inside an agent, so they stand in for a person.
        done = subprocess.run(
            [sys.executable, "-P", "-c", PERSON, *args],
            input=stdin or "",
            env={**os.environ, **env},
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        assert done.returncode == code, f"{args}: {done.returncode}\n{done.stdout}{done.stderr}"
        return done

    def json(self, *args, **more):
        done = self(*args, "--json", **more)
        return json.loads(done.stdout if done.stdout.strip() else done.stderr)


@pytest.fixture
def orberad(isolated):
    plugins.home_with(TREE, isolated)
    return Orberad(isolated)


@pytest.fixture
def bridge(fake_bridge, orberad):
    fake_bridge.write_config(orberad.home)
    return fake_bridge


def asked(bridge):
    return [c["request"]["params"] for c in bridge.calls() if c["verb"] == "ask"]


def test_ask_and_the_conversation(orberad, bridge):
    assert orberad("ask", "hello", "there").stdout == "echo: hello there\n"
    second = orberad.json("ask", "again")
    assert second["reply"] == "echo: again" and second["conversation"] == "c-1"
    assert asked(bridge)[1]["conversation"] == "c-1"
    assert "conversation" not in asked(bridge)[0] and asked(bridge)[0]["source"] == "cli"
    assert orberad("ask", "/new").stdout == "new conversation\n"
    assert orberad.json("ask", "x")["conversation"] == "c-2"
    assert orberad.json("ask", "--new", "y")["conversation"] == "c-3"
    assert asked(bridge)[-1]["new"] is True and "conversation" not in asked(bridge)[-1]
    assert orberad.json("ask", "z")["conversation"] == "c-3"
    assert "stream" not in bridge.calls()[-1]["request"]  # stdout is not a terminal


def test_text_from_stdin(orberad, bridge):
    assert orberad("ask", stdin="from a pipe\n").stdout == "echo: from a pipe\n"
    assert orberad("ask", "-", stdin="dash\n").stdout == "echo: dash\n"
    assert orberad.json("ask", code=2, stdin="")["code"] == "usage"
    assert orberad.json("ask", code=2, stdin="x" * 20001)["code"] == "usage"
    assert len(asked(bridge)) == 2


def test_an_unknown_agent(orberad, bridge):
    found = orberad.json("ask", "--agent", "box1/claude-000000000000", "why", code=4)
    assert found["code"] == "not_found" and asked(bridge) == []


def test_hand_over_and_status(orberad, bridge):
    assert orberad("ask", "--to", "coder", "fix", "it").stdout == (
        "sent: j-1 to coder; orberad ask --status j-1 to check\n"
    )
    [line] = orberad("ask", "--status").stdout.splitlines()
    assert line.startswith("j-1  running  coder  ") and line.endswith("fix it")
    assert "  done  " in orberad("ask", "--status", "j-1").stdout
    assert orberad.json("ask", "--status", "j-7", code=4)["code"] == "not_found"


def test_an_agent_is_refused_unless_allowed(orberad, bridge):
    refused = orberad.json("ask", "hi", code=3, ORBERAD_AGENT="claude-abc")
    assert refused == {
        "error": "agents may not ask the assistant (allow_agents = false)",
        "code": "inside_agent",
    }
    for args in (("command-bridge", "call", "status"), ("command-bridge", "check", "--ask")):
        orberad(*args, code=3, ORBERAD_AGENT="claude-abc")
    assert bridge.calls() == []
    orberad("command-bridge", "check", ORBERAD_AGENT="claude-abc")
    # completion offers the program's lists, which can hold personal names
    assert (
        orberad("command-bridge", "complete-lines", "/n", ORBERAD_AGENT="claude-abc").stdout == ""
    )
    orberad("command-bridge", "forget", ORBERAD_AGENT="claude-abc")
    config = orberad.home / "config" / "config.toml"
    text = config.read_text().replace(
        "[plugins.command-bridge]\n", "[plugins.command-bridge]\nallow_agents = true\n"
    )
    config.write_text(text)
    assert orberad("ask", "hi", ORBERAD_AGENT="claude-abc").stdout == "echo: hi\n"
    done = orberad("command-bridge", "complete-lines", "/n", ORBERAD_AGENT="claude-abc")
    assert done.stdout.startswith("/new \t/new")


def test_nothing_configured(orberad):
    done = orberad("ask", "hi", code=2)
    assert "No assistant program is connected" in done.stderr
    assert str(orberad.home / "config" / "config.toml") in done.stderr
    assert orberad.json("ask", "hi", code=2)["code"] == "not_configured"
    found = orberad.json("command-bridge", "check", code=1)
    assert found["ok"] is False and found["configured"] is False
    assert [p["id"] for p in found["problems"]] == ["not_configured"]
    assert orberad("ask", "/new").stdout == "new conversation\n"


def test_check(orberad, bridge):
    found = orberad.json("command-bridge", "check", "--ask")
    assert found["ok"] and found["problems"] == [] and found["contract"] == "1.0"
    assert found["verbs"] == ["ask", "complete", "describe", "status", "submit"]
    assert found["program"] == {"name": "fake-bridge", "version": "1"}
    assert asked(bridge)[-1] == {"text": "ping", "new": True, "source": "cli"}
    said = orberad("command-bridge", "check").stdout
    assert "verbs: ask complete describe status submit\n" in said
    assert said.startswith("command: ") and said.endswith("all good\n")


@pytest.mark.parametrize(
    "mode,problem",
    [
        ("garbage", "garbage"),
        ("huge", "garbage"),
        ("hang", "timeout"),
        ("wrong-version", "version"),
        ("exit:127", "not_found"),
        ("fail:forbidden", "describe_failed"),
    ],
)
def test_check_explains(orberad, bridge, mode, problem):
    bridge.mode("describe", mode)
    found = orberad.json("command-bridge", "check", code=1)
    assert [p["id"] for p in found["problems"]] == [problem], found


def test_check_of_a_program_that_is_not_there(orberad):
    config = orberad.home / "config" / "config.toml"
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text('[plugins.command-bridge]\ncommand = ["/no/such/program"]\n')
    found = orberad.json("command-bridge", "check", code=1)
    assert [p["id"] for p in found["problems"]] == ["not_found"]
    config.write_text('[plugins.command-bridge]\ncommand = ["ssh", "box2", "my-assistant"]\n')
    found = orberad.json("command-bridge", "check", code=1, PATH=ssh_that_fails(orberad.home))
    assert [p["id"] for p in found["problems"]] == ["ssh"]
    config.write_text('[plugins.command-bridge]\ncommand = "text"\n')
    found = orberad.json("command-bridge", "check", code=1)
    assert [p["id"] for p in found["problems"]] == ["config"]


def ssh_that_fails(home):
    directory = home / "sshbin"
    directory.mkdir()
    (directory / "ssh").write_text("#!/bin/sh\nexit 255\n")
    (directory / "ssh").chmod(0o755)
    return f"{directory}{os.pathsep}{os.environ['PATH']}"


def test_check_without_ask(orberad, bridge):
    bridge.hide("ask")
    found = orberad.json("command-bridge", "check")
    assert found["ok"] and [p["id"] for p in found["problems"]] == ["no_ask"]
    assert orberad.json("ask", "hi", code=3) == {
        "error": "your assistant does not offer this",
        "code": "unsupported",
    }


def test_a_failing_test_message(orberad, bridge):
    bridge.mode("ask", "fail:upstream")
    found = orberad.json("command-bridge", "check", "--ask", code=1)
    assert [p["id"] for p in found["problems"]] == ["ask_failed"]


def test_raw_calls_and_files(orberad, bridge, tmp_path):
    area = tmp_path / "area"
    area.mkdir()
    (area / "list.json").write_text('{"tasks": [1]}')
    (area / "file.bin").write_bytes(b"\x00payload")
    (area / "upload.json").write_text("{}")
    (area / "_verbs.json").write_text('{"upload": {"input": "bytes"}}')
    bridge.area("tasks", area)
    assert orberad.json("command-bridge", "call", "tasks.list", "{}")["tasks"] == [1]
    target = tmp_path / "out.bin"
    orberad("command-bridge", "call", "tasks.file", "-o", str(target))
    assert target.read_bytes() == b"\x00payload"
    done = orberad("command-bridge", "call", "tasks.file", "-o", "-")
    assert done.stdout == "\x00payload" and '"bytes": 8' in done.stderr
    orberad("command-bridge", "call", "tasks.upload", "--write", "--upload", str(target))
    assert bridge.calls()[-1]["upload_bytes"] == 8
    log = Path(os.environ["ORBERAD_HOME"]) / "state" / "plugins" / "command-bridge" / "audit.jsonl"
    lines = [json.loads(line) for line in log.read_text().splitlines()]
    callers = {(x["verb"], x["caller"]) for x in lines if x["verb"] != "describe"}
    assert callers == {(f"tasks.{name}", "cli") for name in ("list", "file", "upload")}
    assert orberad.json("command-bridge", "call", "tasks.list", "[1]", code=2)["code"] == "usage"
    assert orberad.json("command-bridge", "call", "tasks.none", code=3)["code"] == "unsupported"


def test_forget(orberad, bridge):
    orberad("command-bridge", "call", "tasks.none", code=3)
    orberad("ask", "hello")
    cache = orberad.home / "cache" / "plugins" / "command-bridge"
    assert list(cache.glob("*.json"))
    assert orberad.json("command-bridge", "forget") == {"forgot": True}
    assert list(cache.glob("*.json")) == []
    assert orberad.json("ask", "x")["conversation"] == "c-2"


def doctor_line():
    done = subprocess.run(
        [sys.executable, "-P", "-c", PERSON, "doctor", "--json"],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    checks = json.loads(done.stdout)["checks"]
    return next(c for c in checks if c["id"] == "command-bridge.program")


def test_the_doctor_line(orberad):
    found = doctor_line()
    assert found["status"] == "ok" and "no assistant" in found["detail"]
    config = orberad.home / "config" / "config.toml"
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text('[plugins.command-bridge]\ncommand = ["/no/such/program"]\n')
    found = doctor_line()
    assert found["status"] == "fail" and "/no/such/program" in found["detail"]
    assert "absolute path" in found["fix"]


def test_the_doctor_line_of_a_working_program(orberad, bridge):
    found = doctor_line()
    assert (found["status"], found["detail"]) == ("ok", "fake-bridge 1 answers")


def on_a_terminal(*args):
    """Run orberad with stdin and stdout on a terminal; everything it wrote there."""
    ours, theirs = pty.openpty()
    with subprocess.Popen(
        [sys.executable, "-P", "-c", PERSON, *args],
        stdin=theirs,
        stdout=theirs,
        stderr=theirs,
    ) as process:
        os.close(theirs)
        seen = b""
        while True:
            try:
                part = os.read(ours, 4096)
            except OSError:  # the other end is closed
                break
            if not part:
                break
            seen += part
    os.close(ours)
    assert process.returncode == 0, seen
    return seen.decode().replace("\r\n", "\n")


def test_a_terminal_gets_a_streamed_answer(orberad, bridge):
    assert on_a_terminal("ask", "hello") == "echo: hello\n"
    assert bridge.calls()[-1]["request"]["stream"] is True
    on_a_terminal("ask", "--no-stream", "hello")
    assert "stream" not in bridge.calls()[-1]["request"]


def test_completion_lines(orberad, bridge):
    assert orberad("command-bridge", "complete-lines", "--", "/ne").stdout.startswith("/new \t/new")
    assert orberad("command-bridge", "complete-lines", "--", "--json").stdout == ""
    assert bridge.calls()[-1]["request"]["params"]["text"] == "--json"
    assert "complete-lines" not in orberad("command-bridge", "--help").stdout


def test_plugin_contract():
    """`ask` is a word of its own, which core allows; the helper only knows the id's names."""
    allowed = "command 'ask' must be named 'command-bridge' or 'command-bridge-...'"
    assert [p for p in plugins.contract(TREE) if p != allowed] == []
