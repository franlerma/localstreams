import pytest

from utils import blacklist as module
from utils.blacklist import Blacklist, parse_blacklist

A, B = "a" * 40, "b" * 40


def test_parse():
    text = f"# comentario\n\n  {A.upper()}  # nota\r\n{B}\nmal escrito\n{A}b\n"
    assert parse_blacklist(text) == {A, B}


def test_file_is_checked_only_every_refresh(tmp_path, monkeypatch):
    now = [100.0]
    monkeypatch.setattr(module.time, "monotonic", lambda: now[0])
    path = tmp_path / "play_blacklist.txt"
    path.write_text(A)
    blacklist = Blacklist(str(path), refresh=30)
    assert blacklist.blocks([A])

    path.write_text(f"{A}\n{B}")
    now[0] += 29
    assert not blacklist.blocks([B])
    now[0] += 1
    assert blacklist.blocks([B])


def test_unchanged_file_is_not_read_again(tmp_path, monkeypatch):
    path = tmp_path / "play_blacklist.txt"
    path.write_text(A)
    blacklist = Blacklist(str(path), refresh=0)
    assert blacklist.blocks([A])
    monkeypatch.setattr(module, "parse_blacklist", lambda text: pytest.fail("leído de nuevo"))
    assert blacklist.blocks([A])


def test_unreadable_file_keeps_the_last_list(tmp_path):
    path = tmp_path / "play_blacklist.txt"
    path.write_text(A)
    blacklist = Blacklist(str(path), refresh=0)
    assert blacklist.blocks([A])
    path.unlink()
    path.mkdir()
    assert blacklist.blocks([A])
