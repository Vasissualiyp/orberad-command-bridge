import builtins
import os
import shlex

import pytest

from orberad_command_bridge.terminal import prompt


def test_fzf_argv():
    assert prompt.fzf_argv("/bin/py -m orberad", "header") == [
        "fzf",
        "--ansi",
        "--disabled",
        "--print-query",
        "--layout=reverse",
        "--delimiter=\t",
        "--with-nth=2..",
        "--prompt=ask> ",
        "--info=hidden",
        "--header=header",
        "--bind",
        "start:reload(/bin/py -m orberad command-bridge complete-lines -- '')",
        "--bind",
        "change:reload(/bin/py -m orberad command-bridge complete-lines -- {q})",
        "--bind",
        "tab:transform-query(printf %s {1})",
    ]


def fake_fzf(tmp_path, monkeypatch, script):
    directory = tmp_path / "fzfbin"
    directory.mkdir()
    (directory / "fzf").write_text(f"#!/bin/sh\n{script}\n")
    (directory / "fzf").chmod(0o755)
    monkeypatch.setenv("PATH", f"{directory}{os.pathsep}{os.environ['PATH']}")


def test_the_query_of_fzf_is_the_text(fake_bridge, tmp_path, monkeypatch):
    seen = tmp_path / "args"
    script = f"printf '%s\\n' \"$@\" > {shlex.quote(str(seen))}\necho '  what is up  '\nexit 1"
    fake_fzf(tmp_path, monkeypatch, script)
    assert prompt.ask_interactive(fake_bridge.client(), "3f box1") == "what is up"
    assert f"--header={prompt.FZF_HEADER} · about 3f box1\n" in seen.read_text()


@pytest.mark.parametrize("script", ["echo typed\nexit 130", "echo\nexit 0"])
def test_cancelled_or_empty(fake_bridge, tmp_path, monkeypatch, script):
    fake_fzf(tmp_path, monkeypatch, script)
    assert prompt.ask_interactive(fake_bridge.client()) is None


def test_the_header_says_when_the_program_is_down(fake_bridge, tmp_path, monkeypatch):
    seen = tmp_path / "args"
    fake_fzf(tmp_path, monkeypatch, f"printf '%s\\n' \"$@\" > {shlex.quote(str(seen))}\necho x")
    fake_bridge.mode("describe", "fail:upstream")
    assert prompt.ask_interactive(fake_bridge.client()) == "x"
    assert " · fake upstream\n" in seen.read_text()


@pytest.mark.parametrize("fzf", ["absent", "broken"])
def test_readline_without_a_working_fzf(fake_bridge, monkeypatch, capsys, fzf):
    if fzf == "absent":
        monkeypatch.setattr(prompt.shutil, "which", lambda name: None)
    monkeypatch.setattr(builtins, "input", lambda said: f" {said}hello ")
    assert prompt.ask_interactive(fake_bridge.client()) == "ask> hello"
    assert prompt.FZF_HEADER in capsys.readouterr().out


@pytest.mark.parametrize("stop", [EOFError, KeyboardInterrupt])
def test_readline_cancelled(fake_bridge, monkeypatch, stop):
    def refuse(said):
        raise stop

    monkeypatch.setattr(builtins, "input", refuse)
    assert prompt.ask_readline(fake_bridge.client(), "h") is None


def test_readline_completes_the_last_word(fake_bridge, monkeypatch):
    readline = pytest.importorskip("readline")
    client = fake_bridge.client()
    typed = {"line": "/ne"}
    monkeypatch.setattr(readline, "get_line_buffer", lambda: typed["line"])
    monkeypatch.setattr(readline, "get_endidx", lambda: len(typed["line"]))
    found = []

    def use(said):
        completer = readline.get_completer()
        found.extend([completer("/ne", 0), completer("/ne", 1)])
        return "x"

    monkeypatch.setattr(builtins, "input", use)
    before = readline.get_completer()
    assert prompt.ask_readline(client, "h") == "x"
    assert found == ["/new ", None] and readline.get_completer() is before
