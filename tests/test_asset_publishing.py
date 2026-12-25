"""Seam tests for staged asset publishing, failure rollback, and stale analysis (#39)."""

from __future__ import annotations

import io
import math
import threading
from pathlib import Path

import numpy as np
import soundfile as sf
from fastapi.testclient import TestClient
from PIL import Image

from hzloom.api import create_app
from hzloom.llm_settings import FilesystemLlmSettingsStore
from hzloom.models import AudioFeatures, AudioStemsExtension, ClimaxWindow, TrackMetadata
from hzloom.project_store import FilesystemProjectStore


def _sample_features(*, title: str = "Track V1", bpm: float = 120.0) -> AudioFeatures:
    return AudioFeatures(
        fps=60,
        num_frames=4,
        bands_count=8,
        metadata=TrackMetadata(
            title=title,
            artist="Artist",
            genre="Electronic",
            duration_sec=6.0,
            sample_rate=44100,
            channels=2,
            has_embedded_cover=False,
            source_filename=f"{title}.wav",
            metadata_source="filename_fallback",
        ),
        bpm=bpm,
        beat_times=[0.5, 1.0],
        climax=ClimaxWindow(start_sec=1.0, end_sec=3.0, duration_sec=2.0, energy_score=0.8),
        loudness=[0.2, 0.4, 0.8, 0.6],
        sub_bass=[0.1, 0.3, 0.7, 0.5],
        bass=[0.2, 0.4, 0.7, 0.5],
        mids=[0.2, 0.3, 0.6, 0.4],
        highs=[0.1, 0.2, 0.5, 0.3],
        onset_strength=[0.0, 0.5, 0.8, 0.2],
        fft_bands=[[0.2] * 8 for _ in range(4)],
        fft_peaks=[[0.3] * 8 for _ in range(4)],
        cover_palette=["#FF2244", "#38E4FF", "#101420"],
        stems=AudioStemsExtension(),
    )


def _wav_bytes(*, freq: float = 440.0, duration_sec: float = 3.0) -> bytes:
    sr = 22050
    t = np.arange(int(sr * duration_sec), dtype=np.float64) / sr
    sig = (0.3 * np.sin(2.0 * math.pi * freq * t)).astype(np.float32)
    stereo = np.stack([sig, sig], axis=-1)
    buf = io.BytesIO()
    sf.write(buf, stereo, sr, format="WAV", subtype="PCM_16")
    return buf.getvalue()


def _png_bytes(rgb: tuple[int, int, int]) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (32, 32), color=rgb).save(buf, format="PNG")
    return buf.getvalue()


class _FailOnNthAssetWriteStore(FilesystemProjectStore):
    """Controllable store that aborts the Nth save_asset_bytes call to simulate write failure."""

    def __init__(self, root_dir: Path, fail_on_call: int) -> None:
        super().__init__(root_dir)
        self._fail_on_call = fail_on_call
        self._write_calls = 0

    def save_asset_bytes(self, project_id: str, relpath: str, data: bytes) -> Path:
        self._write_calls += 1
        if self._write_calls == self._fail_on_call:
            raise OSError("Simulated write interruption mid-upload")
        return super().save_asset_bytes(project_id, relpath, data)


def test_failed_audio_replacement_analysis_keeps_previous_valid_project_and_assets(
    tmp_path: Path,
) -> None:
    root = tmp_path / "projects"
    client = TestClient(
        create_app(
            store=FilesystemProjectStore(root),
            llm_settings_store=FilesystemLlmSettingsStore(tmp_path / "cfg"),
        )
    )
    pid = client.post("/api/projects", json={"name": "Original Song"}).json()["project_id"]

    audio_v1, cover_v1 = _wav_bytes(freq=440.0), _png_bytes((20, 200, 240))
    ok = client.post(
        f"/api/projects/{pid}/assets",
        files={
            "audio": ("Artist One - Track One.wav", audio_v1, "audio/wav"),
            "cover": ("cover_v1.png", cover_v1, "image/png"),
        },
    )
    assert ok.status_code == 200
    before = ok.json()
    before_features = client.get(f"/api/projects/{pid}/audio-features").json()

    failed = client.post(
        f"/api/projects/{pid}/assets",
        files={
            "audio": ("broken.mp3", b"corrupt-audio-stream", "audio/mpeg"),
            "cover": ("cover_v2.png", _png_bytes((250, 20, 20)), "image/png"),
        },
    )
    assert failed.status_code == 422

    after = client.get(f"/api/projects/{pid}").json()
    assert after["status"] == "analyzed"
    assert after["assets"]["audio_relpath"] == before["assets"]["audio_relpath"]
    assert after["assets"]["cover_relpath"] == before["assets"]["cover_relpath"]
    assert after["audio_features_relpath"] == before["audio_features_relpath"]
    assert client.get(after["asset_urls"]["audio"]).content == audio_v1
    assert client.get(after["asset_urls"]["cover"]).content == cover_v1
    assert client.get(f"/api/projects/{pid}/audio-features").json() == before_features


def test_write_interruption_during_replacement_keeps_previous_references_readable(
    tmp_path: Path,
) -> None:
    root = tmp_path / "projects"
    store = _FailOnNthAssetWriteStore(root, fail_on_call=4)
    app = create_app(store=store, llm_settings_store=FilesystemLlmSettingsStore(tmp_path / "cfg"))
    client = TestClient(app, raise_server_exceptions=False)
    pid = client.post("/api/projects", json={"name": "Disk Fault"}).json()["project_id"]

    audio_v1, cover_v1 = _wav_bytes(freq=330.0), _png_bytes((10, 180, 90))
    first = client.post(
        f"/api/projects/{pid}/assets",
        files={
            "audio": ("V1.wav", audio_v1, "audio/wav"),
            "cover": ("v1.png", cover_v1, "image/png"),
        },
    )
    assert first.status_code == 200
    before = first.json()

    interrupted = client.post(
        f"/api/projects/{pid}/assets",
        files={
            "audio": ("V2.wav", _wav_bytes(freq=660.0), "audio/wav"),
            "cover": ("v2.png", _png_bytes((220, 30, 80)), "image/png"),
        },
        data={"auto_analyze": "false"},
    )
    assert interrupted.status_code == 500

    reopened_client = TestClient(
        create_app(
            store=FilesystemProjectStore(root),
            llm_settings_store=FilesystemLlmSettingsStore(tmp_path / "cfg"),
        )
    )
    reopened = reopened_client.get(f"/api/projects/{pid}").json()
    assert reopened["assets"]["audio_relpath"] == before["assets"]["audio_relpath"]
    assert reopened["assets"]["cover_relpath"] == before["assets"]["cover_relpath"]
    assert reopened_client.get(reopened["asset_urls"]["audio"]).content == audio_v1
    assert reopened_client.get(reopened["asset_urls"]["cover"]).content == cover_v1
    assert reopened_client.get(f"/api/projects/{pid}/audio-features").status_code == 200


def test_failed_reanalysis_preserves_previous_committed_audio_features(tmp_path: Path) -> None:
    root = tmp_path / "projects"
    should_fail = {"flag": False}

    def _analyzer(audio_path: Path, **_kwargs: object) -> AudioFeatures:
        if should_fail["flag"]:
            raise RuntimeError("transient analyzer failure")
        return _sample_features(title="Stable V1", bpm=128.0)

    client = TestClient(
        create_app(
            store=FilesystemProjectStore(root),
            analyzer=_analyzer,
            llm_settings_store=FilesystemLlmSettingsStore(tmp_path / "cfg"),
        )
    )
    pid = client.post("/api/projects", json={"name": "Reanalyze Guard"}).json()["project_id"]
    first = client.post(
        f"/api/projects/{pid}/assets",
        files={"audio": ("Stable V1.wav", _wav_bytes(), "audio/wav")},
    )
    assert first.status_code == 200
    v1_relpath = first.json()["audio_features_relpath"]

    should_fail["flag"] = True
    assert client.post(f"/api/projects/{pid}/analyze").status_code == 422

    after = client.get(f"/api/projects/{pid}").json()
    assert after["audio_features_relpath"] == v1_relpath
    assert after["status"] == "analyzed"
    assert after["steps"]["analyze"] == "completed"
    assert client.get(f"/api/projects/{pid}/audio-features").json()["bpm"] == 128.0


def test_delayed_old_analysis_does_not_register_onto_swapped_audio_or_clobber_in_use_file(
    tmp_path: Path,
) -> None:
    store = FilesystemProjectStore(tmp_path / "projects")
    started, release = threading.Event(), threading.Event()
    observed_bytes: list[bytes] = []

    def _delayed_analyzer(audio_path: Path, **_kwargs: object) -> AudioFeatures:
        started.set()
        assert release.wait(timeout=5.0)
        observed_bytes.append(audio_path.read_bytes())
        return _sample_features(title="Old Audio A", bpm=99.0)

    client = TestClient(
        create_app(
            store=store,
            analyzer=_delayed_analyzer,
            llm_settings_store=FilesystemLlmSettingsStore(tmp_path / "cfg"),
        )
    )
    pid = client.post("/api/projects", json={"name": "Race Track"}).json()["project_id"]
    audio_a, audio_b = _wav_bytes(freq=220.0), _wav_bytes(freq=880.0)
    up_a = client.post(
        f"/api/projects/{pid}/assets",
        files={"audio": ("Audio A.wav", audio_a, "audio/wav")},
        data={"auto_analyze": "false"},
    )
    audio_a_rel = up_a.json()["assets"]["audio_relpath"]
    audio_a_path = store.resolve_asset_path(pid, audio_a_rel)

    stale_status: list[int] = []
    thread = threading.Thread(
        target=lambda: stale_status.append(client.post(f"/api/projects/{pid}/analyze").status_code)
    )
    thread.start()
    assert started.wait(timeout=5.0)

    up_b = client.post(
        f"/api/projects/{pid}/assets",
        files={"audio": ("Audio B.wav", audio_b, "audio/wav")},
        data={"auto_analyze": "false"},
    )
    assert up_b.status_code == 200
    audio_b_rel = up_b.json()["assets"]["audio_relpath"]
    assert audio_b_rel != audio_a_rel and audio_a_path.read_bytes() == audio_a

    release.set()
    thread.join(timeout=5.0)
    assert stale_status == [409] and observed_bytes == [audio_a] and not audio_a_path.exists()

    current = client.get(f"/api/projects/{pid}").json()
    assert current["assets"]["audio_relpath"] == audio_b_rel
    assert current["status"] == "assets_uploaded" and current["audio_features_relpath"] is None
    assert client.get(f"/api/projects/{pid}/audio-features").status_code == 404
    assert client.get(current["asset_urls"]["audio"]).content == audio_b


def test_delayed_old_analysis_does_not_overwrite_newly_analyzed_audio_features(
    tmp_path: Path,
) -> None:
    store = FilesystemProjectStore(tmp_path / "projects")
    started, release = threading.Event(), threading.Event()
    calls = {"count": 0}

    def _analyzer(audio_path: Path, **_kwargs: object) -> AudioFeatures:
        calls["count"] += 1
        if calls["count"] == 1:
            started.set()
            assert release.wait(timeout=5.0)
            return _sample_features(title="Stale A", bpm=90.0)
        return _sample_features(title="Fresh B", bpm=142.0)

    client = TestClient(
        create_app(
            store=store,
            analyzer=_analyzer,
            llm_settings_store=FilesystemLlmSettingsStore(tmp_path / "cfg"),
        )
    )
    pid = client.post("/api/projects", json={"name": "Race Auto"}).json()["project_id"]
    client.post(
        f"/api/projects/{pid}/assets",
        files={"audio": ("A.wav", _wav_bytes(freq=220.0), "audio/wav")},
        data={"auto_analyze": "false"},
    )

    stale_status: list[int] = []
    thread = threading.Thread(
        target=lambda: stale_status.append(client.post(f"/api/projects/{pid}/analyze").status_code)
    )
    thread.start()
    assert started.wait(timeout=5.0)

    up_b = client.post(
        f"/api/projects/{pid}/assets",
        files={"audio": ("B.wav", _wav_bytes(freq=880.0), "audio/wav")},
        data={"auto_analyze": "true"},
    )
    assert up_b.status_code == 200
    assert up_b.json()["audio_overview"]["bpm"] == 142.0

    release.set()
    thread.join(timeout=5.0)
    assert stale_status == [409]
    assert client.get(f"/api/projects/{pid}/audio-features").json()["bpm"] == 142.0


def test_concurrent_analyze_calls_on_same_audio_reject_stale_completion(tmp_path: Path) -> None:
    store = FilesystemProjectStore(tmp_path / "projects")
    started, release = threading.Event(), threading.Event()
    calls = {"count": 0}

    def _analyzer(audio_path: Path, **_kwargs: object) -> AudioFeatures:
        calls["count"] += 1
        if calls["count"] == 1:
            started.set()
            assert release.wait(timeout=5.0)
            return _sample_features(title="Slow Run", bpm=95.0)
        return _sample_features(title="Fast Run", bpm=138.0)

    client = TestClient(
        create_app(
            store=store,
            analyzer=_analyzer,
            llm_settings_store=FilesystemLlmSettingsStore(tmp_path / "cfg"),
        )
    )
    pid = client.post("/api/projects", json={"name": "Same Audio Race"}).json()["project_id"]
    client.post(
        f"/api/projects/{pid}/assets",
        files={"audio": ("Track.wav", _wav_bytes(), "audio/wav")},
        data={"auto_analyze": "false"},
    )

    slow_status: list[int] = []
    thread = threading.Thread(
        target=lambda: slow_status.append(client.post(f"/api/projects/{pid}/analyze").status_code)
    )
    thread.start()
    assert started.wait(timeout=5.0)

    fast = client.post(f"/api/projects/{pid}/analyze")
    assert fast.status_code == 200
    assert fast.json()["audio_overview"]["bpm"] == 138.0

    release.set()
    thread.join(timeout=5.0)
    assert slow_status == [409]
    assert client.get(f"/api/projects/{pid}/audio-features").json()["bpm"] == 138.0
