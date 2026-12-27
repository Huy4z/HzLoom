"""Bounded frame output for Blender's bundled Python. Only the caller touches bpy."""

from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from struct import pack, unpack_from
from typing import BinaryIO
from zlib import compress, crc32

import numpy as np

if __package__:
    from .timeline_mapping import is_complete_png_bytes
else:
    from timeline_mapping import is_complete_png_bytes  # type: ignore[no-redef]


def _chunk(stream: BinaryIO, tag: bytes, data: bytes) -> None:
    stream.write(pack(">I", len(data)))
    stream.write(tag)
    stream.write(data)
    stream.write(pack(">I", crc32(data, crc32(tag))))


def _encode(stage: Path, part: Path) -> None:
    # TARGA_RAW carries Blender's display-transformed, composited bytes in BGR(A).
    raw = stage.read_bytes()
    width, height, depth, flags = unpack_from("<HHBB", raw, 12)
    if raw[1:3] != b"\x00\x02" or depth not in (24, 32) or flags & 0xD0 or not width * height:
        raise ValueError("Expected uncompressed true-color TGA")
    channels = depth // 8
    pixels = np.frombuffer(raw, np.uint8, width * height * channels, 18 + raw[0])
    rows = pixels.reshape(height, width, channels)
    if not flags & 0x20:
        rows = rows[::-1]
    # PNG Sub filter, modulo 256. A single contiguous allocation for all scanlines.
    scan = np.empty((height, 1 + width * channels), dtype=np.uint8)
    scan[:, 0] = 1
    rgb = scan[:, 1:].reshape(rows.shape)
    rgb[:, :, :3] = rows[:, :, 2::-1]
    if channels == 4:
        rgb[:, :, 3] = rows[:, :, 3]
    rgb[:, 1:] -= rgb[:, :-1]
    with part.open("wb") as stream:
        stream.write(b"\x89PNG\r\n\x1a\n")
        _chunk(
            stream, b"IHDR", pack(">IIBBBBB", width, height, 8, 6 if channels == 4 else 2, 0, 0, 0)
        )
        _chunk(stream, b"IDAT", compress(memoryview(scan), 1))
        _chunk(stream, b"IEND", b"")


def render_async_frames(
    directory: Path,
    total: int,
    resume: bool,
    render: Callable[[int, Path], None],
    progress: Callable[[int, int, int], None],
) -> None:
    """Overlap exactly one writer with one render. Drain before skips and on exit."""

    def commit(number: int, stage: Path, final: Path, skipped: int) -> None:
        part = final.with_suffix(".part.png")
        try:
            _encode(stage, part)
            part.replace(final)
            progress(number, total, skipped)
        except Exception as exc:
            # The host can stop a concurrent blocking bpy call before the next result().
            print(f"__HZLOOM_PNG_ERROR__={exc!r}", flush=True)
            raise
        finally:
            stage.unlink(missing_ok=True)
            part.unlink(missing_ok=True)

    skipped = 0
    pending: Future[None] | None = None
    with ThreadPoolExecutor(max_workers=1) as writer:
        for number in range(1, total + 1):
            final = directory / f"frame_{number:05d}.png"
            skip = resume and is_complete_png_bytes(final)
            if pending and (skip or pending.done()):
                pending.result()
                pending = None
            if skip:
                skipped += 1
                progress(number, total, skipped)
                continue
            stage = final.with_suffix(".part.tga")
            try:
                render(number, stage)
                if pending:
                    pending.result()
                pending = writer.submit(commit, number, stage, final, skipped)
            except BaseException:
                stage.unlink(missing_ok=True)
                raise
        if pending:
            pending.result()
