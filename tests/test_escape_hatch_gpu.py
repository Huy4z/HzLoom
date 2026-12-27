"""Real Blender 5.x GPU + FFmpeg NVENC smoke test for BlenderEscapeHatch (Issue #16)."""

from __future__ import annotations

import io
import math
import subprocess
import time
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf
from PIL import Image

from hzloom.blender_env import build_nvidia_gpu_env, find_blender_executable
from hzloom.escape_hatch_service import EscapeHatchService, compute_file_sha256
from hzloom.ffmpeg_encoder import probe_media, validate_mp4_spec
from hzloom.gpu_queue import SharedGpuQueue
from hzloom.preview_models import ClipPreviewRequest, FramePreviewRequest
from hzloom.preview_service import PreviewService
from hzloom.project_models import CreateProjectRequest, UpdateProjectRequest
from hzloom.project_service import ProjectService, UploadedPayload
from hzloom.project_store import FilesystemProjectStore
from hzloom.render_service import FullRenderRequest, RenderService


def _synth_wav_bytes(duration_sec: float = 1.0, sr: int = 44100) -> bytes:
    n_samples = int(sr * duration_sec)
    t = np.arange(n_samples, dtype=np.float64) / sr
    sig = 0.28 * np.sin(2.0 * math.pi * 110.0 * t) + 0.15 * np.sin(2.0 * math.pi * 440.0 * t)
    stereo = np.stack([sig, sig], axis=-1).astype(np.float32)
    buf = io.BytesIO()
    sf.write(buf, stereo, sr, format="WAV", subtype="PCM_16")
    return buf.getvalue()


_MANUAL_EDIT_SCRIPT = """
import bpy

# Simulate creator manually adding a bright green emissive plane in Blender GUI
bpy.ops.mesh.primitive_plane_add(size=8.0, location=(0.0, 0.0, 1.5))
plane = bpy.context.active_object
plane.name = "HZ_Manual_Creator_Overlay"

mat = bpy.data.materials.new("HZ_Manual_Green_Mat")
mat.use_nodes = True
nt = mat.node_tree
nt.nodes.clear()
emit = nt.nodes.new("ShaderNodeEmission")
emit.inputs["Color"].default_value = (0.0, 1.0, 0.0, 1.0)
emit.inputs["Strength"].default_value = 3.5
out = nt.nodes.new("ShaderNodeOutputMaterial")
nt.links.new(emit.outputs["Emission"], out.inputs["Surface"])
plane.data.materials.append(mat)

bpy.ops.wm.save_as_mainfile(filepath=bpy.data.filepath)
"""


@pytest.mark.gpu
def test_escape_hatch_manual_blender_edit_preserved_in_final_mp4(tmp_path: Path) -> None:
    store = FilesystemProjectStore(tmp_path / "projects")
    project_service = ProjectService(store=store)
    escape_service = EscapeHatchService(store=store)
    render_service = RenderService(store=store)

    created = project_service.create_project(
        CreateProjectRequest(name="Escape GPU Smoke", template_id="cyber-hud")
    )
    pid = created.project_id
    project_service.upload_assets(
        pid,
        audio=UploadedPayload(filename="smoke.wav", data=_synth_wav_bytes(1.0)),
        auto_analyze=True,
    )

    # 1. Export real standalone scene.blend
    exported = escape_service.export_scene(pid)
    assert exported.exists is True
    assert exported.is_custom_edited is False
    assert exported.scene_blend_abspath is not None
    blend_path = Path(exported.scene_blend_abspath)
    assert blend_path.is_file()

    # 2. Simulate creator manually editing scene.blend in Blender and saving
    edit_script = tmp_path / "manual_edit.py"
    edit_script.write_text(_MANUAL_EDIT_SCRIPT, encoding="utf-8")
    blender_exe = find_blender_executable()
    proc = subprocess.run(
        [
            blender_exe,
            "--background",
            str(blend_path),
            "--python-exit-code",
            "1",
            "--python",
            str(edit_script),
        ],
        env=build_nvidia_gpu_env(),
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert proc.returncode == 0, f"Manual Blender edit failed:\n{proc.stderr}\n{proc.stdout}"

    # 3. Verify EscapeHatchService detects manual edit automatically
    status = escape_service.get_status(pid)
    assert status.is_custom_edited is True
    assert status.use_custom_scene_for_render is True

    # 4. Render full MP4 through unified RenderService queue (automatically uses custom scene.blend)
    render_service.start_render(
        pid,
        FullRenderRequest(preset="1080p30", width=640, height=360, fps=24, resume=True),
    )
    deadline = time.monotonic() + 180.0
    final_status = None
    while time.monotonic() < deadline:
        job = render_service.get_render_status(pid)
        if job.render_state.status in {"completed", "failed", "cancelled"}:
            final_status = job
            break
        time.sleep(0.25)
    assert final_status is not None, "Full render timed out"
    assert final_status.render_state.status == "completed", final_status.render_state.error
    assert final_status.render_state.output_relpath is not None

    output_mp4 = store.resolve_asset_path(pid, final_status.render_state.output_relpath)
    assert output_mp4.is_file()

    # 5. Verify MP4 encoding & BT.709 metadata
    info = probe_media(output_mp4)
    validate_mp4_spec(
        info,
        expected_width=640,
        expected_height=360,
        expected_fps=24,
        expected_duration_sec=1.0,
    )

    # 6. Extract a frame from the final MP4 and assert the manual green edit is preserved!
    extracted_png = tmp_path / "extracted_frame.png"
    ff = subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-ss",
            "0.2",
            "-i",
            str(output_mp4),
            "-frames:v",
            "1",
            str(extracted_png),
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert ff.returncode == 0 and extracted_png.is_file(), ff.stderr
    with Image.open(extracted_png) as img:
        rgb = np.asarray(img.convert("RGB"), dtype=np.float32)
    h, w, _ = rgb.shape
    center = rgb[h // 3 : (2 * h) // 3, w // 3 : (2 * w) // 3, :]
    mean_r = float(np.mean(center[:, :, 0]))
    mean_g = float(np.mean(center[:, :, 1]))
    mean_b = float(np.mean(center[:, :, 2]))
    assert mean_g > 150.0 and mean_g > mean_r + 60.0 and mean_g > mean_b + 60.0, (
        f"Manual green edit was not preserved in final MP4 center pixels: "
        f"R={mean_r:.1f}, G={mean_g:.1f}, B={mean_b:.1f}"
    )


_ANIMATED_KEYFRAME_SCRIPT = """
import bpy

bpy.ops.mesh.primitive_plane_add(size=2.6, location=(-5.0, 0.0, 2.0))
plane = bpy.context.active_object
plane.name = "HZ_Manual_Keyframe_Marker"

mat = bpy.data.materials.new("HZ_Manual_Keyframe_Green")
mat.use_nodes = True
nt = mat.node_tree
nt.nodes.clear()
emit = nt.nodes.new("ShaderNodeEmission")
emit.inputs["Color"].default_value = (0.0, 1.0, 0.0, 1.0)
emit.inputs["Strength"].default_value = 4.0
out = nt.nodes.new("ShaderNodeOutputMaterial")
nt.links.new(emit.outputs["Emission"], out.inputs["Surface"])
plane.data.materials.append(mat)

# Keyframe left at frame 1 (t=0.0s @ 60fps), right at frame 91 (t=1.5s @ 60fps)
plane.location = (-5.0, 0.0, 2.0)
plane.keyframe_insert(data_path="location", frame=1)
plane.location = (5.0, 0.0, 2.0)
plane.keyframe_insert(data_path="location", frame=91)
plane.location = (5.0, 0.0, 2.0)
plane.keyframe_insert(data_path="location", frame=151)

bpy.context.preferences.filepaths.save_version = 0
bpy.ops.wm.save_as_mainfile(filepath=bpy.data.filepath)
"""


def _synth_two_tone_wav_bytes(sr: int = 44100) -> bytes:
    """2.5s WAV: 220Hz in [0.0, 1.0) and 880Hz in [1.0, 2.5] to verify clip audio start seek."""
    n = int(sr * 2.5)
    t = np.arange(n, dtype=np.float64) / sr
    freq = np.where(t < 1.0, 220.0, 880.0)
    phase = 2.0 * math.pi * np.cumsum(freq) / sr
    sig = (0.35 * np.sin(phase)).astype(np.float32)
    buf = io.BytesIO()
    sf.write(buf, np.stack([sig, sig], axis=-1), sr, format="WAV", subtype="PCM_16")
    return buf.getvalue()


def _extract_mp4_frame_index(mp4_path: Path, frame_index: int, out_png: Path) -> np.ndarray:
    proc = subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-i",
            str(mp4_path),
            "-vf",
            f"select=eq(n\\,{frame_index})",
            "-vsync",
            "0",
            "-frames:v",
            "1",
            str(out_png),
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert proc.returncode == 0 and out_png.is_file(), proc.stderr
    with Image.open(out_png) as img:
        return np.asarray(img.convert("RGB"), dtype=np.float32)


def _measure_mp4_dominant_audio_hz(mp4_path: Path, tmp_wav: Path) -> float:
    proc = subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-i",
            str(mp4_path),
            "-vn",
            "-ac",
            "1",
            "-ar",
            "16000",
            str(tmp_wav),
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert proc.returncode == 0 and tmp_wav.is_file(), proc.stderr
    samples, sr = sf.read(str(tmp_wav), dtype="float32")
    window = samples[int(sr * 0.1) : int(sr * 0.8)]
    spectrum = np.abs(np.fft.rfft(window))
    freqs = np.fft.rfftfreq(len(window), d=1.0 / sr)
    return float(freqs[int(np.argmax(spectrum))])


def _run_blender_script(blend_path: Path, script_path: Path) -> None:
    proc = subprocess.run(
        [
            find_blender_executable(),
            "--background",
            str(blend_path),
            "--python-exit-code",
            "1",
            "--python",
            str(script_path),
        ],
        env=build_nvidia_gpu_env(),
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert proc.returncode == 0, f"Blender edit failed:\n{proc.stderr}\n{proc.stdout}"


def _wait_gpu_render_complete(render_service: RenderService, pid: str) -> str:
    deadline = time.monotonic() + 180.0
    while time.monotonic() < deadline:
        job = render_service.get_render_status(pid)
        if job.render_state.status in {"completed", "failed", "cancelled"}:
            assert job.render_state.status == "completed", job.render_state.error
            assert job.render_state.frames_dir_relpath is not None
            return job.render_state.frames_dir_relpath
        time.sleep(0.25)
    raise AssertionError("GPU full render timed out")


def _load_rgb(path: Path) -> np.ndarray:
    with Image.open(path) as img:
        return np.asarray(img.convert("RGB"), dtype=np.float32)


def _setup_animated_custom_scene_project(
    tmp_path: Path,
) -> tuple[FilesystemProjectStore, PreviewService, RenderService, str, Path, str]:
    store = FilesystemProjectStore(tmp_path / "projects")
    gpu_queue = SharedGpuQueue()
    proj_svc = ProjectService(store=store)
    eh_svc = EscapeHatchService(store=store, gpu_queue=gpu_queue)
    prev_svc = PreviewService(store=store, gpu_queue=gpu_queue)
    render_svc = RenderService(store=store, gpu_queue=gpu_queue)

    pid = proj_svc.create_project(
        CreateProjectRequest(name="Keyframe Align GPU", template_id="cyber-hud")
    ).project_id
    proj_svc.upload_assets(
        pid,
        audio=UploadedPayload(filename="two_tone.wav", data=_synth_two_tone_wav_bytes()),
        auto_analyze=True,
    )
    exported = eh_svc.export_scene(pid)
    assert exported.scene_blend_abspath is not None
    blend_path = Path(exported.scene_blend_abspath)
    script = tmp_path / "animate_marker.py"
    script.write_text(_ANIMATED_KEYFRAME_SCRIPT, encoding="utf-8")
    _run_blender_script(blend_path, script)
    assert eh_svc.get_status(pid).is_custom_edited is True
    sha_before = compute_file_sha256(blend_path)

    mutated_vc = store.get(pid).visual_components.model_copy(deep=True)
    mutated_vc.spectrum.style = "bars"
    mutated_vc.effects.bloom_intensity = 0.0
    proj_svc.update_project(pid, UpdateProjectRequest(visual_components=mutated_vc))
    return store, prev_svc, render_svc, pid, blend_path, sha_before


@pytest.mark.gpu
def test_custom_scene_keyframe_alignment_audio_seek_and_workbench_isolation(
    tmp_path: Path,
) -> None:
    store, prev_svc, render_svc, pid, blend_path, sha_before = _setup_animated_custom_scene_project(
        tmp_path
    )
    frame_art = prev_svc.render_frame_preview(
        pid,
        FramePreviewRequest(frame_time_sec=1.5, width=640, height=360, scene_source="custom_scene"),
    )
    clip_art = prev_svc.render_clip_preview(
        pid,
        ClipPreviewRequest(
            start_sec=1.0,
            duration_sec=1.0,
            width=640,
            height=360,
            fps=24,
            scene_source="custom_scene",
        ),
    )
    render_svc.start_render(
        pid,
        FullRenderRequest(
            preset="1080p30", width=640, height=360, fps=24, scene_source="custom_scene"
        ),
    )
    frames_rel = _wait_gpu_render_complete(render_svc, pid)

    single_rgb = _load_rgb(store.resolve_asset_path(pid, f"previews/{frame_art.filename}"))
    full_t15_rgb = _load_rgb(store.resolve_asset_path(pid, f"{frames_rel}/frame_00037.png"))
    full_t0_rgb = _load_rgb(store.resolve_asset_path(pid, f"{frames_rel}/frame_00001.png"))
    clip_mp4 = store.resolve_asset_path(pid, f"previews/{clip_art.filename}")
    clip_t15_rgb = _extract_mp4_frame_index(clip_mp4, 12, tmp_path / "clip_t15.png")

    assert float(np.mean(np.abs(single_rgb - full_t15_rgb))) < 2.0
    assert float(np.mean(np.abs(clip_t15_rgb - single_rgb))) < 8.0
    assert float(np.mean(np.abs(full_t15_rgb - full_t0_rgb))) > 12.0

    dominant_hz = _measure_mp4_dominant_audio_hz(clip_mp4, tmp_path / "clip_audio.wav")
    assert 850.0 <= dominant_hz <= 910.0, f"Expected ~880Hz clip audio, got {dominant_hz:.1f}Hz"

    wb_art = prev_svc.render_frame_preview(
        pid,
        FramePreviewRequest(frame_time_sec=1.5, width=640, height=360, scene_source="workbench"),
    )
    wb_rgb = _load_rgb(store.resolve_asset_path(pid, f"previews/{wb_art.filename}"))
    assert float(np.mean(np.abs(wb_rgb - single_rgb))) > 12.0
    assert compute_file_sha256(blend_path) == sha_before


@pytest.mark.gpu
def test_async_png_matches_animated_custom_scene_and_legacy_encode_only(tmp_path: Path) -> None:
    from hzloom.render_speedup_policy import RenderSpeedupPolicy

    store, _, legacy, pid, blend, digest = _setup_animated_custom_scene_project(tmp_path)
    candidate = RenderService(
        store=store,
        speedup_policy=RenderSpeedupPolicy(
            allow_benchmark_overrides=True, benchmark_execution_mode="async_png"
        ),
    )
    request = FullRenderRequest(
        preset="1080p30", width=640, height=360, fps=24, scene_source="custom_scene", resume=False
    )
    legacy.start_render(pid, request)
    original = _wait_gpu_render_complete(legacy, pid)
    indices = (1, 13, 37, 49)
    reference = [
        _load_rgb(store.resolve_asset_path(pid, f"{original}/frame_{i:05}.png")) for i in indices
    ]
    candidate.start_render(pid, request)
    actual = _wait_gpu_render_complete(candidate, pid)
    for i, pixels in zip(indices, reference, strict=True):
        np.testing.assert_array_equal(
            _load_rgb(store.resolve_asset_path(pid, f"{actual}/frame_{i:05}.png")), pixels
        )
    legacy.start_render(pid, request.model_copy(update={"encode_only": True, "resume": True}))
    assert _wait_gpu_render_complete(legacy, pid) == actual
    assert compute_file_sha256(blend) == digest
