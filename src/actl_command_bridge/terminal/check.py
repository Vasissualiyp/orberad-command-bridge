"""Try the program once and say in words what is wrong with it."""

from __future__ import annotations

import contextlib
import os
import shlex

from agentctl_core.kernel import redact, text

from .. import __version__, envelope
from ..client import Client
from ..errors import Error
from ..runner import Process, child_env
from ..running import build_request
from ..settings import BridgeConfig

_NOT_RUN = (126, 127)
_SSH_FAILED = 255
_CONTRACT_HINT = "Print one JSON object on the last line (docs/contract.md section 3)."


def check(
    client: Client,
    cfg: BridgeConfig,
    *,
    ask: bool,
    config_path: str,
    refresh: bool = True,
) -> dict:
    """{"ok", "configured", "problems": [{"id", "text", "fix"}], "program", "contract", "verbs",
    "areas", "targets", "ms"}. `refresh` also updates what the client remembers."""
    found: dict = {
        "ok": False,
        "configured": cfg.configured,
        "problems": [],
        "program": None,
        "contract": "",
        "verbs": [],
        "areas": {},
        "targets": [],
        "ms": None,
    }
    if cfg.problem:
        _problem(found, "config", f"The config section is invalid: {cfg.problem}.", _SHAPE)
    elif not cfg.command:
        fix = f'Add `command = ["your-program"]` under [plugins.command-bridge] in {config_path}.'
        _problem(found, "not_configured", "No assistant program is connected.", fix)
    else:
        described = _describe(found, cfg)
        if described is not None:
            _report(found, client, described, ask=ask, refresh=refresh)
    found["ok"] = all(p["id"] == "no_ask" for p in found["problems"])
    return found


_SHAPE = "Expected: command and env_pass as lists of strings, env as a table of strings."


def _problem(found: dict, ident: str, said: str, fix: str = "") -> None:
    found["problems"].append({"id": ident, "text": said, "fix": fix})


def _describe(found: dict, cfg: BridgeConfig) -> dict | None:
    """Run `describe` itself: the client's errors carry no exit code and no output."""
    limit = cfg.timeouts["describe"]
    process = Process([*cfg.command, "describe"], child_env(os.environ, cfg), timeout=limit)
    output: list[bytes] = []
    try:
        process.start(build_request("describe", {}, limit, os.environ, version=__version__))
        for line in process.lines():
            output.append(line)
        code = process.finish()
    except Error as error:
        _failed_to_run(found, cfg, error)
        return None
    finally:
        process.kill()
    found["ms"] = process.ms
    last = next((line for line in reversed(output) if line.strip()), b"")
    answer = envelope.parse(last)
    program = cfg.command[0]
    if code in _NOT_RUN:
        _not_found(found, program)
    elif code == _SSH_FAILED and os.path.basename(program) == "ssh":
        hint = f"Try the same `{shlex.join(cfg.command)}` by hand."
        _problem(found, "ssh", "ssh could not reach the machine.", hint)
    elif answer is None:
        _garbage(found, b"\n".join(output), process.stderr_tail)
    else:
        try:
            ok = envelope.interpret(answer, code, stderr=process.stderr_tail, argv0=program)
            return envelope.check_describe(ok)
        except Error as error:
            _bad_describe(found, error)
    return None


def _not_found(found: dict, program: str) -> None:
    fix = "Use an absolute path, or add its directory to PATH with `env_pass` or `env`."
    _problem(found, "not_found", f"Could not run {program}.", fix)


def _failed_to_run(found: dict, cfg: BridgeConfig, error: Error) -> None:
    if error.kind == "unavailable":
        _not_found(found, cfg.command[0])
    elif "timed out" in error.message:
        said = f"describe took longer than {cfg.timeouts['describe']:g} s."
        _problem(found, "timeout", said, "describe must answer fast, without the network.")
    else:
        _problem(found, "garbage", f"describe failed: {error.message}.", _CONTRACT_HINT)


def _garbage(found: dict, output: bytes, stderr: str) -> None:
    said = "The program answered something that is not the contract's JSON."
    shown = text.one_line(redact.text(output[:2000].decode(errors="replace")), 200)
    if shown:
        said += f" stdout: {shown}"
    if stderr.strip():
        said += f" stderr: {text.one_line(stderr[-200:], 200)}"
    _problem(found, "garbage", said, _CONTRACT_HINT)


def _bad_describe(found: dict, error: Error) -> None:
    if error.message.startswith("speaks contract"):
        spoken = error.message.split(",")[0].removeprefix("speaks contract ")
        said = f"The program speaks contract {spoken}."
        _problem(found, "version", said, "Update it or agentctl.")
    elif error.message == "describe has no verbs":
        _problem(found, "garbage", "describe answered without `verbs`.", _CONTRACT_HINT)
    else:
        said = f"describe answered an error ({error.kind}): {error.message}"
        _problem(found, "describe_failed", said, "")


def _report(found: dict, client: Client, described: dict, *, ask: bool, refresh: bool) -> None:
    found.update(
        program=described["program"],
        contract=described["contract"],
        verbs=sorted(described["verbs"]),
        areas=described["areas"],
        targets=described["targets"],
    )
    if refresh:
        with contextlib.suppress(Error):
            client.describe(refresh=True)
    if "ask" not in described["verbs"]:
        said = "The program does not offer `ask`: `actl ask` and the web entry stay hidden."
        _problem(found, "no_ask", said)
    elif ask:
        try:
            params = {"text": "ping", "new": True, "source": "cli"}
            client.call("ask", params, context_source="check")
        except Error as error:
            _problem(found, "ask_failed", f"The test message failed ({error.kind}): {error}")
