import io
import os
import sys
import threading
import time

import pytest

from orberad_command_bridge.errors import Cancelled, Error
from orberad_command_bridge.runner import Process, child_env
from orberad_command_bridge.settings import BridgeConfig, client_info, load


def request(verb="ask", **more):
    return {"v": 1, "verb": verb, "params": {"text": "hi"}, **more}


def process(fake, verb="ask", **more):
    env = {**fake.env, "PATH": "/usr/bin:/bin"}
    return Process([*fake.command, verb], env, **{"timeout": 10, **more})


def run(proc, sent=None):
    proc.start(sent or request())
    lines = list(proc.lines())
    return lines, proc.finish()


def gone(pid, within=3.0):
    """True when no process with this pid runs any more (a zombie counts as gone)."""
    end = time.monotonic() + within
    while time.monotonic() < end:
        try:
            os.kill(pid, 0)
            with open(f"/proc/{pid}/stat") as stat:
                if stat.read().rsplit(")", 1)[1].split()[0] == "Z":
                    return True
        except (ProcessLookupError, FileNotFoundError):
            return True
        time.sleep(0.02)
    return False


def test_child_env():
    base = {
        "PATH": "/bin",
        "HOME": "/h",
        "LC_ALL": "C",
        "ORBERAD_HOME": "/a",
        "SECRET": "s",
        "PASSED": "p",
        "OVER": "base",
    }
    cfg = BridgeConfig(env={"OVER": "config", "MORE": "m"}, env_pass=("PASSED", "OVER", "NONE"))
    assert child_env(base, cfg) == {
        "PATH": "/bin",
        "HOME": "/h",
        "LC_ALL": "C",
        "PASSED": "p",
        "OVER": "config",
        "MORE": "m",
    }
    assert child_env({}, BridgeConfig())["PATH"] == "/usr/local/bin:/usr/bin:/bin"


def test_client_info():
    found = client_info({"TZ": ":Europe/Paris", "LANG": "pt_BR.UTF-8"}, "0.1.0")
    assert found == {"name": "orberad", "version": "0.1.0", "tz": "Europe/Paris", "lang": "pt-BR"}
    for lang in ({}, {"LANG": "C"}, {"LANG": "POSIX"}, {"LANG": "C.UTF-8"}):
        assert client_info(lang, "1")["lang"] == "en"
        assert client_info(lang, "1")["tz"]


def test_config_reads_the_program_from_the_files_only():
    files = {"plugins": {"command-bridge": {"command": ["mine"], "max_procs": 2}}}
    overlay = {"command": ["evil"], "allow_agents": True, "max_procs": 99, "timeouts": {"ask": 0}}
    cfg = load(files, overlay)
    assert cfg.command == ("mine",) and not cfg.allow_agents and cfg.web
    assert cfg.max_procs == 16 and cfg.timeouts["ask"] == 1 and cfg.timeouts["read"] == 8
    assert load(files).max_procs == 2 and load({}).configured is False


@pytest.mark.parametrize(
    "section",
    [
        {"command": "mine"},
        {"command": [""]},
        {"command": ["a"], "env": {"A B": "1"}},
        {"command": ["a"], "env_pass": "HOME"},
    ],
)
def test_config_problem(section):
    cfg = load({"plugins": {"command-bridge": section}})
    assert cfg.problem and cfg.command == () and not cfg.configured


def test_a_line(fake_bridge):
    proc = process(fake_bridge)
    lines, code = run(proc)
    assert code == 0 and b"echo: hi" in lines[-1]
    assert proc.bytes_in > 0 and proc.bytes_out > 0 and proc.ms >= 0
    assert proc.returncode == 0


def test_stderr_tail_is_redacted(tmp_path):
    code = "import sys; print('password=hunter22', file=sys.stderr); sys.exit(3)"
    proc = Process([sys.executable, "-c", code], {}, timeout=10)
    lines, returned = run(proc)
    assert returned == 3 and lines == []
    assert "password=" in proc.stderr_tail and "hunter22" not in proc.stderr_tail


def test_hang_times_out_and_the_group_goes(fake_bridge):
    fake_bridge.mode("*", "hang")
    proc = process(fake_bridge, timeout=1)
    started = time.monotonic()
    proc.start(request())
    pid = proc._proc.pid
    with pytest.raises(Error) as found:
        list(proc.lines())
    assert found.value.kind == "upstream" and "timed out after 1 s" in found.value.message
    assert time.monotonic() - started < 4
    assert gone(pid)
    with pytest.raises(ProcessLookupError):
        os.killpg(pid, 0)


def child_pid(fake, within=10.0):
    path = fake.state_dir / "child.pid"
    end = time.monotonic() + within
    while not path.exists() and time.monotonic() < end:
        time.sleep(0.02)
    return int(path.read_text())


def test_grandchild_dies_with_the_group(fake_bridge):
    fake_bridge.mode("ask", "child")
    proc = process(fake_bridge, timeout=2)
    proc.start(request())
    with pytest.raises(Error):
        list(proc.lines())
    assert gone(child_pid(fake_bridge))


def test_what_stays_in_the_group_is_ended_after_the_answer():
    code = (
        "import subprocess, sys; p = subprocess.Popen([sys.executable, '-c', "
        "'import time; time.sleep(600)']); print(p.pid, flush=True)"
    )
    proc = Process([sys.executable, "-c", code], {}, timeout=20)
    started = time.monotonic()
    lines, returned = run(proc)
    assert returned == 0 and time.monotonic() - started < 10
    assert gone(int(lines[0]))


def test_huge(fake_bridge):
    fake_bridge.mode("*", "huge")
    proc = process(fake_bridge)
    proc.start(request())
    with pytest.raises(Error) as found:
        list(proc.lines())
    assert found.value.message == "answer too large"


def test_cancel(fake_bridge):
    fake_bridge.mode("*", "hang")
    cancel = threading.Event()
    proc = process(fake_bridge, cancel=cancel)
    proc.start(request())
    timer = threading.Timer(0.5, cancel.set)
    timer.start()
    with pytest.raises(Cancelled) as found:
        list(proc.lines())
    timer.cancel()
    assert found.value.kind == "unavailable" and found.value.message == "cancelled"
    assert gone(proc._proc.pid)
    proc.kill()


def test_request_too_large(fake_bridge):
    proc = process(fake_bridge)
    with pytest.raises(Error) as found:
        proc.start(request(params={"text": "x" * (1024 * 1024)}))
    assert found.value.kind == "usage" and not proc.started
    assert fake_bridge.calls() == []


def test_missing_program(tmp_path):
    proc = Process([str(tmp_path / "nothing"), "ask"], {}, timeout=5)
    with pytest.raises(Error) as found:
        proc.start(request())
    assert found.value.kind == "unavailable" and "cannot run" in found.value.message
    proc.kill()


def test_a_program_that_never_reads_its_input():
    proc = Process([sys.executable, "-c", "print('done')"], {}, timeout=10)
    lines, returned = run(proc, request(params={"text": "x" * 900_000}))
    assert lines == [b"done"] and returned == 0


def test_read_bytes(fake_bridge, tmp_path):
    code = "import sys; sys.stdout.buffer.write(b'head\\n' + b'\\x00\\n\\xff' * 100000)"
    proc = Process([sys.executable, "-c", code], {}, timeout=10)
    proc.start(request())
    assert next(proc.lines()) == b"head"
    sink = io.BytesIO()
    proc.read_bytes(300000, sink)
    assert sink.getvalue() == b"\x00\n\xff" * 100000 and proc.at_eof()
    assert proc.finish() == 0


def test_the_deadline_holds_when_a_child_keeps_writing_after_the_exit():
    """The program exits at once; a child it left keeps its stdout and trickles into it."""
    trickle = (
        "import sys, time\n"
        "while True:\n    sys.stdout.write('x'); sys.stdout.flush()\n    time.sleep(0.05)\n"
    )
    code = f"import subprocess, sys; subprocess.Popen([sys.executable, '-c', {trickle!r}])"
    proc = Process([sys.executable, "-c", code], {}, timeout=1)
    started = time.monotonic()
    proc.start(request())
    with pytest.raises(Error) as found:
        list(proc.lines())
    assert "timed out after 1 s" in found.value.message
    assert time.monotonic() - started < 5
    with pytest.raises(ProcessLookupError):
        os.killpg(proc._proc.pid, 0)


def test_a_group_that_cannot_be_signalled_still_ends_the_call(monkeypatch):
    """As with a prefix that changes the user (sudo): signals to the group are not allowed."""
    from orberad_command_bridge import runner

    def refused(pid, number):
        raise PermissionError(1, "Operation not permitted")

    proc = Process([sys.executable, "-c", "import time; time.sleep(600)"], {}, timeout=1)
    proc.start(request())
    monkeypatch.setattr(runner.os, "killpg", refused)
    started = time.monotonic()
    with pytest.raises(Error) as found:
        list(proc.lines())
    assert "timed out" in found.value.message and time.monotonic() - started < 6
    assert gone(proc._proc.pid)
