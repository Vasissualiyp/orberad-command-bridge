"""Wire the routes and the page's script into core."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from agentctl_core.kernel.contrib import AssetBundle, Policy, Route
from agentctl_core.kernel.lazy import lazy

STATIC = Path(__file__).resolve().parent.parent / "static"
_ROUTES = "actl_command_bridge.web.routes"
_BASE = "/api/x/command-bridge"


def register_web(api: Any) -> None:
    routes = (
        Route("GET", f"{_BASE}/status", lazy(f"{_ROUTES}:status"), Policy(role="owner")),
        Route(
            "POST",
            f"{_BASE}/ask",
            lazy(f"{_ROUTES}:ask_start"),
            Policy(
                role="owner",
                human=True,
                rate="command-bridge",
                audit="command-bridge.ask",
                max_body=65536,
                audit_text=False,  # the log never holds what was asked
            ),
        ),
        Route(
            "GET",
            f"{_BASE}/ask/{{job}}",
            lazy(f"{_ROUTES}:ask_get"),
            Policy(role="owner", rate="command-bridge-poll", own_rate=True),
        ),
    )
    for route in routes:
        api.points.contribute("core.routes", route)
    api.points.contribute(
        "core.assets",
        AssetBundle(
            "command-bridge",
            str(STATIC),
            entries=("index.js",),
            surface="app",
            css=("sheet.css",),
        ),
    )
