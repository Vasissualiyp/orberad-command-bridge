"""`orberad command-bridge`: check the connection, one raw call, forget what was kept."""

from __future__ import annotations

import argparse
import contextlib
import json
import shlex
import sys
from pathlib import Path
from typing import TextIO

from .. import contrib, settings
from ..client import Client
from ..errors import CLI_EXIT, Error
from ..settings import BridgeConfig
from . import AGENT_REFUSAL, agent_refused, complete, show
from .check import check

_MIB = 1024 * 1024


class BridgeCommand:
    def configure(self, parser: argparse.ArgumentParser) -> None:
        # The metavar keeps the helper of the prompt out of the usage line.
        sub = parser.add_subparsers(dest="action", required=True, metavar="{check,call,forget}")
        found = sub.add_parser("check", help="try the program and explain what is wrong")
        found.add_argument("--ask", action="store_true", help="also send one test message")
        call = sub.add_parser("call", help="one raw call of a verb")
        call.add_argument("verb")
        call.add_argument("params", nargs="?", default="{}", metavar="PARAMS_JSON")
        call.add_argument("--write", action="store_true")
        call.add_argument("--dry-run", action="store_true")
        call.add_argument("--ttl", type=float, metavar="S")
        call.add_argument("--timeout", type=float, metavar="S")
        files = call.add_mutually_exclusive_group()
        files.add_argument("-o", "--output", metavar="FILE", help="save a download; - is stdout")
        files.add_argument("--upload", metavar="FILE", help="send this file")
        sub.add_parser("forget", help="drop cached answers and remembered conversations")
        lines = sub.add_parser("complete-lines")
        lines.add_argument("text", nargs="?", default="")

    def run(self, args: argparse.Namespace, out: TextIO) -> int:
        client = args.booted.services.require("command-bridge.client")
        cfg = settings.load(args.booted.config)
        if args.action == "complete-lines":
            # Completion offers the program's lists: an agent gets nothing, silently.
            return 0 if agent_refused(cfg) else _complete_lines(args.text, client, out)
        if args.action == "forget":
            client.invalidate()
            contrib.conversations().forget()
            said = json.dumps({"forgot": True}) if args.json else "forgotten"
            print(said, file=out)
            return 0
        sends = args.action == "call" or args.ask
        if sends and agent_refused(cfg):
            said = {"error": AGENT_REFUSAL, "code": "inside_agent"}
            print(json.dumps(said) if args.json else AGENT_REFUSAL, file=sys.stderr)
            return 3
        if args.action == "check":
            return _check(args, out, client, cfg)
        try:
            return _call(args, out, client, cfg)
        except Error as error:
            show.print_error(error, args.json, config_file=str(args.booted.paths.config_file))
            return CLI_EXIT[error.kind]


def _complete_lines(text: str, client: Client, out: TextIO) -> int:
    # The prompt runs this at every key press: it must never fail visibly.
    with contextlib.suppress(Exception):
        for row in complete.rows(text, client):
            print(row, file=out)
    return 0


def _check(args: argparse.Namespace, out: TextIO, client: Client, cfg: BridgeConfig) -> int:
    config_file = str(args.booted.paths.config_file)
    found = check(client, cfg, ask=args.ask, config_path=config_file)
    if args.json:
        print(json.dumps(found, ensure_ascii=False), file=out)
    else:
        _print_check(found, cfg, out)
    return 0 if found["ok"] else 1


def _print_check(found: dict, cfg: BridgeConfig, out: TextIO) -> None:
    if cfg.command:
        print(f"command: {show.line(shlex.join(cfg.command))}", file=out)
    if found["contract"]:
        program = found["program"]
        print(f"program: {show.line(program['name'])} {show.line(program['version'])}", file=out)
        print(f"contract: {show.line(found['contract'])}", file=out)
        print(f"verbs: {show.line(' '.join(found['verbs']))}", file=out)
        areas = " ".join(f"{name} {version}" for name, version in found["areas"].items())
        print(f"areas: {show.line(areas) or '-'}", file=out)
        targets = " ".join(t["id"] for t in found["targets"])
        print(f"targets: {show.line(targets) or '-'}", file=out)
        print(f"describe took {found['ms']} ms", file=out)
    for problem in found["problems"]:
        print(show.clean(problem["text"]), file=out)
        if problem["fix"]:
            print(f"  {show.clean(problem['fix'])}", file=out)
    if not found["problems"]:
        print("all good", file=out)


def _call(args: argparse.Namespace, out: TextIO, client: Client, cfg: BridgeConfig) -> int:
    try:
        params = json.loads(args.params)
    except ValueError:
        params = None
    if not isinstance(params, dict):
        raise Error("usage", "PARAMS_JSON must be a JSON object")
    target = out
    if (args.output or args.upload) and (args.dry_run or args.ttl):
        raise Error("usage", "--dry-run and --ttl do not go with a file")
    if args.output:
        sink: Path | object = Path(args.output)
        if args.output == "-":
            out.flush()
            sink = getattr(out, "buffer", sys.stdout.buffer)
            target = sys.stderr  # stdout holds the file
        answer = client.fetch(
            args.verb,
            params,
            out=sink,
            max_bytes=cfg.max_download_mb * _MIB,
            timeout=args.timeout,
            context_source="cli",
        )
    elif args.upload:
        answer = client.push(
            args.verb,
            params,
            Path(args.upload),
            write=args.write,
            timeout=args.timeout,
            context_source="cli",
        )
    else:
        answer = client.call(
            args.verb,
            params,
            write=args.write,
            dry_run=args.dry_run,
            ttl=args.ttl,
            timeout=args.timeout,
            context_source="cli",
        )
    indent = None if args.json else 2
    print(json.dumps(answer, ensure_ascii=False, indent=indent), file=target)
    return 0


COMMAND = BridgeCommand()
