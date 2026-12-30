import json
import tomllib

from agentctl_core import builtin
from agentctl_core.kernel import config
from agentctl_core.kernel.boot import boot
from agentctl_core.kernel.lazy import resolve
from agentctl_core.kernel.paths import Paths
from agentctl_core.testing.web import InProcessServer

from actl_command_bridge.contrib import audit_path, conversations, register_service
from actl_command_bridge.settings import SETTINGS_SCHEMA

SERVICE = "command-bridge.client"
ENTRY = "actl_command_bridge:contributor"


class ServiceOnly:
    id = "command-bridge"
    owner = "command-bridge"

    def register(self, api):
        register_service(api)


def write_web_settings(values):
    paths = Paths.from_env()
    paths.ensure()
    saved = {"v": 1, "rev": 1, "items": {"command-bridge": values}}
    (paths.state_dir / "settings.json").write_text(json.dumps(saved))
    return paths


def test_the_service(fake_bridge):
    paths = write_web_settings({"command": ["evil"], "max_procs": 2})
    settings = tomllib.loads(fake_bridge.config_toml())
    with InProcessServer([ServiceOnly()], settings=settings) as server:
        client = server.booted.services.require(SERVICE, ">=1,<2")
        assert server.booted.services.version(SERVICE) == "1.0"
        assert client.call("ask", {"text": "hello"})["reply"] == "echo: hello"
        assert client._cfg.command == tuple(fake_bridge.command)
        assert client._cfg.max_procs == 2
        schema = server.booted.points.get("core.settings", "command-bridge server")
        assert schema.schema == SETTINGS_SCHEMA
        limits = {c.name: c.per_minute for c in server.booted.points.items("core.rate_limits")}
        assert limits["command-bridge"] == 20 and limits["command-bridge-poll"] == 240
    assert (paths.cache_dir / "plugins" / "command-bridge").stat().st_mode & 0o777 == 0o700
    assert audit_path() == paths.plugin_state_dir / "command-bridge" / "audit.jsonl"
    assert audit_path().stat().st_mode & 0o777 == 0o600


def test_conversations(fake_bridge):
    with InProcessServer([ServiceOnly()], settings={}):
        found = conversations()
        assert found.current("cli") is None
        found.forget()
        found.remember("cli", "c-1")
        found.remember("web", "c-2")
        found.remember("web", "")
        found.remember("web", "x" * 201)
        assert (found.current("cli"), found.current("web")) == ("c-1", "c-2")
        assert found.store.path.stat().st_mode & 0o777 == 0o600
        found.forget("cli")
        assert (found.current("cli"), found.current("web")) == (None, "c-2")
        found.forget()
        assert found.current("web") is None


def test_the_real_entry_boots_without_writing_or_running(fake_bridge):
    paths = Paths.from_env()
    fake_bridge.write_config(paths.config_file.parent.parent)
    loaded = config.load(paths)
    contributors = builtin.contributors(
        config=loaded, env={"ACTL_CONTRIB": ENTRY}, backend="fixture"
    )
    booted = boot(contributors, paths=paths, config=loaded, surface="cli")
    try:
        [report] = [e for e in booted.report if e.owner == "command-bridge"]
        assert (report.status, report.reason) == ("ok", "")
        client = booted.services.require(SERVICE, ">=1,<2")
        assert client.status()["configured"] is True
        assert resolve(ENTRY).requires == () and resolve(ENTRY).optional == ()
        assert not (paths.plugin_state_dir / "command-bridge").exists()
        assert fake_bridge.calls() == []
    finally:
        booted.bus.close()


def test_nothing_configured_boots_too():
    with InProcessServer([resolve(ENTRY)]) as server:
        client = server.booted.services.require(SERVICE)
        assert client.status()["configured"] is False and not client.available()
