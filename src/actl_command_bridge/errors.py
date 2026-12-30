"""The one error type of the bridge, its kinds and their exit codes."""

from __future__ import annotations

from typing import Any

from agentctl_core.kernel import redact, text

KINDS: tuple[str, ...] = (
    "upstream",
    "not_found",
    "usage",
    "lock",
    "forbidden",
    "unavailable",
    "not_configured",
    "unsupported",
)
# The kinds a program may send; "unavailable" and "not_configured" exist only on this side.
PROGRAM_KINDS: tuple[str, ...] = (
    "usage",
    "upstream",
    "not_found",
    "lock",
    "forbidden",
    "unsupported",
)
EXIT_KIND: dict[int, str] = {
    2: "usage",
    3: "upstream",
    4: "not_found",
    5: "lock",
    6: "forbidden",
    7: "unsupported",
}
CLI_EXIT: dict[str, int] = {
    "usage": 2,
    "not_configured": 2,
    "forbidden": 3,
    "unsupported": 3,
    "not_found": 4,
    "lock": 5,
    "upstream": 1,
    "unavailable": 1,
}
NOT_CONFIGURED_HINT = (
    "No assistant program is connected: set [plugins.command-bridge] command in the config file"
)
MESSAGE_MAX = 300


class Error(Exception):
    kind: str
    message: str
    stale: dict | None
    current_rev: str | None
    retry_after: int | None

    def __init__(
        self,
        kind: str,
        message: str = "",
        *,
        stale: dict | None = None,
        current_rev: str | None = None,
        retry_after: int | None = None,
    ) -> None:
        self.kind = kind if kind in KINDS else "upstream"
        # Redacted before it is cut, so that the cut cannot hide half a secret from the patterns.
        self.message = text.one_line(redact.text(str(message or self.kind)), MESSAGE_MAX)
        self.stale = stale
        self.current_rev = current_rev
        self.retry_after = retry_after
        super().__init__(self.message)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"kind": self.kind, "error": self.message}
        if self.current_rev is not None:
            out["current_rev"] = self.current_rev
        if self.retry_after is not None:
            out["retry_after"] = self.retry_after
        return out

    def copy(self) -> Error:
        """A fresh exception with the same content, to raise a remembered failure again."""
        return Error(
            self.kind, self.message, current_rev=self.current_rev, retry_after=self.retry_after
        )


class Cancelled(Error):
    """The caller cancelled the call."""

    def __init__(self) -> None:
        super().__init__("unavailable", "cancelled")
