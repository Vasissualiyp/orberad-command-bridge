from orberad_command_bridge.terminal import complete

COMPLETION = {
    "commands": [
        {"name": "new", "summary": "start again", "aliases": [], "args": None},
        {"name": "remind", "summary": "set a reminder", "aliases": ["r"], "args": "lists"},
        {"name": "move", "args": {"to": "places", "": "lists"}},
        {"name": "agents", "summary": "Fleet"},
    ],
    "lists": {
        "lists": [{"name": "home", "desc": "household"}, {"name": "work"}, "misc"],
        "places": [{"id": "attic", "title": "the attic"}],
    },
}


def inserts(text, completion=COMPLETION):
    return [c.insert for c in complete.candidates(text, completion)]


def test_rank_order():
    assert complete.rank_match("new", "new") == 0
    assert complete.rank_match("NE", "new") == 1
    assert complete.rank_match("item", "new-item") == 2
    assert complete.rank_match("nw", "new") == 3
    assert complete.rank_match("x", "new") is None


def test_a_prefix_finds_its_command():
    assert inserts("/agen")[0] == "/agents "


def test_commands_on_an_empty_word_and_a_slash():
    everything = ["/r ", "/new ", "/move ", "/agents ", "/remind "]
    assert inserts("") == everything and inserts("/") == everything
    assert inserts("tell me") == [] and inserts("hello ") == []


def test_aliases():
    [first, *_] = complete.candidates("/r", COMPLETION)
    assert (first.label, first.desc) == ("/r", "alias of /remind")
    assert inserts("/r wo") == ["/r work "]


def test_arguments_from_a_list():
    assert inserts("/remind wo") == ["/remind work "]
    assert inserts("/remind ") == ["/remind home ", "/remind misc ", "/remind work "]
    assert inserts("/new x") == [] and inserts("/nothing ") == []


def test_arguments_by_sub_command():
    assert inserts("/move to ") == ["/move to attic "]
    assert inserts("/move up h") == ["/move up home "]
    assert complete.candidates("/move to at", COMPLETION)[0].desc == "the attic"


def test_at_most_200():
    many = {"commands": [{"name": f"c{n}"} for n in range(300)]}
    assert len(inserts("/c", many)) == 200


def test_malformed_completion_and_control_characters():
    for bad in ({}, {"commands": "x", "lists": []}, {"commands": [1, {"name": 2}]}):
        assert inserts("/", bad) == []
    nasty = {"commands": [{"name": "a\tb\x1b[31m", "summary": "one\ntwo"}]}
    [found] = complete.candidates("/a", nasty)
    assert found.label == "/a b" and found.desc == "one two"


def test_rows_ask_the_program_only_when_nothing_local_matches(fake_bridge):
    client = fake_bridge.client()
    rows = complete.rows("/ne", client)
    assert rows == ["/new \t/new  \x1b[2mstart a new conversation\x1b[0m"]
    assert [c["verb"] for c in fake_bridge.calls()] == ["describe"]
    assert complete.rows("plain words", client) == []
    assert [c["verb"] for c in fake_bridge.calls()] == ["describe", "complete"]
    assert fake_bridge.calls()[-1]["request"]["params"] == {"text": "plain words", "cursor": 11}


def test_rows_are_empty_on_any_error(fake_bridge):
    fake_bridge.mode("*", "exit:3")
    assert complete.rows("/ne", fake_bridge.client()) == []
