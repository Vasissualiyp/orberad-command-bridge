"""The plugin's configuration, and what the request says about who is calling."""

from __future__ import annotations

import math
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from .verbs import DEFAULT_TIMEOUTS

SECTION = "plugins.command-bridge"
_ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_MAX_ARGS = 32
_MAX_ARG = 1000
_LIMITS = {"max_procs": (4, 16), "max_download_mb": (50, 1024), "max_upload_mb": (50, 1024)}
_TIMEOUT_RANGE = (1.0, 3600.0)


@dataclass(frozen=True)
class BridgeConfig:
    command: tuple[str, ...] = ()
    env: Mapping[str, str] = field(default_factory=dict)
    env_pass: tuple[str, ...] = ()
    allow_agents: bool = False
    web: bool = True
    timeouts: Mapping[str, float] = field(default_factory=lambda: dict(DEFAULT_TIMEOUTS))
    max_procs: int = 4
    max_download_mb: int = 50
    max_upload_mb: int = 50
    problem: str = ""  # why the config section is invalid ("" when fine)

    @property
    def configured(self) -> bool:
        return bool(self.command) and not self.problem


_TITLES = {
    "max_procs": "Programs running at once",
    "max_download_mb": "Largest download (MB)",
    "max_upload_mb": "Largest upload (MB)",
    "describe": "Checking the program (s)",
    "complete": "Completion (s)",
    "read": "Reading (s)",
    "write": "Changing something (s)",
    "ask": "A message (s)",
    "file": "A file (s)",
}


def _number_schema(name: str, kind: str, low: float, high: float, default: float) -> dict[str, Any]:
    """Saved values are read when the process starts: x-restart says so on the page."""
    return {
        "type": kind,
        "title": _TITLES[name],
        "minimum": low,
        "maximum": high,
        "default": default,
        "x-restart": True,
    }


def _file_only(kind: str, title: str, said: str, default: Any) -> dict[str, Any]:
    """Shown on the settings page, changed in the config file only: `load` reads it from there."""
    return {
        "type": kind,
        "title": title,
        "description": said,
        "x-file-only": True,
        "default": default,
    }


# `command`, `env` and `env_pass` are in no schema: every signed-in device, viewers too, can
# read the schema's values, and a command can name a machine or hold a private argument.
SETTINGS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "description": "The program is connected in the config file, section "
    "[plugins.command-bridge]; `orberad command-bridge check` shows it in a terminal.",
    "properties": {
        "allow_agents": _file_only(
            "boolean", "Agents may use it", "Its answers can hold personal data.", False
        ),
        "web": _file_only("boolean", "On the web", "The palette word and the agent action.", True),
        **{
            name: _number_schema(name, "integer", 1, high, default)
            for name, (default, high) in _LIMITS.items()
        },
        "timeouts": {
            "type": "object",
            "title": "Time limits",
            "properties": {
                name: _number_schema(name, "number", *_TIMEOUT_RANGE, int(value))
                for name, value in DEFAULT_TIMEOUTS.items()
            },
        },
    },
}


def load(config: Mapping[str, Any], overlay: Mapping[str, Any] | None = None) -> BridgeConfig:
    """Read the section; never raises.

    What runs a program (command, env, env_pass, allow_agents, web) is taken from the config
    files only. `overlay` (the settings as edited in the web) supplies only the numbers.
    """
    files = _section(config)
    numbers = files if overlay is None else overlay
    command, env, env_pass, problem = _program(files)
    return BridgeConfig(
        command=command,
        env=env,
        env_pass=env_pass,
        allow_agents=files.get("allow_agents", False) is True,
        web=files.get("web", True) is True,
        timeouts=_timeouts(numbers.get("timeouts")),
        problem=problem,
        **{
            name: int(_number(numbers.get(name), default, 1, high))
            for name, (default, high) in _LIMITS.items()
        },
    )


def _section(config: Mapping[str, Any]) -> Mapping[str, Any]:
    if hasattr(config, "section"):
        found: Any = config.section(SECTION)
    else:
        plugins = config.get("plugins")
        found = plugins.get("command-bridge") if isinstance(plugins, Mapping) else None
    return found if isinstance(found, Mapping) else {}


def _program(
    files: Mapping[str, Any],
) -> tuple[tuple[str, ...], dict[str, str], tuple[str, ...], str]:
    command = files.get("command", [])
    env = files.get("env", {})
    env_pass = files.get("env_pass", [])
    problem = ""
    if not (
        isinstance(command, list)
        and len(command) <= _MAX_ARGS
        and all(isinstance(a, str) and 0 < len(a) <= _MAX_ARG and "\0" not in a for a in command)
    ):
        problem = "command must be a list of at most 32 non-empty strings"
    elif not (
        isinstance(env, Mapping)
        and all(_is_name(k) and isinstance(v, str) and "\0" not in v for k, v in env.items())
    ):
        problem = "env must be a table of variable names and strings"
    elif not (isinstance(env_pass, list) and all(_is_name(n) for n in env_pass)):
        problem = "env_pass must be a list of variable names"
    if problem:
        return (), {}, (), problem
    return tuple(command), dict(env), tuple(env_pass), ""


def _is_name(value: Any) -> bool:
    return isinstance(value, str) and _ENV_NAME.fullmatch(value) is not None


def _number(value: Any, default: float, low: float, high: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or math.isnan(value):
        return default
    return min(max(value, low), high)


def _timeouts(given: Any) -> dict[str, float]:
    given = given if isinstance(given, Mapping) else {}
    return {
        name: float(_number(given.get(name), default, *_TIMEOUT_RANGE))
        for name, default in DEFAULT_TIMEOUTS.items()
    }


def client_info(environ: Mapping[str, str], version: str) -> dict[str, str]:
    """The request's `client` object: who calls, and the person's zone and language."""
    return {"name": "orberad", "version": version, "tz": _zone(environ), "lang": _lang(environ)}


def _zone(environ: Mapping[str, str]) -> str:
    named = environ.get("TZ", "").lstrip(":")
    if named:
        return named
    _, found, zone = os.path.realpath("/etc/localtime").partition("zoneinfo/")
    return zone if found and zone else "UTC"


def _lang(environ: Mapping[str, str]) -> str:
    lang = environ.get("LANG", "").split(".")[0].split("@")[0]
    return "en" if lang in ("", "C", "POSIX") else lang.replace("_", "-")
