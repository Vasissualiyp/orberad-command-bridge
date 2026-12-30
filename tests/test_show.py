import io
import json

from orberad_command_bridge.errors import NOT_CONFIGURED_HINT, Error
from orberad_command_bridge.terminal import show

ANSWER = {
    "ok": True,
    "reply": "Two \x1b[31mmeetings\x1b[0m.\r\x07\nSee you.",
    "actions": [{"name": "cal.list", "status": "ok", "ms": 140}, {"name": "note", "status": "ok"}],
    "pending": [{"id": "j-1", "label": "summary"}, {"id": "j-2"}],
    "warnings": ["calendar \x1b]0;title\x07is slow"],
}


def test_answer_layout():
    out = io.StringIO()
    show.print_answer(ANSWER, out, colour=False, pager=False)
    assert out.getvalue() == (
        "cal.list ok 140ms\n"
        "note ok\n"
        "Two meetings.\nSee you.\n"
        "running in the background: summary, j-2\n"
        "calendar is slow\n"
    )


def test_colour_and_an_empty_answer():
    out = io.StringIO()
    show.print_answer(
        {"ok": True, "actions": [{"name": "a", "status": "ok"}]}, out, colour=True, pager=False
    )
    assert out.getvalue() == "\x1b[2ma ok\x1b[0m\n(no reply)\n"


def test_stream():
    events = [
        {"event": "progress", "text": "searching"},
        {"event": "delta", "text": "Two "},
        {"event": "ping"},
        {"event": "delta", "text": "meet\x1b[31mings"},
        {"event": "delta", "text": "."},
        {"ok": True, "reply": "Two meetings.", "pending": [{"id": "j", "label": "more"}]},
    ]
    out, err = io.StringIO(), io.StringIO()
    answer = show.print_stream(iter(events), out, colour=False, err=err)
    assert answer["reply"] == "Two meetings."
    assert out.getvalue() == "Two meetings.\nrunning in the background: more\n"
    assert err.getvalue() == "\rsearching\x1b[K\r\x1b[K"


def test_stream_without_deltas_prints_the_reply():
    out = io.StringIO()
    show.print_stream(iter([{"ok": True, "reply": "hi"}]), out, colour=False, err=io.StringIO())
    assert out.getvalue() == "hi\n"


def test_jobs():
    jobs = [
        {
            "id": "j-2",
            "state": "running",
            "target": "coder",
            "label": "fix it",
            "started": "2030-01-01T12:00:00+00:00",
        },
        {"id": "j-1", "state": "done", "target": "default", "summary": "all done"},
    ]
    out = io.StringIO()
    show.print_jobs({"jobs": jobs}, out, now=1893499200 + 3 * 3600)
    assert out.getvalue() == "j-2  running  coder  3h  fix it\nj-1  done  default  -  all done\n"
    empty = io.StringIO()
    show.print_jobs({"jobs": []}, empty, now=0)
    assert empty.getvalue() == "no jobs\n"


def test_errors_by_kind():
    hint = show.explain(Error("not_configured", NOT_CONFIGURED_HINT), "/x/config.toml")
    assert "/x/config.toml" in hint and "orberad command-bridge check" in hint
    assert "env must be" in show.explain(Error("not_configured", "env must be a table"))
    assert show.explain(Error("unsupported", "x is not offered")) == (
        "your assistant does not offer this"
    )
    assert show.explain(Error("upstream", "no \x1b[2Jway")) == "no way"
    err = io.StringIO()
    show.print_error(Error("lock", "changed elsewhere"), True, err)
    assert json.loads(err.getvalue()) == {"error": "changed elsewhere", "code": "lock"}
    err = io.StringIO()
    show.print_error(Error("usage", "bad"), False, err)
    assert err.getvalue() == "bad\n"
