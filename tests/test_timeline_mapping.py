"""Unit tests for unified original-track-time to Blender-frame mapping."""

from __future__ import annotations

from dataclasses import dataclass, field

import pytest

from hzloom.timeline_mapping import (
    configure_scene_timeline_range,
    frame_index_to_track_time,
    resolve_scene_timeline_params,
    set_scene_track_time,
    track_time_to_blender_frame,
)


@dataclass
class _FakeRenderSettings:
    fps: int = 60
    fps_base: float = 1.0


@dataclass
class _FakeBlenderScene:
    render: _FakeRenderSettings = field(default_factory=_FakeRenderSettings)
    frame_start: int = 1
    frame_end: int = 250
    frame_calls: list[tuple[int, float]] = field(default_factory=list)

    def frame_set(self, frame: int, *, subframe: float = 0.0) -> None:
        self.frame_calls.append((frame, subframe))


def test_mid_track_timestamp_maps_to_identical_blender_frame_across_preview_and_full_render() -> (
    None
):
    timeline_fps = 60.0
    # Target mid-track timestamp: t = 3.0s
    single_frame = track_time_to_blender_frame(3.0, timeline_fps)

    # Clip starting at 2.0s @ 30fps -> clip frame index 30 is t = 3.0s
    clip_track_t = frame_index_to_track_time(2.0, 30, 30.0)
    clip_frame = track_time_to_blender_frame(clip_track_t, timeline_fps)

    # Full render starting at 0.0s @ 24fps -> frame index 72 is t = 3.0s
    full_24_track_t = frame_index_to_track_time(0.0, 72, 24.0)
    full_24_frame = track_time_to_blender_frame(full_24_track_t, timeline_fps)

    # Full render starting at 0.0s @ 60fps -> frame index 180 is t = 3.0s
    full_60_track_t = frame_index_to_track_time(0.0, 180, 60.0)
    full_60_frame = track_time_to_blender_frame(full_60_track_t, timeline_fps)

    assert single_frame == (181, 0.0)
    assert clip_frame == single_frame
    assert full_24_frame == single_frame
    assert full_60_frame == single_frame


def test_subframe_mapping_and_near_integer_snapping() -> None:
    # 0.5 frame offset: t = 1/60s on a 30fps timeline -> 0.5 frame after frame_start=1
    frame, subframe = track_time_to_blender_frame(1.0 / 60.0, 30.0, frame_start=1)
    assert frame == 1
    assert subframe == pytest.approx(0.5, abs=1e-6)

    # Float precision drift (e.g. 0.1 * 30 = 3.0000000000000004 or 2.9999999999999996) snaps cleanly
    snapped_frame, snapped_sub = track_time_to_blender_frame(0.1 * 3.0, 30.0, frame_start=1)
    assert snapped_frame == 10
    assert snapped_sub == 0.0

    # Custom frame_start and fps_base (e.g. 29.97fps -> 30 / 1.001)
    ntsc_frame, ntsc_sub = track_time_to_blender_frame(1.001, 30.0, fps_base=1.001, frame_start=10)
    assert ntsc_frame == 40
    assert ntsc_sub == 0.0


def test_scene_timeline_helpers_apply_frame_set_and_range() -> None:
    scene = _FakeBlenderScene(render=_FakeRenderSettings(fps=24, fps_base=1.0), frame_start=1)
    timeline_fps, frame_start = resolve_scene_timeline_params(scene, fallback_fps=60)
    assert timeline_fps == pytest.approx(24.0)
    assert frame_start == 1

    end_frame = configure_scene_timeline_range(scene, duration_sec=5.0, timeline_fps=timeline_fps)
    assert end_frame == 120
    assert scene.frame_start == 1
    assert scene.frame_end == 120

    mapped = set_scene_track_time(scene, 2.5, timeline_fps, frame_start=frame_start)
    assert mapped == (61, 0.0)
    assert scene.frame_calls == [(61, 0.0)]
