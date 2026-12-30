import pytest

from orberad_command_bridge import verbs
from orberad_command_bridge.errors import Error


@pytest.mark.parametrize(
    "verb", ["ask", "describe", "status", "tasks.list", "a.b", "my-area.do-it", "a" * 31 + ".x"]
)
def test_valid(verb):
    verbs.check_verb(verb)


@pytest.mark.parametrize(
    "verb",
    [
        "Tasks.list",
        "a.b.c",
        "x",
        "",
        "tasks.",
        ".list",
        "tasks.list\n",
        "ask\n",
        "-a.b",
        "a" * 32 + ".x",
        "a" * 65,
        "tasks list",
        None,
    ],
)
def test_invalid(verb):
    with pytest.raises(Error) as found:
        verbs.check_verb(verb)
    assert found.value.kind == "usage"


def test_area_of():
    assert verbs.area_of("tasks.list") == "tasks"
    assert verbs.area_of("ask") == ""


@pytest.mark.parametrize(
    "verb,write,file,wanted",
    [
        ("describe", False, False, "describe"),
        ("complete", False, False, "complete"),
        ("ask", False, False, "ask"),
        ("submit", False, False, "write"),
        ("status", False, False, "write"),
        ("docs.file", False, True, "file"),
        ("docs.upload", True, True, "file"),
        ("tasks.add", True, False, "write"),
        ("tasks.list", False, False, "read"),
    ],
)
def test_timeout_class(verb, write, file, wanted):
    assert verbs.timeout_class(verb, write=write, file=file) == wanted


def test_default_key_is_stable_under_key_order():
    one = verbs.default_key("tasks.list", {"b": 1, "a": {"d": "é", "c": 2}})
    two = verbs.default_key("tasks.list", {"a": {"c": 2, "d": "é"}, "b": 1})
    assert one == two == 'tasks.list {"a":{"c":2,"d":"é"},"b":1}'
