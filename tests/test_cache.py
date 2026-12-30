import json
import os
import stat
import threading

from agentctl_core.kernel.clock import FakeClock

from actl_command_bridge.cache import Cache, Entry
from actl_command_bridge.errors import Cancelled


def make(tmp_path, **more):
    return Cache(tmp_path / "cache", clock=FakeClock(), **more)


def entry(key, area="tasks", ok_at=1.0, **data):
    return Entry(key, area, ok_at, 60.0, {"ok": True, **data})


def files(tmp_path):
    return sorted((tmp_path / "cache").glob("*--*.json"))


def mode(path):
    return stat.S_IMODE(os.stat(path).st_mode)


def test_put_and_get_from_memory_and_disk(tmp_path):
    cache = make(tmp_path)
    cache.put(entry("tasks.list {}", n=1))
    assert cache.get("tasks.list {}").data["n"] == 1
    assert make(tmp_path).get("tasks.list {}").data["n"] == 1
    assert cache.get("other") is None
    assert files(tmp_path)[0].name.startswith("tasks--")
    assert json.loads(files(tmp_path)[0].read_text())["v"] == 1


def test_answers_are_copies(tmp_path):
    cache = make(tmp_path)
    given = entry("k", items=[1])
    cache.put(given)
    given.data["items"].append(2)
    cache.get("k").data["items"].append(3)
    assert cache.get("k").data["items"] == [1]


def test_modes(tmp_path):
    cache = make(tmp_path)
    cache.put(entry("k"))
    cache.check_command(["a"])
    cache.put(entry("k"))
    assert mode(tmp_path / "cache") == 0o700
    # the answer, the command's hash and the drop marker of check_command
    assert [mode(p) for p in (tmp_path / "cache").iterdir()] == [0o600] * 3


def test_another_process_removes_or_replaces(tmp_path):
    cache, other = make(tmp_path), make(tmp_path)
    cache.put(entry("k", n=1))
    other.put(entry("k", ok_at=2.0, n=2))
    assert cache.get("k").data["n"] == 2
    other.drop_all()
    assert cache.get("k") is None


def test_drop_area_drops_only_that_area(tmp_path):
    cache = make(tmp_path)
    cache.put(entry("tasks.list", "tasks"))
    cache.put(entry("cal.list", "cal"))
    cache.put(entry("describe", ""))
    before = cache.generation("cal"), cache.generation("tasks")
    cache.drop_area("tasks")
    assert cache.get("tasks.list") is None and cache.get("cal.list")
    assert cache.generation("cal") == before[0] and cache.generation("tasks") != before[1]
    cache.drop_area("*")
    assert cache.get("cal.list")
    cache.drop_area("")
    assert cache.get("describe") is None and cache.get("cal.list")


def test_a_drop_in_another_process_changes_the_generation(tmp_path):
    cache, other = make(tmp_path), make(tmp_path)
    cache.put(entry("tasks.list", "tasks"))
    tasks, cal = cache.generation("tasks"), cache.generation("cal")
    other.drop_area("tasks")
    assert cache.generation("tasks") != tasks and cache.generation("cal") == cal
    tasks = cache.generation("tasks")
    other.drop_all()
    assert cache.generation("tasks") != tasks and cache.generation("cal") != cal


def test_a_change_of_command_drops_everything(tmp_path):
    cache = make(tmp_path)
    cache.check_command(["one", "-a"])
    cache.put(entry("k"))
    make(tmp_path).check_command(["one", "-a"])
    assert cache.get("k")
    make(tmp_path).check_command(["one", "-b"])
    assert cache.get("k") is None


def test_entries_by_prefix_newest_first(tmp_path):
    cache = make(tmp_path)
    for n, key in enumerate(["tasks.list a", "cal.list", "tasks.list b"]):
        cache.put(entry(key, ok_at=float(n)))
    assert [e.key for e in cache.entries("tasks.list")] == ["tasks.list b", "tasks.list a"]
    assert make(tmp_path).entries("")[0].key == "tasks.list b"


def test_oldest_files_are_pruned(tmp_path):
    cache = make(tmp_path, max_files=3, max_memory=2)
    for n in range(5):
        cache.put(entry(f"k{n}"))
        os.utime(cache._path(entry(f"k{n}")), ns=(n * 10**9, n * 10**9))
    assert len(files(tmp_path)) == 3
    assert make(tmp_path).get("k0") is None and make(tmp_path).get("k4")


def test_a_corrupt_file_is_ignored_and_removed(tmp_path):
    make(tmp_path).put(entry("k"))
    path = files(tmp_path)[0]
    path.write_text("{")
    assert make(tmp_path).get("k") is None
    assert not path.exists()


def test_an_unwritable_directory_leaves_memory(tmp_path):
    (tmp_path / "cache").write_text("a file, not a directory")
    cache = make(tmp_path)
    cache.put(entry("k"))
    cache.check_command(["a"])
    cache.put(entry("k2"))
    assert cache.get("k2") and [e.key for e in cache.entries("")] == ["k2"]


def test_flight_serialises_one_key_only(tmp_path):
    cache = make(tmp_path)
    order, inside, release = [], threading.Event(), threading.Event()

    def holder():
        with cache.flight("k"):
            inside.set()
            release.wait(5)
            order.append("first")

    def waiter():
        with cache.flight("k"):
            order.append("second")

    one = threading.Thread(target=holder)
    one.start()
    assert inside.wait(5)
    two = threading.Thread(target=waiter)
    two.start()
    with cache.flight("other"):
        order.append("other key")
    cancel = threading.Event()
    cancel.set()
    try:
        with cache.flight("k", cancel):
            order.append("never")
    except Cancelled:
        order.append("cancelled")
    release.set()
    one.join(5)
    two.join(5)
    assert order == ["other key", "cancelled", "first", "second"]
    assert cache._flights == {}
