"""HTTP API seam tests for SongProject management and fast audio analysis."""

from __future__ import annotations

import io
import math
import subprocess
from pathlib import Path

import numpy as np
import soundfile as sf
from fastapi.testclient import TestClient
from mutagen.flac import FLAC, Picture
from mutagen.id3 import APIC, ID3, TCON, TIT2, TPE1
from PIL import Image

from hzloom.api import create_app
from hzloom.project_store import FilesystemProjectStore


def _make_client(tmp_path: Path) -> TestClient:
    store = FilesystemProjectStore(tmp_path / "projects")
    app = create_app(store=store)
    return TestClient(app)


def _synth_audio_bytes(
    *,
    fmt: str = "WAV",
    sr: int = 44100,
    duration_sec: float = 12.0,
) -> bytes:
    """Synthesize a clean stereo track with quiet intro and loud 120 BPM drop at 5s-10s."""
    n_samples = int(sr * duration_sec)
    t = np.arange(n_samples, dtype=np.float64) / sr
    sig = 0.03 * np.sin(2.0 * math.pi * 440.0 * t)

    climax = (t >= 5.0) & (t < 10.0)
    tc = t[climax] - 5.0
    beat_phase = tc % 0.5
    kick = 0.75 * np.exp(-beat_phase * 18.0) * np.sin(2.0 * math.pi * 65.0 * tc)
    lead = 0.25 * np.sin(2.0 * math.pi * 880.0 * tc)
    sig[climax] += kick + lead

    stereo = np.stack([np.clip(sig, -0.95, 0.95)] * 2, axis=-1).astype(np.float32)
    buf = io.BytesIO()
    sf.write(buf, stereo, sr, format=fmt, subtype="PCM_16")
    return buf.getvalue()


def _solid_png_bytes(rgb: tuple[int, int, int], size: tuple[int, int] = (64, 64)) -> bytes:
    img = Image.new("RGB", size, color=rgb)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _tagged_flac_with_cover_bytes(
    tmp_path: Path,
    *,
    title: str,
    artist: str,
    genre: str,
    cover_rgb: tuple[int, int, int],
) -> bytes:
    raw = _synth_audio_bytes(fmt="FLAC", duration_sec=6.0)
    flac_path = tmp_path / "tagged_input.flac"
    flac_path.write_bytes(raw)

    audio = FLAC(str(flac_path))
    audio["title"] = title
    audio["artist"] = artist
    audio["genre"] = genre
    pic = Picture()
    pic.type = 3  # Front cover
    pic.mime = "image/png"
    pic.data = _solid_png_bytes(cover_rgb, size=(48, 48))
    audio.add_picture(pic)
    audio.save()
    return flac_path.read_bytes()


def test_create_list_reopen_update_and_delete_project_lifecycle(tmp_path: Path) -> None:
    client = _make_client(tmp_path)

    health = client.get("/api/health")
    assert health.status_code == 200
    assert health.json()["status"] == "ok"

    created_resp = client.post("/api/projects", json={"name": "Midnight Synth"})
    assert created_resp.status_code == 201
    created = created_resp.json()
    project_id = created["project_id"]
    assert created["name"] == "Midnight Synth"
    assert created["status"] == "draft"
    assert created["uses_default_music_icon"] is True
    assert created["needs_cover_reminder"] is False

    list_resp = client.get("/api/projects")
    assert list_resp.status_code == 200
    listing = list_resp.json()
    assert listing["total"] == 1
    assert listing["items"][0]["project_id"] == project_id

    reopen_resp = client.get(f"/api/projects/{project_id}")
    assert reopen_resp.status_code == 200
    assert reopen_resp.json()["name"] == "Midnight Synth"

    patch_resp = client.patch(
        f"/api/projects/{project_id}",
        json={"name": "Midnight Synth v2", "track": {"title": "Midnight", "artist": "Huy"}},
    )
    assert patch_resp.status_code == 200
    patched = patch_resp.json()
    assert patched["name"] == "Midnight Synth v2"
    assert patched["track"]["title"] == "Midnight"
    assert patched["track"]["artist"] == "Huy"
    assert patched["version"] == 2

    delete_resp = client.delete(f"/api/projects/{project_id}")
    assert delete_resp.status_code == 204
    assert client.get(f"/api/projects/{project_id}").status_code == 404


def test_upload_untagged_wav_triggers_analysis_climax_and_cover_reminder_then_cover_reuse(
    tmp_path: Path,
) -> None:
    client = _make_client(tmp_path)
    project_id = client.post("/api/projects", json={}).json()["project_id"]

    wav_bytes = _synth_audio_bytes(fmt="WAV", duration_sec=12.0)
    upload_resp = client.post(
        f"/api/projects/{project_id}/assets",
        files={"audio": ("Neon Pulse - Midnight Drop.wav", wav_bytes, "audio/wav")},
    )
    assert upload_resp.status_code == 200
    proj = upload_resp.json()

    # Filename fallback metadata & auto-populated project name
    assert proj["status"] == "analyzed"
    assert proj["name"] == "Midnight Drop"
    assert proj["track"]["artist"] == "Neon Pulse"
    assert proj["track"]["title"] == "Midnight Drop"
    assert proj["track"]["metadata_source"] == "filename_fallback"
    assert proj["track"]["has_embedded_cover"] is False
    assert proj["steps"]["upload"] == "completed"
    assert proj["steps"]["analyze"] == "completed"

    # Missing cover triggers non-blocking reminder + default music icon placeholder
    assert proj["assets"]["cover_source"] == "none"
    assert proj["assets"]["background_source"] == "none"
    assert proj["uses_default_music_icon"] is True
    assert proj["needs_cover_reminder"] is True
    assert proj["cover_reminder_message"]

    # Audio overview: BPM, loudness curve, climax window in 4s-6.5s, stems reserved
    overview = proj["audio_overview"]
    assert overview is not None
    assert overview["bpm"] > 0.0
    assert 4.0 <= overview["climax"]["start_sec"] <= 6.5
    assert len(overview["loudness_curve"]) >= 32
    assert overview["stems_enabled"] is False
    assert overview["stems_available"] == []

    # Full AudioFeatures endpoint retains stems extension slot
    feat_resp = client.get(f"/api/projects/{project_id}/audio-features")
    assert feat_resp.status_code == 200
    feat_json = feat_resp.json()
    assert feat_json["stems"] == {
        "enabled": False,
        "drums": None,
        "bass": None,
        "vocals": None,
        "other": None,
    }

    # Uploading cover alone auto-reuses it as backdrop, clears reminder, updates palette
    cyan_cover = _solid_png_bytes((20, 220, 240))
    cover_resp = client.post(
        f"/api/projects/{project_id}/assets",
        files={"cover": ("cover.png", cyan_cover, "image/png")},
        data={"auto_analyze": "false"},
    )
    assert cover_resp.status_code == 200
    with_cover = cover_resp.json()
    assert with_cover["assets"]["cover_source"] == "uploaded"
    assert with_cover["assets"]["background_source"] == "cover_reuse"
    assert with_cover["uses_default_music_icon"] is False
    assert with_cover["needs_cover_reminder"] is False
    assert with_cover["cover_reminder_message"] is None
    assert with_cover["asset_urls"]["cover"] is not None
    assert with_cover["asset_urls"]["effective_background"] is not None

    # Serving effective background returns the reused cover bytes
    eff_bg_bytes = client.get(with_cover["asset_urls"]["effective_background"]).content
    assert eff_bg_bytes == cyan_cover

    # Uploading an explicit background overrides cover_reuse
    violet_bg = _solid_png_bytes((140, 30, 210))
    bg_resp = client.post(
        f"/api/projects/{project_id}/assets",
        files={"background": ("bg.png", violet_bg, "image/png")},
        data={"auto_analyze": "false"},
    )
    assert bg_resp.status_code == 200
    with_bg = bg_resp.json()
    assert with_bg["assets"]["background_source"] == "uploaded"
    assert client.get(with_bg["asset_urls"]["effective_background"]).content == violet_bg
    assert client.get(with_bg["asset_urls"]["cover"]).content == cyan_cover

    # Reopening project from historical list restores complete state
    reopened = client.get(f"/api/projects/{project_id}").json()
    assert reopened["status"] == "analyzed"
    assert reopened["assets"]["background_source"] == "uploaded"
    assert reopened["audio_overview"]["bpm"] == overview["bpm"]


def test_upload_tagged_flac_extracts_tags_and_embedded_cover_without_reminder(
    tmp_path: Path,
) -> None:
    client = _make_client(tmp_path)
    project_id = client.post("/api/projects", json={"name": "Tagged Entry"}).json()["project_id"]

    flac_bytes = _tagged_flac_with_cover_bytes(
        tmp_path,
        title="Starlight Echo",
        artist="Aoi Kaze",
        genre="Future Bass",
        cover_rgb=(250, 40, 90),
    )
    resp = client.post(
        f"/api/projects/{project_id}/assets",
        files={"audio": ("random_filename.flac", flac_bytes, "audio/flac")},
    )
    assert resp.status_code == 200
    proj = resp.json()

    assert proj["track"]["title"] == "Starlight Echo"
    assert proj["track"]["artist"] == "Aoi Kaze"
    assert proj["track"]["genre"] == "Future Bass"
    assert proj["track"]["metadata_source"] == "tags"
    assert proj["track"]["has_embedded_cover"] is True
    assert proj["assets"]["cover_source"] == "embedded"
    assert proj["assets"]["background_source"] == "cover_reuse"
    assert proj["uses_default_music_icon"] is False
    assert proj["needs_cover_reminder"] is False
    assert client.get(proj["asset_urls"]["cover"]).status_code == 200


def test_upload_rejects_unsupported_file_types_and_supports_explicit_reanalyze(
    tmp_path: Path,
) -> None:
    client = _make_client(tmp_path)
    project_id = client.post("/api/projects", json={"name": "Validation"}).json()["project_id"]

    bad_audio = client.post(
        f"/api/projects/{project_id}/assets",
        files={"audio": ("notes.txt", b"not audio", "text/plain")},
    )
    assert bad_audio.status_code == 400

    bad_image = client.post(
        f"/api/projects/{project_id}/assets",
        files={"cover": ("cover.png", b"not-a-real-png", "image/png")},
    )
    assert bad_image.status_code == 400

    # Analyzing before uploading audio returns 400
    no_audio = client.post(f"/api/projects/{project_id}/analyze")
    assert no_audio.status_code == 400

    # Upload audio without auto-analyze, then trigger explicit /analyze
    wav_bytes = _synth_audio_bytes(fmt="WAV", duration_sec=6.0)
    uploaded = client.post(
        f"/api/projects/{project_id}/assets",
        files={"audio": ("Artist X - Song Y.wav", wav_bytes, "audio/wav")},
        data={"auto_analyze": "false"},
    )
    assert uploaded.status_code == 200
    assert uploaded.json()["status"] == "assets_uploaded"
    assert uploaded.json()["audio_overview"] is None

    analyzed = client.post(f"/api/projects/{project_id}/analyze")
    assert analyzed.status_code == 200
    assert analyzed.json()["status"] == "analyzed"
    assert analyzed.json()["audio_overview"] is not None
    assert client.get(analyzed.json()["asset_urls"]["audio"]).status_code == 200


def test_single_request_audio_plus_cover_and_corrupt_audio_failure_handling(
    tmp_path: Path,
) -> None:
    client = _make_client(tmp_path)

    # 1. Single-request audio + cover upload reuses cover as backdrop and computes palette
    pid_ok = client.post("/api/projects", json={"name": "Combined Upload"}).json()["project_id"]
    wav_bytes = _synth_audio_bytes(fmt="WAV", duration_sec=6.0)
    green_cover = _solid_png_bytes((30, 230, 120))
    combined = client.post(
        f"/api/projects/{pid_ok}/assets",
        files={
            "audio": ("Kitsune - Forest Pulse.wav", wav_bytes, "audio/wav"),
            "cover": ("cover.png", green_cover, "image/png"),
        },
    )
    assert combined.status_code == 200
    proj = combined.json()
    assert proj["assets"]["cover_source"] == "uploaded"
    assert proj["assets"]["background_source"] == "cover_reuse"
    assert proj["needs_cover_reminder"] is False
    assert proj["uses_default_music_icon"] is False
    assert "#1EE678" in proj["audio_overview"]["cover_palette"]

    # 2. Corrupt audio payload returns 422 cleanly and marks analyze step failed
    pid_bad = client.post("/api/projects", json={"name": "Broken Audio"}).json()["project_id"]
    corrupt = client.post(
        f"/api/projects/{pid_bad}/assets",
        files={"audio": ("broken.mp3", b"definitely-not-valid-mp3-stream", "audio/mpeg")},
    )
    assert corrupt.status_code == 422
    after_fail = client.get(f"/api/projects/{pid_bad}").json()
    assert after_fail["steps"]["analyze"] == "failed"


def test_upload_valid_mp3_with_id3_tags_and_apic_embedded_cover(tmp_path: Path) -> None:
    wav_file = tmp_path / "src.wav"
    wav_file.write_bytes(_synth_audio_bytes(fmt="WAV", duration_sec=4.0))
    mp3_file = tmp_path / "track.mp3"
    proc = subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-i",
            str(wav_file),
            "-codec:a",
            "libmp3lame",
            "-b:a",
            "128k",
            str(mp3_file),
        ],
        capture_output=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr.decode(errors="replace")

    tags = ID3()
    tags.add(TIT2(encoding=3, text="Cyber Horizon"))
    tags.add(TPE1(encoding=3, text="Loom Synth"))
    tags.add(TCON(encoding=3, text="Synthwave"))
    tags.add(
        APIC(
            encoding=3,
            mime="image/png",
            type=3,
            desc="Cover",
            data=_solid_png_bytes((240, 40, 120), size=(48, 48)),
        )
    )
    tags.save(str(mp3_file))

    client = _make_client(tmp_path)
    pid = client.post("/api/projects", json={}).json()["project_id"]
    resp = client.post(
        f"/api/projects/{pid}/assets",
        files={"audio": ("ignored_name.mp3", mp3_file.read_bytes(), "audio/mpeg")},
    )
    assert resp.status_code == 200
    proj = resp.json()

    assert proj["name"] == "Cyber Horizon"
    assert proj["track"]["title"] == "Cyber Horizon"
    assert proj["track"]["artist"] == "Loom Synth"
    assert proj["track"]["genre"] == "Synthwave"
    assert proj["track"]["metadata_source"] == "tags"
    assert proj["assets"]["cover_source"] == "embedded"
    assert proj["assets"]["background_source"] == "cover_reuse"
    assert proj["needs_cover_reminder"] is False
    assert proj["uses_default_music_icon"] is False
    assert client.get(proj["asset_urls"]["cover"]).status_code == 200


def test_reanalyze_preserves_manual_metadata_and_replacing_audio_clears_stale_features(
    tmp_path: Path,
) -> None:
    client = _make_client(tmp_path)
    pid = client.post("/api/projects", json={"name": "Custom Project"}).json()["project_id"]

    # Initial upload & analysis
    wav_one = _synth_audio_bytes(fmt="WAV", duration_sec=6.0)
    resp1 = client.post(
        f"/api/projects/{pid}/assets",
        files={"audio": ("First Artist - First Track.wav", wav_one, "audio/wav")},
    )
    assert resp1.status_code == 200
    assert client.get(f"/api/projects/{pid}/audio-features").status_code == 200

    # User manually edits track metadata
    edited = client.patch(
        f"/api/projects/{pid}",
        json={"track": {"title": "Hand Tuned Title", "artist": "Hand Tuned Artist"}},
    )
    assert edited.status_code == 200
    assert edited.json()["track"]["metadata_source"] == "manual"

    # Re-analyzing the same audio preserves manual metadata and custom project name
    reanalyzed = client.post(f"/api/projects/{pid}/analyze")
    assert reanalyzed.status_code == 200
    assert reanalyzed.json()["name"] == "Custom Project"
    assert reanalyzed.json()["track"]["title"] == "Hand Tuned Title"
    assert reanalyzed.json()["track"]["artist"] == "Hand Tuned Artist"
    assert reanalyzed.json()["track"]["metadata_source"] == "manual"

    # Replacing audio without auto-analyze clears stale features but keeps hand-edited tags
    wav_two = _synth_audio_bytes(fmt="WAV", duration_sec=5.0)
    replaced = client.post(
        f"/api/projects/{pid}/assets",
        files={"audio": ("Second Artist - Second Track.wav", wav_two, "audio/wav")},
        data={"auto_analyze": "false"},
    )
    assert replaced.status_code == 200
    rep_json = replaced.json()
    assert rep_json["status"] == "assets_uploaded"
    assert rep_json["audio_overview"] is None
    assert rep_json["audio_features_relpath"] is None
    assert rep_json["track"]["title"] == "Hand Tuned Title"
    assert rep_json["track"]["artist"] == "Hand Tuned Artist"
    assert rep_json["track"]["metadata_source"] == "manual"
    assert rep_json["track"]["source_filename"] == "Second Artist - Second Track.wav"
    assert client.get(f"/api/projects/{pid}/audio-features").status_code == 404
