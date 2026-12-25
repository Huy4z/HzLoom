"""CPU checks of fixed outputs retained from earlier real Blender runs."""

import hashlib
import json
import subprocess
from pathlib import Path

import pytest
from PIL import Image, ImageStat

from hzloom.ffmpeg_encoder import probe_media, validate_mp4_spec, verify_mp4_decoded_frames

MEDIA = Path(__file__).parent / "fixtures" / "reference-media"


@pytest.mark.parametrize(
    ("name", "fps", "duration", "frames"),
    [("anime-short", 24, 1.0, 24), ("cyber-short", 60, 3.0, 180)],
)
def test_template_reference_clip_decodes(name: str, fps: int, duration: float, frames: int) -> None:
    path = MEDIA / f"{name}.mp4"
    result = probe_media(path)
    validate_mp4_spec(
        result,
        expected_width=640,
        expected_height=360,
        expected_fps=fps,
        expected_duration_sec=duration,
    )
    assert result.nb_video_frames == frames
    assert result.av_sync_delta_sec is not None and result.av_sync_delta_sec <= 0.02
    assert verify_mp4_decoded_frames(path, expected_size=(640, 360), duration_sec=duration)


@pytest.mark.parametrize("name", ["anime-frame", "cyber-frame"])
def test_reference_image_has_expected_size_and_content(name: str) -> None:
    with Image.open(MEDIA / f"{name}.png") as frame:
        assert frame.size == (640, 360)
        assert max(ImageStat.Stat(frame.convert("RGB")).stddev) > 14


def test_saved_manual_edit_is_visible_in_retained_video(tmp_path: Path) -> None:
    path = MEDIA / "hand-edited.mp4"
    media = probe_media(path)
    validate_mp4_spec(
        media,
        expected_width=640,
        expected_height=360,
        expected_fps=24,
        expected_duration_sec=1.0,
    )
    assert media.nb_video_frames == 24
    assert media.av_sync_delta_sec is not None and media.av_sync_delta_sec <= 0.02
    shot = tmp_path / "manual-marker.png"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-ss",
            "0.2",
            "-threads",
            "1",
            "-i",
            str(path),
            "-frames:v",
            "1",
            "-threads",
            "1",
            str(shot),
        ],
        check=True,
        timeout=30,
    )
    with Image.open(shot) as image:
        w, h = image.size
        rgb = image.convert("RGB").crop((w // 3, h // 3, 2 * w // 3, 2 * h // 3))
        red, green, blue = ImageStat.Stat(rgb).mean
    assert green > 150 and green > red + 60 and green > blue + 60


def test_reference_media_matches_retained_hashes() -> None:
    recorded = json.loads((MEDIA / "MANIFEST.json").read_text())
    assert recorded == {
        path.name: hashlib.sha256(path.read_bytes()).hexdigest()
        for path in MEDIA.iterdir()
        if path.is_file() and path.name != "MANIFEST.json"
    }
