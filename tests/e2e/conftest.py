"""The plugin's sheet in a real browser, on `orberad web serve --fixture` with the fake program."""

from __future__ import annotations

import json
import sys
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("playwright.sync_api")

from orberad.testing import browser, web
from orberad.testing.plugins import home_with

from orberad_command_bridge.testing import FakeBridge

ROOT = Path(__file__).resolve().parents[2]


@dataclass
class App:
    server: Any
    bridge: FakeBridge
    watches: list = field(default_factory=list)


@pytest.fixture
def program() -> str | None:
    """Source of a program to connect in place of the fake; a test parametrizes it."""
    return None


@pytest.fixture
def app(isolated, fake_bridge, program, tmp_path) -> Iterator[App]:
    fake_bridge.write_config(isolated)
    if program:
        script = tmp_path / "program.py"
        script.write_text(program)
        config = isolated / "config" / "config.toml"
        command = json.dumps([sys.executable, str(script)])
        lines = config.read_text().splitlines()
        lines = [f"command = {command}" if x.startswith("command = ") else x for x in lines]
        config.write_text("\n".join(lines) + "\n")
    env = {
        "ORBERAD_HOME": str(home_with(ROOT, isolated)),  # names this directory in [plugins] paths
        "ORBERAD_HOST_NAME": "box1",
    }
    server = web.ServerProcess("--fixture", "--seed", "0", env=env)
    served = App(server, fake_bridge)
    try:
        yield served
    finally:
        server.stop()
    for watch in served.watches:
        browser.assert_clean(watch)


@pytest.fixture
def open_page(app):
    """`with open_page(size, theme) as page`: paired, on the list, its console watched."""
    from contextlib import contextmanager

    @contextmanager
    def opened(size=browser.DESKTOP, theme="light"):
        with browser.browser_page("chromium", size, theme) as page:
            app.watches.append(browser.watch_console(page))
            with page.expect_response("**/api/x/command-bridge/status"):
                browser.paired_page(app.server, page)
            yield page

    return opened
