"""`orberad ask`: a message to the assistant, from any terminal."""

from __future__ import annotations

import argparse
import contextlib
import json
import signal
import sys
import time
from typing import TextIO

from orberad.kernel.errors import NotFound

from .. import agentctx, contrib, settings
from ..client import Client
from ..errors import CLI_EXIT, NOT_CONFIGURED_HINT, Error
from . import AGENT_REFUSAL, agent_refused, prompt, show

_TEXT_MAX = 20000
_INTERRUPTED = 130


class _Stop(Exception):
    def __init__(self, code: int) -> None:
        super().__init__(code)
        self.code = code


def _fail(args: argparse.Namespace, message: str, code: str, status: int) -> _Stop:
    text = json.dumps({"error": message, "code": code}) if args.json else message
    print(text, file=sys.stderr)
    return _Stop(status)


class AskCommand:
    def configure(self, parser: argparse.ArgumentParser) -> None:
        parser.add_argument("text", nargs="*", help="the message; - reads it from stdin")
        parser.add_argument("--new", action="store_true", help="start a new conversation")
        parser.add_argument("--agent", metavar="REF", help="attach what an agent is doing")
        group = parser.add_mutually_exclusive_group()
        group.add_argument("--to", metavar="TARGET", help="hand the work over without waiting")
        group.add_argument(
            "--status", nargs="?", const="", metavar="ID", help="what was handed over"
        )
        parser.add_argument("--no-stream", action="store_true", help="print the answer at once")
        parser.add_argument("--hold", action="store_true", help="wait for Enter afterwards")

    def run(self, args: argparse.Namespace, out: TextIO) -> int:
        _end_on_hangup()
        client = args.booted.services.require("command-bridge.client")
        cfg = settings.load(args.booted.config)
        try:
            if agent_refused(cfg):
                raise _fail(args, AGENT_REFUSAL, "inside_agent", 3)
            code = self._run(args, out, client, cfg)
        except _Stop as stop:
            code = stop.code
        except Error as error:
            config_file = str(args.booted.paths.config_file)
            show.print_error(error, args.json, config_file=config_file)
            code = CLI_EXIT[error.kind]
        except KeyboardInterrupt:
            return _INTERRUPTED
        if args.hold and code is not None:
            out.flush()
            with contextlib.suppress(EOFError, KeyboardInterrupt):
                input()
        return code or 0

    def _run(
        self, args: argparse.Namespace, out: TextIO, client: Client, cfg: settings.BridgeConfig
    ) -> int | None:
        """The exit code; None when the person cancelled the prompt, with nothing to hold."""
        if args.status is not None:
            params = {"id": args.status} if args.status else {}
            answer = client.call("status", params)
            if args.json:
                print(json.dumps(answer, ensure_ascii=False), file=out)
            else:
                show.print_jobs(answer, out, now=time.time())
            return 0
        text = self._text(args)
        if text.strip() == "/new":
            return _new_conversation(out)
        if not cfg.configured:
            raise Error("not_configured", cfg.problem or NOT_CONFIGURED_HINT)
        context, header = self._context(args)
        if not text:
            text = prompt.ask_interactive(client, header)
            if text is None:
                return None
            if text == "/new":
                return _new_conversation(out)
        if args.to is not None:
            return self._submit(args, out, client, text, context)
        return self._ask(args, out, client, text, context)

    def _text(self, args: argparse.Namespace) -> str:
        """The message of the arguments or of stdin; "" means: ask at the prompt."""
        text = " ".join(args.text)
        piped = text == "-" or (not text and not sys.stdin.isatty())
        if piped:
            text = sys.stdin.read(_TEXT_MAX + 1).strip()
        if len(text) > _TEXT_MAX:
            raise _fail(args, f"the message is over {_TEXT_MAX} characters", "usage", 2)
        if not text and (piped or not sys.stdout.isatty()):
            raise _fail(args, "nothing to ask", "usage", 2)
        return text

    def _context(self, args: argparse.Namespace) -> tuple[list[dict], str]:
        if not args.agent:
            return [], ""
        backend = args.booted.services.require("core.backend")
        try:
            view = backend.agent(args.agent)
        except NotFound as error:
            raise _fail(args, str(error), "not_found", 4) from error
        return [agentctx.agent_context(view)], agentctx.agent_header(view)

    def _submit(self, args, out: TextIO, client: Client, text: str, context: list) -> int:
        params = {"text": text, "target": args.to, "source": "cli"}
        if context:
            params["context"] = context
        answer = client.call("submit", params, context_source="cli")
        if args.json:
            print(json.dumps(answer, ensure_ascii=False), file=out)
        else:
            job = show.line(answer.get("id"))
            target = show.line(args.to)
            print(f"sent: {job} to {target}; orberad ask --status {job} to check", file=out)
        return 0

    def _ask(self, args, out: TextIO, client: Client, text: str, context: list) -> int:
        conversations = contrib.conversations()
        params = {"text": text, "new": args.new, "source": "cli"}
        current = None if args.new else conversations.current("cli")
        if current:
            params["conversation"] = current
        if context:
            params["context"] = context
        colour = show.wants_colour(out)
        if self._streams(args, out, client):
            answer = show.print_stream(
                client.stream("ask", params, context_source="cli"), out, colour=colour
            )
        else:
            answer = client.call("ask", params, context_source="cli")
            if args.json:
                print(json.dumps(answer, ensure_ascii=False), file=out)
            else:
                show.print_answer(answer, out, colour=colour, pager=out.isatty())
        conversation = answer.get("conversation")
        if isinstance(conversation, str) and conversation:
            conversations.remember("cli", conversation)
        return 0

    def _streams(self, args: argparse.Namespace, out: TextIO, client: Client) -> bool:
        if args.json or args.no_stream or not out.isatty():
            return False
        return client.describe()["verbs"].get("ask", {}).get("stream", False)


def _new_conversation(out: TextIO) -> int:
    contrib.conversations().forget("cli")
    print("new conversation", file=out)
    return 0


def _end_on_hangup() -> None:
    """A closed window ends the program's process group like Ctrl-C does."""
    for number in (signal.SIGHUP, signal.SIGTERM):
        with contextlib.suppress(ValueError, OSError):  # not in the main thread
            signal.signal(number, signal.default_int_handler)


COMMAND = AskCommand()
