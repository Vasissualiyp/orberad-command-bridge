"""The terminal side: `actl ask` and `actl command-bridge`."""

from __future__ import annotations

from ..settings import BridgeConfig

AGENT_REFUSAL = "agents may not ask the assistant (allow_agents = false)"


def agent_refused(cfg: BridgeConfig) -> bool:
    """An assistant's answer can hold personal data: agents need the owner's opt-in."""
    if cfg.allow_agents:
        return False
    from agentctl_core.agents import rails

    return rails.cli_actor().agent is not None
