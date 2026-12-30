"""Command bridge: reach an external assistant program through a documented JSON contract."""

from __future__ import annotations

from typing import Any

__version__ = "0.1.0"


class Extension:
    id = "command-bridge"
    owner = "command-bridge"
    requires: tuple[str, ...] = ()
    optional: tuple[str, ...] = ()

    def register(self, api: Any) -> None:
        from .contrib import register_service
        from .terminal.contrib import register_terminal
        from .web.contrib import register_web

        register_service(api)
        register_terminal(api)
        register_web(api)


contributor = Extension()
