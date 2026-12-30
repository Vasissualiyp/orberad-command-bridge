"""The interactive prompt: fzf when it is there, else readline."""

from __future__ import annotations

import shlex
import shutil
import subprocess

from agentctl_core.kernel import selfcmd

from ..client import Client
from ..errors import Error
from . import complete

FZF_HEADER = "⏎ send · tab: complete · /new: new conversation · esc: cancel"
_FZF_CANCELLED = 130
_FZF_ANSWERED = (0, 1)  # 1: nothing matched, the typed query is still printed


def fzf_argv(self_cmd: str, header: str) -> list[str]:
    rows = f"{self_cmd} command-bridge complete-lines --"
    return [
        "fzf",
        "--ansi",
        "--disabled",
        "--print-query",
        "--layout=reverse",
        "--delimiter=\t",
        "--with-nth=2..",
        "--prompt=ask> ",
        "--info=hidden",
        f"--header={header}",
        "--bind",
        f"start:reload({rows} '')",
        "--bind",
        f"change:reload({rows} {{q}})",
        "--bind",
        "tab:transform-query(printf %s {1})",
    ]


def ask_interactive(client: Client, header: str = "") -> str | None:
    """The text typed, or None when the person cancelled."""
    shown = FZF_HEADER + (f" · about {header}" if header else "")
    try:
        client.describe()
    except Error as error:
        shown += f" · {error.message}"  # text can still be sent
    if shutil.which("fzf"):
        done = subprocess.run(
            fzf_argv(shlex.join(selfcmd.actl_argv()), shown),
            stdout=subprocess.PIPE,
            text=True,
            check=False,
        )
        if done.returncode == _FZF_CANCELLED:
            return None
        if done.returncode in _FZF_ANSWERED:
            return done.stdout.split("\n")[0].strip() or None
    return ask_readline(client, shown)  # no fzf, or one that could not run


def ask_readline(client: Client, header: str) -> str | None:
    print(header)
    restore = _completion(client)
    try:
        return input("ask> ").strip() or None
    except (EOFError, KeyboardInterrupt):
        print()
        return None
    finally:
        restore()


def _completion(client: Client):
    """Tab completes the last word, where readline exists. Returns what undoes it."""
    try:
        import readline
    except ImportError:
        return lambda: None
    matches: list[str] = []

    def completer(word: str, state: int) -> str | None:
        if state == 0:
            typed = readline.get_line_buffer()[: readline.get_endidx()]
            found = [c.label + " " for c in complete.find(typed, client)]
            # readline replaces the word with what the matches share: offering some that do
            # not start with it would delete typed text.
            starting = [m for m in found if m.lower().startswith(word.lower())]
            matches[:] = starting or (found if len(found) == 1 else [])
        return matches[state] if state < len(matches) else None

    previous = readline.get_completer(), readline.get_completer_delims()
    readline.set_completer(completer)
    readline.set_completer_delims(" ")
    readline.parse_and_bind("tab: complete")

    def restore() -> None:
        readline.set_completer(previous[0])
        readline.set_completer_delims(previous[1])

    return restore
