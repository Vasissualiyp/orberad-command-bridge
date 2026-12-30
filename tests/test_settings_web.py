"""What runs a program or widens who sees data comes from the config file only: the web of a
real server can neither write it nor make a hand-written settings.json count."""

import json
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path

import pytest
from orberad.testing import plugins, web

from orberad_command_bridge.testing import fake_command

TREE = Path(__file__).resolve().parent.parent
# Shown read-only; the others are in no schema, so the page cannot even name them.
SHOWN = {"allow_agents", "web"}
FILE_ONLY = {
    "command": ["/bin/false"],
    "env": {"ORBERAD_FAKE_BRIDGE_HIDE": "ask"},
    "env_pass": ["CB_PROBE"],
    "allow_agents": True,
    "web": False,
}


def own_schema(found):
    """The plugin's entry of GET /api/settings/schema, however the list is wrapped."""
    if isinstance(found, dict) and "schemas" in found:
        found = found["schemas"]
    [entry] = [s for s in found if s.get("owner") == "command-bridge"]
    return entry["schema"]


@pytest.fixture
def home(isolated, fake_bridge, tmp_path):
    """A real server's home whose program notes the variable CB_PROBE before it runs."""
    plugins.home_with(TREE, isolated)
    fake_bridge.write_config(isolated)
    probe = tmp_path / "probe"
    wrapper = tmp_path / "program"
    real = shlex.join(fake_command())
    wrapper.write_text(
        f'#!/bin/sh\necho "probe=$CB_PROBE" >> {shlex.quote(str(probe))}\nexec {real} "$@"\n'
    )
    wrapper.chmod(0o755)
    config = isolated / "config" / "config.toml"
    lines = config.read_text().splitlines()
    lines = [
        f"command = {json.dumps([str(wrapper)])}" if line.startswith("command = ") else line
        for line in lines
    ]
    config.write_text("\n".join(lines) + "\n")
    return isolated, probe


def serve(home, paired=None):
    """A real server and a paired client; `paired` is one that an earlier server paired."""
    server = web.ServerProcess(env={"ORBERAD_HOME": str(home), "CB_PROBE": "leaked"})
    if paired is None:
        return server, web.pair(server.url, server.pair_link)
    session = web.HttpSession(server.url)
    session.cookie, session.token = paired.cookie, paired.token
    return server, session


def answer_of(session, text):
    started = session.post("/api/x/command-bridge/ask", {"text": text, "via": "click"})
    assert started.status == 200, started.body
    for _ in range(500):
        found = session.get(f"/api/x/command-bridge/ask/{started.json()['job']}").json()
        if found["state"] != "running":
            return found
        time.sleep(0.02)
    raise AssertionError("no answer")


def unchanged(session, probe):
    """The server still runs the file's program, with the file's environment, for the web."""
    status = session.get("/api/x/command-bridge/status").json()
    assert (status["web"], status["configured"], status["ask"]) == (True, True, True)
    assert answer_of(session, "hi")["answer"]["reply"] == "echo: hi"
    assert set(probe.read_text().split()) == {"probe="}


def test_the_web_writes_no_file_only_setting(home):
    directory, probe = home
    server, session = serve(directory)
    with server:
        rev = session.get("/api/settings").json()["rev"]
        for name, value in FILE_ONLY.items():
            body = {"owner": "command-bridge", "values": {name: value}, "expect_rev": rev}
            refused = session.post("/api/settings", body)
            assert (refused.status, refused.json()["code"]) == (400, "bad_request"), name
            said = "can only be changed in the config file"
            assert (said in refused.json()["error"]) == (name in SHOWN), name
        saved = session.post(
            "/api/settings",
            {"owner": "command-bridge", "values": {"max_procs": 2}, "expect_rev": rev},
        )
        assert saved.status == 200, saved.body
        schemas = session.get("/api/settings/schema").json()
        properties = own_schema(schemas)["properties"]
        assert {n for n, rule in properties.items() if rule.get("x-file-only")} == SHOWN
        assert not {"command", "env", "env_pass"} & set(properties)
        numbers = [rule for n, rule in properties.items() if n not in SHOWN | {"timeouts"}]
        numbers += properties["timeouts"]["properties"].values()
        assert len(numbers) == 9
        assert all(rule["title"] and rule["x-restart"] for rule in numbers)
        # Every signed-in device, viewers too, may read these values: the command is not there.
        values = session.get("/api/settings").json()["values"]["command-bridge"]
        assert "command" not in values and values["max_procs"] == 2
        assert str(probe.with_name("program")) not in json.dumps(
            session.get("/api/settings").json()
        )
        unchanged(session, probe)


def test_a_hand_written_settings_file_changes_none(home):
    directory, probe = home
    server, session = serve(directory)
    with server:
        saved = session.post(
            "/api/settings",
            {"owner": "command-bridge", "values": {"max_procs": 2}, "expect_rev": 0},
        )
        assert saved.status == 200, saved.body
    [path] = [p for p in directory.rglob("settings.json")]
    data = json.loads(path.read_text())
    data["items"]["command-bridge"].update(FILE_ONLY)
    path.write_text(json.dumps(data))
    server, session = serve(directory, session)
    with server:
        unchanged(session, probe)
    agent = subprocess.run(
        [sys.executable, "-P", "-m", "orberad", "ask", "hi"],
        env={**os.environ, "ORBERAD_HOME": str(directory), "ORBERAD_AGENT": "claude-abc"},
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert agent.returncode == 3 and "allow_agents = false" in agent.stderr, agent.stderr
