"""The `fake_bridge` fixture: add this module to `pytest_plugins`."""

from __future__ import annotations

from pathlib import Path

import pytest

from orberad_command_bridge.testing import FakeBridge


@pytest.fixture
def fake_bridge(tmp_path: Path) -> FakeBridge:
    return FakeBridge(tmp_path / "fake-bridge")
