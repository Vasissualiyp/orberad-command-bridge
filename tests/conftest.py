"""Test isolation from core, the fake bridge, and a stub for the one extra program used here."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

pytest_plugins = [
    "agentctl_core.testing.isolation",
    "actl_command_bridge.testing.pytest_plugin",
]


@pytest.fixture(autouse=True)
def _no_real_fzf(isolated, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A failing fzf first on PATH; a test that needs one puts its own before it."""
    stub = tmp_path / "bin" / "fzf"
    stub.parent.mkdir()
    stub.write_text('#!/bin/sh\necho "stub" >&2\nexit 99\n')
    stub.chmod(0o755)
    monkeypatch.setenv("PATH", f"{stub.parent}{os.pathsep}{os.environ['PATH']}")
