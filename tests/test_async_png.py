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


def test_cancel_during_next_render_joins_writer_before_cleanup(tmp_path: Path) -> None:
    import pytest

    from hzloom.render_artifacts import cleanup_partial_frames, is_valid_png_frame

    stop = Event()
    committed = Event()

    def render(number: int, path: Path) -> None:
        Image.new("RGB", (12, 9), "orange").save(path)
        if number == 2:
            stop.set()
            raise InterruptedError

    def progress(number: int, total: int, skipped: int) -> None:
        assert stop.wait(2)
        committed.set()

    with pytest.raises(InterruptedError):
        render_async_frames(tmp_path, 5, False, render, progress)
    assert committed.is_set()
    assert is_valid_png_frame(tmp_path / "frame_00001.png", expected_size=(12, 9))
    assert not list(tmp_path.glob("*.part.*"))
    # A hard-killed Blender can leave both temporary formats behind.
    for suffix in ("png", "tga"):
        (tmp_path / f"frame_00002.part.{suffix}").touch()
    assert len(cleanup_partial_frames(tmp_path)) == 2
    assert len(list(tmp_path.iterdir())) == 1


def test_resume_skips_discrete_legacy_frames_in_commit_order(tmp_path: Path) -> None:
    from hzloom.render_manifest import audit_frame_sequence

    frames = [tmp_path / f"frame_{i:05}.png" for i in range(1, 5)]
    for path in frames[1::2]:
        Image.new("RGB", (8, 8), "red").save(path)
    progress = []
    rendered = []

    def render(number: int, path: Path) -> None:
        rendered.append(number)
        Image.new("RGB", (8, 8), "green").save(path)

    def committed(number: int, total: int, skipped: int) -> None:
        assert frames[number - 1].exists()
        progress.append((number, skipped))

    render_async_frames(tmp_path, 4, True, render, committed)
    assert rendered == [1, 3]
    assert progress == [(1, 0), (2, 1), (3, 1), (4, 2)]
    assert audit_frame_sequence(tmp_path, 4, expected_size=(8, 8)).valid_frames == 4
