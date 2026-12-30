"""Testing helpers for plugins that use the bridge: a fake program and how to point at it."""

from __future__ import annotations

import importlib.util
import json
import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from orberad_command_bridge.client import Client

FAKE_PROGRAM = Path(__file__).with_name("fake_program.py")

# Short, so that a test of a hanging program does not hang for long.
_TIMEOUTS = {"read": 2, "write": 2, "ask": 5, "describe": 2, "complete": 2, "file": 5}
_LIMITS = ("max_procs", "max_download_mb", "max_upload_mb")


def fake_command() -> list[str]:
    return [sys.executable, str(FAKE_PROGRAM)]


class FakeError(Exception):
    """Raise in an area module's handle() to answer with an error of this kind."""

    def __init__(self, kind: str, message: str = "") -> None:
        super().__init__(message or kind)
        self.kind = kind


class FakeBridge:
    """The fake program with its state under `root`.

    area(), mode(), contract() and hide() also reach a client or a booted server made earlier.
    """

    def __init__(self, root: Path) -> None:
        self.root = Path(root).absolute()
        self.state_dir = self.root / "state"
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.log_path = self.root / "log.jsonl"
        self.command = fake_command()
        self.env: dict[str, str] = {}
        self._areas: dict[str, str] = {}
        self._modes: dict[str, str] = {}
        self._hidden: list[str] = []
        self._contract = ""
        self._paths: list[str] = []
        self._changed()

    def area(self, name: str, target: str | Path) -> None:
        """Serve `<name>.*` from a module (its dotted name) or a directory of JSON files."""
        if isinstance(target, Path) or os.sep in target:
            self._areas[name] = str(Path(target).absolute())
        else:
            self._areas[name] = target
            self._paths += _import_root(target)
        self._changed()

    def mode(self, verb: str, mode: str) -> None:
        self._modes[verb] = mode
        self._changed()

    def contract(self, version: str) -> None:
        self._contract = version
        self._changed()

    def hide(self, *verbs: str) -> None:
        """Leave these built-in verbs out of `describe`."""
        self._hidden = list(verbs)
        self._changed()

    def _changed(self) -> None:
        # Updated in place: a configured client holds this very dict.
        found = [os.path.abspath(p or ".") for p in sys.path]
        paths = dict.fromkeys([*(p for p in found if os.path.exists(p)), *self._paths])
        values = {
            "ORBERAD_FAKE_BRIDGE_AREAS": ",".join(f"{k}={v}" for k, v in self._areas.items()),
            "ORBERAD_FAKE_BRIDGE_MODES": ",".join(f"{k}={v}" for k, v in self._modes.items()),
            "ORBERAD_FAKE_BRIDGE_CONTRACT": self._contract,
            "ORBERAD_FAKE_BRIDGE_HIDE": ",".join(self._hidden),
        }
        fixed = {
            "ORBERAD_FAKE_BRIDGE_STATE": str(self.state_dir),
            "ORBERAD_FAKE_BRIDGE_LOG": str(self.log_path),
            "PYTHONPATH": os.pathsep.join(paths),
        }
        self.env.clear()
        self.env.update(fixed)
        self.env.update({k: v for k, v in values.items() if v})
        # Read by the fake at every call, so that a config written earlier sees the changes.
        live = self.state_dir / "live.json"
        temporary = self.state_dir / ".live.json.tmp"
        temporary.write_text(json.dumps({**values, "PYTHONPATH": fixed["PYTHONPATH"]}))
        os.replace(temporary, live)

    def calls(self) -> list[dict]:
        """Every run of the fake so far: {"verb", "request", "upload_bytes", "argv_extra"}."""
        try:
            lines = self.log_path.read_text(encoding="utf-8").splitlines()
        except FileNotFoundError:
            return []
        return [json.loads(line) for line in lines]

    def config_toml(self) -> str:
        env = ", ".join(f"{k} = {_toml(v)}" for k, v in self.env.items())
        lines = [
            "[plugins.command-bridge]",
            f"command = [{', '.join(_toml(a) for a in self.command)}]",
            f"env = {{{env}}}",
            'env_pass = ["PYTHONPATH"]',
            "[plugins.command-bridge.timeouts]",
            *(f"{name} = {value}" for name, value in _TIMEOUTS.items()),
        ]
        return "\n".join(lines) + "\n"

    def write_config(self, orberad_home: Path) -> Path:
        """Append config_toml() to <home>/config/config.toml."""
        path = Path(orberad_home) / "config" / "config.toml"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as file:
            file.write("\n" + self.config_toml())
        return path

    def client(self, **overrides: Any) -> Client:
        """A configured Client. Overrides: timeouts (merged), clock and the max_* limits."""
        from orberad.kernel.clock import SystemClock

        from orberad_command_bridge.audit import AuditLog
        from orberad_command_bridge.client import Client
        from orberad_command_bridge.settings import DEFAULT_TIMEOUTS, BridgeConfig

        unknown = set(overrides) - {"timeouts", "clock", *_LIMITS}
        if unknown:
            raise TypeError(f"unknown override: {', '.join(sorted(unknown))}")
        clock = overrides.get("clock") or SystemClock()
        client = Client(
            cache_dir=self.root / "cache",
            audit=AuditLog(self.root / "audit.jsonl", clock=clock),
            clock=clock,
        )
        client.configure(
            BridgeConfig(
                command=tuple(self.command),
                env=self.env,
                env_pass=("PYTHONPATH",),
                timeouts={**DEFAULT_TIMEOUTS, **_TIMEOUTS, **overrides.get("timeouts", {})},
                **{name: overrides[name] for name in _LIMITS if name in overrides},
            )
        )
        return client


def _toml(value: str) -> str:
    """A TOML basic string: JSON's escapes are valid in it, DEL must be escaped besides."""
    return json.dumps(value, ensure_ascii=False).replace("\x7f", "\\u007f")


def _import_root(module: str) -> list[str]:
    """The directory the fake needs on its path to import `module`, as this process finds it."""
    try:
        spec = importlib.util.find_spec(module)
    except (ImportError, ValueError):
        return []
    if spec is None or not spec.origin or not os.path.isfile(spec.origin):
        return []
    root = Path(spec.origin).parent
    depth = module.count(".") + (1 if spec.submodule_search_locations is not None else 0)
    for _ in range(depth):
        root = root.parent
    return [str(root)]
