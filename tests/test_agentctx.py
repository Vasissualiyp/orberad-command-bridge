from types import SimpleNamespace

from orberad_command_bridge.agentctx import CONTEXT_MAX, agent_context, agent_header

CARD = {
    "ref": "box1/claude-0a1b2c3d4e5f",
    "sid": "3f9a2c",
    "host": "box1",
    "kind": "claude",
    "word": "waiting",
    "state_since": "2030-01-01T12:00:00+00:00",
    "place": "demo-project",
    "title": "login form",
    "attention": "waiting for review",
}
RECORD = {
    "task": "fix the\nlogin form",
    "last_prompt": "please fix it",
    "last_output": "a" * 500 + " done with key sk-" + "Z9" * 20,
}


def view(card=CARD, record=RECORD):
    return SimpleNamespace(card=card, record=record)


def test_lines():
    item = agent_context(view())
    assert item["kind"] == "agent" and item["label"] == CARD["ref"]
    lines = item["text"].split("\n")
    assert lines[:7] == [
        "agent: box1/claude-0a1b2c3d4e5f (sid 3f9a2c, claude)",
        "state: waiting since 2030-01-01T12:00:00+00:00",
        "place: demo-project",
        "title: login form",
        "task: fix the login form",
        "attention: waiting for review",
        "last prompt: please fix it",
    ]
    assert lines[7].startswith("last output: ")
    assert len(lines[7]) <= len("last output: ") + 400


def test_secrets_are_redacted():
    assert "Z9Z9" not in agent_context(view())["text"]
    assert "redacted" in agent_context(view())["text"]


def test_empty_values_are_left_out():
    item = agent_context(view({"ref": "box1/x-1", "title": "same"}, {"task": "same"}))
    assert item["text"] == "agent: box1/x-1\ntask: same"


def test_cap():
    card = {**CARD, **dict.fromkeys(("place", "attention", "title"), "y" * 3000)}
    record = {**RECORD, "task": "t" * 3000, "last_prompt": "p" * 3000}
    text = agent_context(view(card, record))["text"]
    assert len(text) <= CONTEXT_MAX
    assert "last prompt: " + "p" * 300 + "\n" in text


def test_header_and_object_cards():
    assert agent_header(view()) == "3f9a2c box1 demo-project waiting"
    as_object = view(SimpleNamespace(**CARD))
    assert agent_header(as_object) == agent_header(view())
    assert agent_context(as_object) == agent_context(view())
    assert agent_header(view({"sid": "1", "place": "\x1b[31mred"})) == "1 red"
