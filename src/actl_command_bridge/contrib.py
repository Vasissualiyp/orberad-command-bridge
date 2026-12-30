"""Wire the service, its settings and its rate limits into core."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from agentctl_core.kernel.contrib import RateCategory, SettingsSchema

from .audit import AuditLog
from .client import Client
from .convstate import Conversations
from .settings import SETTINGS_SCHEMA, load

SERVICE = "command-bridge.client"
SERVICE_VERSION = "1.0"

_conversations: Conversations | None = None
_audit_path: Path | None = None


def conversations() -> Conversations:
    if _conversations is None:
        raise RuntimeError("command-bridge is not registered")
    return _conversations


def audit_path() -> Path:
    if _audit_path is None:
        raise RuntimeError("command-bridge is not registered")
    return _audit_path


def register_service(api: Any) -> Client:
    # Module state, because command and route handlers see the booted app, not this api.
    global _conversations, _audit_path
    store = api.store("conversations")
    _conversations, _audit_path = Conversations(store), store.path.with_name("audit.jsonl")
    client = Client(
        cache_dir=api.paths.cache_dir / "plugins" / "command-bridge",
        audit=AuditLog(audit_path(), clock=api.clock),
        clock=api.clock,
    )
    api.services.provide(SERVICE, client, version=SERVICE_VERSION)
    api.points.contribute(
        "core.settings", SettingsSchema("command-bridge", "server", SETTINGS_SCHEMA)
    )
    api.points.contribute("core.rate_limits", RateCategory("command-bridge", 20))
    api.points.contribute("core.rate_limits", RateCategory("command-bridge-poll", 240))
    api.on_ready(lambda booted: client.configure(load(booted.config, api.settings)))
    return client
