import pytest
from conftest import ts_video

from utils.mpegts import VideoClock


def seconds(data, size):
    clock = VideoClock()
    for i in range(0, len(data), size):
        clock.feed(data[i:i + size])
    return clock.seconds


@pytest.mark.parametrize("size", [1, 100, 188, 5000, 10**6])
def test_counts_seconds_whatever_the_chunks(size):
    assert seconds(ts_video(12), size) == pytest.approx(12)


def test_skips_rubbish_and_does_not_count_jumps():
    data = b"rubbish" + ts_video(3) + ts_video(2, start=5000) + ts_video(1, start=10)
    assert seconds(data, 1000) == pytest.approx(6)


def test_not_mpegts():
    assert seconds(b"ftypmp42GGGG" * 5000, 1000) == 0
