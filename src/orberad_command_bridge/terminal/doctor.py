"""The line of `orberad doctor`: is the connected program in order?"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from ..settings import load
from .check import check

# Doctor gives a check 3 s; the program gets less, so that the answer is ours.
_DESCRIBE_S = 2.0


class ProgramCheck:
    def __init__(self) -> None:
        self.booted: Any = None

    def run(self) -> dict[str, str]:
        booted = self.booted
        cfg = load(booted.config)
        if not cfg.command and not cfg.problem:
            return {"status": "ok", "detail": "no assistant program connected", "fix": ""}
        limit = min(cfg.timeouts["describe"], _DESCRIBE_S)
        cfg = replace(cfg, timeouts={**cfg.timeouts, "describe": limit})
        client = booted.services.require("command-bridge.client")
        config_file = str(booted.paths.config_file)
        found = check(client, cfg, ask=False, config_path=config_file, refresh=False)
        problems = found["problems"]
        if not problems:
            program = found["program"]
            detail = f"{program['name']} {program['version']} answers".strip()
            return {"status": "ok", "detail": detail, "fix": ""}
        status = "ok" if found["ok"] else "fail"
        return {"status": status, "detail": problems[0]["text"], "fix": problems[0]["fix"]}
