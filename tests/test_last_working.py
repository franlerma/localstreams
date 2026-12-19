import pytest

from utils import last_working as module
from utils.last_working import DAY, LastWorking

A, B = "a" * 40, "b" * 40


@pytest.fixture
def clock(monkeypatch):
    now = [1_000_000.0]
    monkeypatch.setattr(module.time, "time", lambda: now[0])
    return now


def test_survives_a_restart(tmp_path):
    path = tmp_path / "last.json"
    LastWorking(str(path), 7).remember(("uno", "dos"), A)
    assert LastWorking(str(path), 7).find(["dos"])[0] == A


def test_newest_name_wins_and_entries_expire(tmp_path, clock):
    store = LastWorking(str(tmp_path / "last.json"), 7)
    store.remember(("uno",), A)
    clock[0] += DAY
    store.remember(("dos",), B)
    assert store.find(["uno", "dos"])[0] == B
    clock[0] += 6 * DAY
    assert store.find(["uno"]) is None
    assert store.find(["dos"])[0] == B


def test_file_is_written_only_when_needed(tmp_path, clock, monkeypatch):
    store = LastWorking(str(tmp_path / "last.json"), 7)
    writes = []
    monkeypatch.setattr(store, "_save", lambda: writes.append(1))
    for advance, stream_id in ((0, A), (60, A), (60, B), (DAY, B)):
        clock[0] += advance
        store.remember(("uno",), stream_id)
    assert len(writes) == 3


@pytest.mark.parametrize("content", ["no es json", "[1]", '{"uno": 3}'])
def test_broken_file_starts_empty(tmp_path, content):
    path = tmp_path / "last.json"
    path.write_text(content)
    assert LastWorking(str(path), 7).find(["uno"]) is None


def test_keeps_working_if_the_file_cannot_be_written(tmp_path):
    store = LastWorking(str(tmp_path / "no" / "existe.json"), 7)
    store.remember(("uno",), A)
    assert store.find(["uno"])[0] == A
