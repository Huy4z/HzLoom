from pathlib import Path
from threading import Event

from PIL import Image

from hzloom.async_png import render_async_frames


def test_overlap_and_commit_order(tmp_path: Path) -> None:
    progress: list[int] = []
    second_started = Event()
    first_committed = Event()
    pixels = [(1, 2, 3, 255), (90, 23, 12, 128)]

    def render(number: int, path: Path) -> None:
        if number == 2:
            second_started.set()
        if number == 3:
            assert first_committed.is_set()
        image = Image.new("RGBA", (1, 2))
        image.putdata(pixels)
        image.save(path)

    def committed(number: int, total: int, skipped: int) -> None:
        assert (total, skipped) == (3, 0)
        with Image.open(tmp_path / f"frame_{number:05}.png") as result:
            assert list(result.get_flattened_data()) == pixels
        if number == 1:
            assert second_started.wait(2)
            first_committed.set()
        progress.append(number)

    render_async_frames(tmp_path, 3, False, render, committed)
    assert progress == [1, 2, 3]
    assert not list(tmp_path.glob("*.part.*"))


def test_write_failure_stops_output_and_cleans_staging(tmp_path: Path) -> None:
    import pytest

    started = []

    def render(number: int, path: Path) -> None:
        started.append(number)
        path.write_bytes(bytes(18))

    with pytest.raises(ValueError, match="true-color"):
        render_async_frames(tmp_path, 5, False, render, lambda *_: pytest.fail("false progress"))
    assert started in ([1], [1, 2])
    assert not list(tmp_path.iterdir())
