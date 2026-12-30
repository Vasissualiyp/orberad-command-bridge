"""Wire the two commands and the doctor line into core."""

from __future__ import annotations

from typing import Any

from agentctl_core.kernel.contrib import CliCommand, DoctorCheck

from .doctor import ProgramCheck

_PACKAGE = "actl_command_bridge.terminal"


def register_terminal(api: Any) -> None:
    # "allow": whether an agent is refused depends on the config, so the command decides.
    api.points.contribute(
        "core.cli",
        CliCommand(
            "ask",
            "Ask the connected assistant program",
            f"{_PACKAGE}.ask_cmd:COMMAND",
            inside_agent="allow",
        ),
    )
    api.points.contribute(
        "core.cli",
        CliCommand(
            "command-bridge",
            "Check and use the connection to the assistant program",
            f"{_PACKAGE}.admin_cmd:COMMAND",
            inside_agent="allow",
        ),
    )
    program = ProgramCheck()
    api.points.contribute("core.doctor_checks", DoctorCheck("command-bridge.program", program.run))
    api.on_ready(lambda booted: setattr(program, "booted", booted))
