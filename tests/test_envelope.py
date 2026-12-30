import pytest

from orberad_command_bridge import envelope
from orberad_command_bridge.errors import Error


def interpret(answer, code, *, stderr="", argv0="my-assistant"):
    return envelope.interpret(answer, code, stderr=stderr, argv0=argv0)


def failure(answer, code, **more):
    with pytest.raises(Error) as found:
        interpret(answer, code, **more)
    return found.value


def test_parse():
    assert envelope.parse(b'{"ok": true}') == {"ok": True}
    for line in (b"", b"nonsense", b"[1]", b'{"event": "ping"}', b"\xff"):
        assert envelope.parse(line) is None
    assert envelope.is_event({"event": "delta"})
    assert not envelope.is_event({"event": "delta", "ok": True})
    assert not envelope.is_event(None)


def test_success():
    assert interpret({"ok": True, "tasks": []}, 0) == {"ok": True, "tasks": []}


@pytest.mark.parametrize(
    "kind", ["usage", "upstream", "not_found", "lock", "forbidden", "unsupported"]
)
def test_error_envelope_keeps_its_kind(kind):
    error = failure({"ok": False, "kind": kind, "error": "why"}, 1)
    assert (error.kind, error.message) == (kind, "why")


@pytest.mark.parametrize("kind", ["unavailable", "not_configured", "odd", None, ["x"]])
def test_unknown_kind_takes_the_exit_code(kind):
    assert failure({"ok": False, "kind": kind}, 4).kind == "not_found"
    assert failure({"ok": False, "kind": kind}, 1).kind == "upstream"


@pytest.mark.parametrize(
    "code,argv0,kind",
    [
        (3, "my-assistant", "upstream"),
        (2, "my-assistant", "usage"),
        (1, "my-assistant", "upstream"),
        (0, "my-assistant", "upstream"),
        (-9, "my-assistant", "upstream"),
        (126, "my-assistant", "unavailable"),
        (127, "my-assistant", "unavailable"),
        (255, "/usr/bin/ssh", "unavailable"),
        (255, "my-assistant", "upstream"),
    ],
)
def test_no_envelope(code, argv0, kind):
    assert failure(None, code, argv0=argv0).kind == kind


def test_no_envelope_message_is_the_last_stderr_line():
    assert failure(None, 3, stderr="first\nsecond\n\n").message == "second"
    assert failure(None, 3).message == "no answer"


def test_ok_with_a_bad_exit_code():
    assert failure({"ok": True}, 5).kind == "lock"


def test_revision_and_retry_are_copied():
    error = failure({"ok": False, "kind": "lock", "current_rev": "7", "retry_after": 9}, 5)
    assert (error.current_rev, error.retry_after) == ("7", 9)
    assert error.to_dict() == {
        "kind": "lock",
        "error": "lock",
        "current_rev": "7",
        "retry_after": 9,
    }


def test_message_is_one_redacted_line():
    error = Error("odd", "a\nb token=hunter22 " + "x" * 400)
    assert error.kind == "upstream" and "\n" not in error.message
    assert "hunter22" not in error.message and len(error.message) == 300


def test_describe_defaults():
    found = envelope.check_describe({"contract": 1, "verbs": {"ask": {"write": True}}})
    assert found["contract"] == "1.0"
    assert set(found["verbs"]) == {"ask", "describe"}
    assert found["verbs"]["ask"] == {
        "write": False,
        "stream": False,
        "output": None,
        "input": None,
        "ttl": None,
        "summary": "",
    }
    assert found["areas"] == {} and found["targets"] == []
    assert found["completion"] == {"commands": [], "lists": {}}
    assert found["program"] == {"name": "", "version": ""}
    assert found["limits"] == {"ask_s": None}


def test_describe_drops_what_is_malformed():
    found = envelope.check_describe(
        {
            "contract": "1.3",
            "verbs": {"Bad.verb": {}, "x": {}, "tasks.add": {"write": True, "ttl": "9"}},
            "areas": {"tasks": "1.0", "Bad": "1.0", "cal": 2},
            "targets": [{"id": "a", "label": "A"}, {"id": "b"}, "c"],
            "limits": {"ask_s": 600},
        }
    )
    assert set(found["verbs"]) == {"tasks.add", "describe"}
    assert found["verbs"]["tasks.add"]["write"] and found["verbs"]["tasks.add"]["ttl"] is None
    assert found["areas"] == {"tasks": "1.0"}
    assert found["targets"] == [{"id": "a", "label": "A"}]
    assert found["limits"]["ask_s"] == 600
    assert envelope.check_describe(found) == found


@pytest.mark.parametrize("contract", ["2.0", None, True, 2, "1"])
def test_describe_wrong_contract(contract):
    with pytest.raises(Error) as found:
        envelope.check_describe({"contract": contract, "verbs": {}})
    assert found.value.kind == "unavailable"
    assert "this Orberad speaks 1" in found.value.message


def test_describe_without_verbs():
    with pytest.raises(Error) as found:
        envelope.check_describe({"contract": "1.0"})
    assert found.value.kind == "unavailable"
