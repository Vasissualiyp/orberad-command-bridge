"""A stand-in for the person's program: `python fake_program.py <verb>`, request on stdin.

Behaviour comes from ORBERAD_FAKE_BRIDGE_* variables. It runs as a plain script and imports
nothing of the bridge.
"""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import importlib
import json
import os
import signal
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

EXIT = {"usage": 2, "upstream": 3, "not_found": 4, "lock": 5, "forbidden": 6, "unsupported": 7}
WRITE_NAMES = ("add", "edit", "delete", "done", "comment", "set", "upload")
BUILTIN = {"ask": {"stream": True}, "complete": {}, "submit": {}, "status": {}}
COMMANDS = (("new", "start a new conversation"), ("help", "what can be asked"))
TARGETS = [
    {"id": "coder", "label": "a coding agent"},
    {"id": "default", "label": "the assistant itself"},
]


class Refused(Exception):
    def __init__(self, kind: str, message: str) -> None:
        super().__init__(message)
        self.kind = kind


def setting(name: str) -> str:
    """The live file FakeBridge writes wins over the environment."""
    state = os.environ.get("ORBERAD_FAKE_BRIDGE_STATE")
    if state:
        with contextlib.suppress(OSError, ValueError):
            live = json.loads((Path(state) / "live.json").read_text())
            if name in live:
                return live[name]
    return os.environ.get(name, "")


def pairs(name: str) -> dict[str, str]:
    found = (item.partition("=") for item in setting(name).split(",") if item)
    return {key.strip(): value.strip() for key, _, value in found}


def state_dir() -> Path:
    path = Path(os.environ.get("ORBERAD_FAKE_BRIDGE_STATE") or "fake-bridge-state")
    path.mkdir(parents=True, exist_ok=True)
    return path


@contextlib.contextmanager
def stored(name: str, default):
    """Read, change and write one state file, one process at a time."""
    with (state_dir() / "lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        path = state_dir() / name
        data = json.loads(path.read_text()) if path.exists() else default
        yield data
        path.write_text(json.dumps(data))


def next_id(kind: str) -> str:
    with stored("counter.json", {}) as counter:
        counter[kind] = counter.get(kind, 0) + 1
        return f"{kind}-{counter[kind]}"


def emit(obj: dict) -> None:
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


# --- areas ---------------------------------------------------------------------------


def load_module(name: str):
    sys.path += [p for p in setting("PYTHONPATH").split(os.pathsep) if p and p not in sys.path]
    try:
        return importlib.import_module(name)
    except Exception as error:
        raise Refused("upstream", f"cannot import area module {name}: {error}") from error


def directory_verbs(directory: Path) -> dict[str, dict]:
    out = {}
    for path in sorted(directory.glob("*.*")):
        verb = path.stem
        if path.suffix not in (".json", ".bin") or verb.startswith("_"):
            continue
        entry = out.setdefault(verb, {"write": True} if verb in WRITE_NAMES else {})
        if path.suffix == ".bin":
            entry["output"] = "bytes"
    marks = directory / "_verbs.json"
    if marks.exists():
        for verb, entry in json.loads(marks.read_text()).items():
            out[verb] = {**out.get(verb, {}), **entry}
    return out


def area_verbs(target: str) -> dict[str, dict]:
    if os.path.isabs(target):
        return directory_verbs(Path(target))
    return dict(load_module(target).VERBS)


def area_call(target: str, verb: str, request: dict, upload: bytes | None):
    if not os.path.isabs(target):
        return load_module(target).handle(verb, request, upload)
    envelope_file = Path(target) / f"{verb}.json"
    answer = json.loads(envelope_file.read_text()) if envelope_file.exists() else {}
    answer.setdefault("ok", True)
    data = Path(target) / f"{verb}.bin"
    return (answer, data.read_bytes()) if data.exists() else answer


# --- the contract's verbs ------------------------------------------------------------


def describe(contract: str) -> dict:
    hidden = setting("ORBERAD_FAKE_BRIDGE_HIDE").split(",")
    verbs = {k: v for k, v in BUILTIN.items() if k not in hidden}
    areas = pairs("ORBERAD_FAKE_BRIDGE_AREAS")
    for area, target in areas.items():
        verbs.update({f"{area}.{verb}": entry for verb, entry in area_verbs(target).items()})
    commands = [{"name": n, "summary": s, "aliases": [], "args": None} for n, s in COMMANDS]
    return {
        "ok": True,
        "v": 1,
        "contract": contract,
        "program": {"name": "fake-bridge", "version": "1"},
        "verbs": verbs,
        "areas": {area: "1.0" for area in areas},
        "completion": {"commands": commands, "lists": {}},
        "targets": TARGETS,
        "limits": {},
    }


def ask(request: dict) -> dict:
    params = request.get("params") or {}
    conversation = None if params.get("new") else params.get("conversation")
    conversation = conversation or next_id("c")
    turn = next_id("t")
    if params.get("detach"):
        return {"ok": True, "accepted": True, "conversation": conversation, "turn": turn}
    reply = f"echo: {params.get('text', '')}"
    if request.get("stream"):
        third = max(1, -(-len(reply) // 3))
        for start in (0, third, 2 * third):
            end = None if start == 2 * third else start + third
            emit({"event": "delta", "text": reply[start:end]})
    return {
        "ok": True,
        "conversation": conversation,
        "turn": turn,
        "reply": reply,
        "actions": [],
        "pending": [],
        "invalidates": params.get("_invalidates", []),
    }


def complete(request: dict) -> dict:
    params = request.get("params") or {}
    text = params.get("text", "")
    words = text[: params.get("cursor", len(text))].split(" ")
    items = [
        {"insert": f"/{name} ", "label": f"/{name}", "desc": summary}
        for name, summary in COMMANDS
        if f"/{name}".startswith(words[-1])
    ]
    return {"ok": True, "items": items}


def submit(request: dict) -> dict:
    params = request.get("params") or {}
    job = {
        "id": next_id("j"),
        "target": params.get("target") or TARGETS[0]["id"],
        "label": str(params.get("text", ""))[:80],
        "started": datetime.now(UTC).isoformat(),
        "ended": None,
        "exit": None,
        "summary": "",
        "polls": 0,
    }
    with stored("jobs.json", []) as jobs:
        jobs.append(job)
    return {"ok": True, "id": job["id"], "accepted": True}


def status(request: dict) -> dict:
    wanted = (request.get("params") or {}).get("id")
    out = []
    with stored("jobs.json", []) as jobs:
        found = [j for j in jobs if wanted in (None, j["id"])]
        if wanted and not found:
            raise Refused("not_found", f"no job {wanted}")
        for job in reversed(found[-20:]):
            job["polls"] += 1
            shown = {k: v for k, v in job.items() if k != "polls"}
            shown["state"] = "running" if job["polls"] == 1 else "done"
            out.append(shown)
    return {"ok": True, "jobs": out}


def answer_for(verb: str, request: dict, upload: bytes | None, contract: str):
    if verb == "describe":
        return describe(contract)
    hidden = setting("ORBERAD_FAKE_BRIDGE_HIDE").split(",")
    built_in = {"ask": ask, "complete": complete, "submit": submit, "status": status}
    if verb in built_in and verb not in hidden:
        return built_in[verb](request)
    area, _, name = verb.partition(".")
    target = pairs("ORBERAD_FAKE_BRIDGE_AREAS").get(area)
    entry = area_verbs(target).get(name) if target else None
    if entry is None:
        raise Refused("unsupported", f"unknown verb {verb}")
    if entry.get("write") and request.get("write") is not True:
        raise Refused("usage", f"{verb} needs write")
    return area_call(target, name, request, upload)


def respond(verb: str, request: dict, upload: bytes | None, contract: str) -> int:
    try:
        answer = answer_for(verb, request, upload, contract)
    except Exception as error:
        # An area module raises the helpers' FakeError: known by name, not imported here.
        if type(error).__name__ not in ("FakeError", "Refused"):
            raise
        answer = {"ok": False, "kind": error.kind, "error": str(error)}
    data = None
    if isinstance(answer, tuple):
        answer, data = answer
        answer.setdefault("bytes", len(data))
        answer.setdefault("sha256", hashlib.sha256(data).hexdigest())
    answer = {"ok": True, **answer}
    emit(answer)
    if data is not None:
        sys.stdout.buffer.write(data)
        sys.stdout.buffer.flush()
    return 0 if answer.get("ok") else EXIT.get(answer.get("kind"), 1)


# --- modes ---------------------------------------------------------------------------


def hang() -> None:
    while True:
        time.sleep(3600)


def short_bytes() -> int:
    emit({"ok": True, "bytes": 1000, "name": "short.bin"})
    sys.stdout.buffer.write(b"x" * 500)
    return 0


def spawn_child_and_hang() -> None:
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(3600)"])
    temporary = state_dir() / ".child.pid.tmp"
    temporary.write_text(str(child.pid))
    os.replace(temporary, state_dir() / "child.pid")
    hang()


def act(mode: str, verb: str, request: dict, upload: bytes | None) -> int:
    name, _, value = mode.partition(":")
    contract = setting("ORBERAD_FAKE_BRIDGE_CONTRACT") or "1.0"
    if name == "fail":
        emit({"ok": False, "kind": value, "error": f"fake {value}"})
        return EXIT.get(value, 1)
    if name == "exit":
        return int(value)
    if name == "hang":
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        hang()
    if name == "child":
        spawn_child_and_hang()
    if name == "garbage":
        print("this is not the contract")
        return 0
    if name == "huge":
        sys.stdout.write("x" * (8 * 1024 * 1024) + "\n")
        return 0
    if name == "short-bytes":
        return short_bytes()
    if name == "slow":
        time.sleep(float(value))
    if name == "wrong-version":
        contract = "2.0"
    return respond(verb, request, upload, contract)


def main() -> int:
    verb = sys.argv[-1]
    request = json.loads(sys.stdin.buffer.readline() or b"{}")
    upload = None
    if "bytes" in request:
        upload = sys.stdin.buffer.read(request["bytes"])
    log = os.environ.get("ORBERAD_FAKE_BRIDGE_LOG")
    if log:
        line = {
            "verb": verb,
            "request": request,
            "upload_bytes": len(upload or b""),
            "argv_extra": sys.argv[1:-1],
        }
        with open(log, "a", encoding="utf-8") as file:
            file.write(json.dumps(line) + "\n")
    modes = pairs("ORBERAD_FAKE_BRIDGE_MODES")
    return act(modes.get(verb) or modes.get("*") or "ok", verb, request, upload)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except BrokenPipeError:
        sys.exit(1)
