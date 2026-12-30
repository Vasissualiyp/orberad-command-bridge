import hashlib
import io
import json
import stat

import pytest

from orberad_command_bridge.errors import Error

DATA = bytes(range(256)) * 1000

HANDLER = """
import hashlib

from orberad_command_bridge.testing import FakeError

VERBS = {
    "file": {"output": "bytes", "original": True},
    "upload": {"write": True, "input": "bytes"},
    "list": {},
}
DATA = bytes(range(256)) * 1000


def handle(verb, request, upload):
    params = request["params"]
    if verb == "upload":
        if params.get("sha256") != hashlib.sha256(upload).hexdigest():
            raise FakeError("usage", "other bytes arrived")
        return {"ok": True, "size": len(upload), "declared": request["bytes"]}
    if verb == "list":
        return {"ok": True}
    answer = {"ok": True, "name": "../../in voice.pdf", "mime": "application/pdf"}
    if params.get("case") == "missing":
        raise FakeError("not_found", "no such file")
    if params.get("case") == "checksum":
        answer["sha256"] = "0" * 64
    if params.get("case") == "extra":
        answer["bytes"] = len(DATA) - 1
    if params.get("case") == "short":
        answer["bytes"] = len(DATA) + 1
    if params.get("case") == "no size":
        answer["bytes"] = "many"
    return answer, DATA
"""


@pytest.fixture
def bridge(fake_bridge, tmp_path, monkeypatch):
    (tmp_path / "areas").mkdir()
    (tmp_path / "areas" / "fake_docs.py").write_text(HANDLER)
    monkeypatch.syspath_prepend(str(tmp_path / "areas"))
    fake_bridge.area("docs", "fake_docs")
    return fake_bridge


@pytest.fixture
def client(bridge):
    return bridge.client()


@pytest.fixture
def out(tmp_path):
    (tmp_path / "out").mkdir()
    return tmp_path / "out"


def refused(kind, fn, *args, **kwargs):
    with pytest.raises(Error) as found:
        fn(*args, **kwargs)
    assert found.value.kind == kind, found.value
    return found.value.message


def test_fetch_to_a_path(client, out):
    target = out / "invoice.pdf"
    answer = client.fetch("docs.file", {}, out=target, max_bytes=10**7)
    assert target.read_bytes() == DATA
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert answer["bytes"] == len(DATA) and answer["mime"] == "application/pdf"
    assert answer["name"] == "in_voice.pdf"
    assert answer["sha256"] == hashlib.sha256(DATA).hexdigest()
    assert list(out.iterdir()) == [target]


def test_fetch_to_an_open_file(client):
    sink = io.BytesIO()
    client.fetch("docs.file", None, out=sink, max_bytes=len(DATA))
    assert sink.getvalue() == DATA


def test_too_large_is_refused_before_the_bytes(client, out, bridge):
    message = refused(
        "upstream", client.fetch, "docs.file", {}, out=out / "f", max_bytes=len(DATA) - 1
    )
    assert message == "file too large" and list(out.iterdir()) == []
    small = bridge.client(max_download_mb=0)
    sink = io.BytesIO()
    refused("upstream", small.fetch, "docs.file", {}, out=sink, max_bytes=10**9)
    assert sink.getvalue() == b""


@pytest.mark.parametrize(
    "case,kind,message",
    [
        ("checksum", "upstream", "checksum mismatch"),
        ("extra", "upstream", "checksum mismatch"),
        ("short", "upstream", "file cut short"),
        ("no size", "upstream", "no size"),
        ("missing", "not_found", "no such file"),
    ],
)
def test_bad_downloads_leave_no_file(client, out, case, kind, message):
    target = out / "f"
    found = refused(kind, client.fetch, "docs.file", {"case": case}, out=target, max_bytes=10**7)
    assert found == message and list(out.iterdir()) == []


def test_extra_output_after_the_file(bridge, out):
    directory = bridge.root / "area"
    directory.mkdir()
    (directory / "file.bin").write_bytes(b"abcdef")
    (directory / "file.json").write_text(json.dumps({"bytes": 3, "sha256": None}))
    bridge.area("notes", directory)
    message = refused(
        "upstream", bridge.client().fetch, "notes.file", {}, out=out / "f", max_bytes=100
    )
    assert message == "extra output after the file" and list(out.iterdir()) == []


def test_a_download_that_stops_halfway(bridge, client, out):
    client.describe()
    bridge.mode("docs.file", "short-bytes")
    message = refused("upstream", client.fetch, "docs.file", {}, out=out / "f", max_bytes=10**6)
    assert message == "file cut short" and list(out.iterdir()) == []


def test_an_unwritable_target(client, tmp_path):
    message = refused(
        "upstream", client.fetch, "docs.file", {}, out=tmp_path / "no" / "f", max_bytes=10**7
    )
    assert message.startswith("cannot write the file")


def test_fetch_and_push_need_the_right_verb(client, tmp_path):
    (tmp_path / "f").write_bytes(b"x")
    refused("usage", client.fetch, "docs.list", {}, out=io.BytesIO(), max_bytes=1)
    refused("usage", client.push, "docs.list", {}, tmp_path / "f")
    refused("usage", client.call, "docs.file")
    refused("usage", client.call, "docs.upload", write=True)
    refused("usage", client.push, "docs.upload", {}, tmp_path / "f", write=False)
    refused("usage", next, client.stream("docs.file"))


def test_push(client, bridge, tmp_path):
    source = tmp_path / "scan.bin"
    source.write_bytes(DATA)
    client.call("docs.list", ttl=60)
    params = {"name": "scan.bin", "mime": "x/y", "sha256": hashlib.sha256(DATA).hexdigest()}
    answer = client.push("docs.upload", params, source)
    assert answer["size"] == answer["declared"] == len(DATA)
    assert bridge.calls()[-1]["upload_bytes"] == len(DATA)
    assert bridge.calls()[-1]["request"]["write"] is True
    assert client.cached("docs.list") == []


def test_push_an_empty_file(client, tmp_path):
    (tmp_path / "empty").write_bytes(b"")
    params = {"sha256": hashlib.sha256(b"").hexdigest()}
    assert client.push("docs.upload", params, tmp_path / "empty")["declared"] == 0


def test_upload_refused_without_a_process(bridge, tmp_path):
    client = bridge.client(max_upload_mb=0)
    client.describe()
    (tmp_path / "f").write_bytes(b"x")
    assert refused("usage", client.push, "docs.upload", {}, tmp_path / "f") == "file too large"
    refused("usage", client.push, "docs.upload", {}, tmp_path / "nothing")
    refused("usage", client.push, "docs.upload", {}, tmp_path)
    assert len(bridge.calls()) == 1


def test_an_areas_switch_reaches_the_caller_also_from_the_disk_cache(client, bridge):
    assert client.describe()["verbs"]["docs.file"]["original"] is True
    later = bridge.client()  # another process: it reads what the first one left on disk
    assert later.describe()["verbs"]["docs.file"]["original"] is True
    assert [c["verb"] for c in bridge.calls()].count("describe") == 1


def audited(bridge, verb):
    lines = (bridge.root / "audit.jsonl").read_text().splitlines()
    [line] = [x for x in map(json.loads, lines) if x["verb"] == verb]
    return line


def test_fetch_names_its_caller_in_the_audit_log(client, bridge):
    client.fetch("docs.file", {}, out=io.BytesIO(), max_bytes=10**7, context_source="documents")
    line = audited(bridge, "docs.file")
    assert line["caller"] == "documents" and line["outcome"] == "ok"


def test_push_names_its_caller_in_the_audit_log(client, bridge, tmp_path):
    (tmp_path / "f").write_bytes(b"x")
    # what looks like a caller in the parameters is the program's business, not the log's
    params = {"sha256": hashlib.sha256(b"x").hexdigest(), "context_source": "forged"}
    client.push("docs.upload", params, tmp_path / "f", context_source="documents")
    line = audited(bridge, "docs.upload")
    assert line["caller"] == "documents" and line["outcome"] == "ok"
