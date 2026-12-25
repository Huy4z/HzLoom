import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { App } from "./App";
import {
  DEFAULT_VISUAL_COMPONENTS,
  type EscapeHatchStatusResponse,
  type PreviewJobResponse,
  type ProjectApiClient,
  type SongProject,
} from "./api/projects";

function makeProject(): SongProject {
  return {
    schema_version: "1.0",
    project_id: "proj-src-1",
    version: 3,
    edit_version: 2,
    name: "Hand Edited Song",
    status: "analyzed",
    created_at: "2026-12-25T00:00:00Z",
    updated_at: "2026-12-25T00:00:00Z",
    archived: false,
    template_id: "cyber-hud",
    visual_components: DEFAULT_VISUAL_COMPONENTS,
    track: {
      title: "Hand Edited Song",
      artist: "Tester",
      genre: "Electronic",
      duration_sec: 120,
      sample_rate: 44100,
      channels: 2,
      has_embedded_cover: false,
      source_filename: "song.wav",
      metadata_source: "manual",
    },
    assets: {
      audio_filename: "song.wav",
      audio_relpath: "inputs/audio.wav",
      cover_filename: null,
      cover_relpath: null,
      cover_source: "none",
      background_filename: null,
      background_relpath: null,
      background_source: "none",
    },
    audio_overview: {
      bpm: 128,
      duration_sec: 120,
      fps: 60,
      num_frames: 7200,
      bands_count: 64,
      climax: {
        start_sec: 30,
        end_sec: 35,
        duration_sec: 5,
        energy_score: 0.9,
      },
      loudness_curve: [0.2, 0.8, 0.5],
      bass_curve: [0.3, 0.9, 0.4],
      cover_palette: ["#FF2244", "#38E4FF", "#101420"],
      beat_count: 256,
      stems_enabled: false,
      stems_available: [],
      analyzed_at: "2026-12-25T00:00:00Z",
    },
    audio_features_relpath: "audio_features.json",
    steps: {
      upload: "completed",
      analyze: "completed",
      ai_kickstart: "pending",
      preview: "pending",
      render: "pending",
    },
    notes_relpath: "notes.md",
    effective_background_relpath: null,
    uses_default_music_icon: true,
    needs_cover_reminder: false,
    cover_reminder_message: null,
    asset_urls: {
      audio: "/api/projects/proj-src-1/files/audio?v=3",
      cover: null,
      background: null,
      effective_background: null,
    },
  };
}

function makeCustomStatus(): EscapeHatchStatusResponse {
  return {
    project_id: "proj-src-1",
    exists: true,
    scene_blend_relpath: "scene.blend",
    scene_blend_abspath: "/tmp/projects/proj-src-1/scene.blend",
    is_custom_edited: true,
    use_custom_scene_for_render: true,
    exported_sha256: "abc",
    exported_at: "2026-12-25T00:00:00Z",
    last_detected_sha256: "def",
    last_detected_at: "2026-12-25T00:01:00Z",
    message: "已检测到手工精修",
  };
}

function makeCompletedJob(
  kind: "frame" | "clip",
  sceneSource: "workbench" | "custom_scene",
): PreviewJobResponse {
  return {
    job_id: `pj_${kind}_${sceneSource}`,
    project_id: "proj-src-1",
    kind,
    status: "completed",
    queue_position: null,
    ahead_count: 0,
    cache_key: `${kind}-${sceneSource}`,
    cache_hit: false,
    coalesced: false,
    force: false,
    source_edit_version: 2,
    scene_source: sceneSource,
    use_custom_scene: sceneSource === "custom_scene",
    width: 1280,
    height: 720,
    created_at: "2026-12-25T00:02:00Z",
    artifact: {
      kind,
      cache_key: `${kind}-${sceneSource}`,
      cache_hit: false,
      filename: kind === "frame" ? "frame_1.png" : "clip_1.mp4",
      url:
        kind === "frame"
          ? "/api/projects/proj-src-1/previews/frame_1.png"
          : "/api/projects/proj-src-1/previews/clip_1.mp4",
      width: 1280,
      height: 720,
      scene_source: sceneSource,
      elapsed_sec: 0.4,
      created_at: "2026-12-25T00:02:00Z",
    },
  };
}

describe("Shared scene source selection for preview and full export (#44)", () => {
  it("propagates explicit custom_scene and workbench choice identically to preview and render", async () => {
    const user = userEvent.setup();
    const project = makeProject();

    const submitFramePreviewJob = vi
      .fn<NonNullable<ProjectApiClient["submitFramePreviewJob"]>>()
      .mockImplementation(async (_pid, input) =>
        makeCompletedJob("frame", input?.scene_source ?? "workbench"),
      );
    const submitClipPreviewJob = vi
      .fn<NonNullable<ProjectApiClient["submitClipPreviewJob"]>>()
      .mockImplementation(async (_pid, input) =>
        makeCompletedJob("clip", input?.scene_source ?? "workbench"),
      );
    const startFullRender = vi
      .fn<NonNullable<ProjectApiClient["startFullRender"]>>()
      .mockImplementation(async (_pid, input) => ({
        project_id: "proj-src-1",
        render_state: {
          job_id: "render-src-1",
          status: "completed",
          phase: "completed",
          preset: input?.preset ?? "1080p60",
          scene_source: input?.scene_source ?? "workbench",
          width: 1920,
          height: 1080,
          fps: 60,
          total_frames: 60,
          completed_frames: 60,
          skipped_frames: 0,
          progress_pct: 100,
          stage_message: "完成",
          error: null,
          output_relpath: "output/final_1080p60.mp4",
          output_url: "/api/projects/proj-src-1/output/final_1080p60.mp4",
          frames_dir_relpath: "render/frames_1080p60",
          resumed: false,
          started_at: "2026-12-25T00:02:00Z",
          finished_at: "2026-12-25T00:02:05Z",
        },
        steps: project.steps,
        pipeline_logs: [],
      }));

    const api: ProjectApiClient = {
      listProjects: vi.fn().mockResolvedValue({ items: [project], total: 1 }),
      createProject: vi.fn(),
      getProject: vi.fn().mockResolvedValue(project),
      updateProject: vi.fn().mockResolvedValue(project),
      uploadAssets: vi.fn().mockResolvedValue(project),
      analyzeProject: vi.fn().mockResolvedValue(project),
      deleteProject: vi.fn().mockResolvedValue(undefined),
      getEscapeHatchStatus: vi.fn().mockResolvedValue(makeCustomStatus()),
      submitFramePreviewJob,
      submitClipPreviewJob,
      listPreviewJobs: vi.fn().mockResolvedValue({ items: [] }),
      startFullRender,
    };

    render(<App api={api} />);

    // Defaults to custom_scene when hand-edited scene.blend exists
    const previewSelector = (await screen.findByLabelText(
      "预览画面来源",
    )) as HTMLSelectElement;
    const renderSelector = (await screen.findByLabelText(
      "全片画面来源",
    )) as HTMLSelectElement;
    await waitFor(() => expect(previewSelector.value).toBe("custom_scene"));
    expect(renderSelector.value).toBe("custom_scene");

    // 1. Custom scene triggers frame, clip, and full render with identical custom_scene source
    await user.click(screen.getByRole("button", { name: "单帧快览" }));
    await user.click(screen.getByRole("button", { name: "局部动效预览" }));
    await user.click(screen.getByRole("button", { name: "开始全片渲染 MP4" }));

    await waitFor(() =>
      expect(submitFramePreviewJob).toHaveBeenCalledWith(
        "proj-src-1",
        expect.objectContaining({
          scene_source: "custom_scene",
          use_custom_scene: true,
        }),
      ),
    );
    expect(submitClipPreviewJob).toHaveBeenCalledWith(
      "proj-src-1",
      expect.objectContaining({
        scene_source: "custom_scene",
        use_custom_scene: true,
      }),
    );
    expect(startFullRender).toHaveBeenCalledWith(
      "proj-src-1",
      expect.objectContaining({
        scene_source: "custom_scene",
        use_custom_scene: true,
      }),
    );

    // 2. Switching to workbench in preview syncs render selector and propagates workbench to all 3
    await user.selectOptions(previewSelector, "workbench");
    expect(renderSelector.value).toBe("workbench");

    await user.click(screen.getByRole("button", { name: "单帧快览" }));
    await user.click(screen.getByRole("button", { name: "局部动效预览" }));
    await user.click(screen.getByRole("button", { name: "开始全片渲染 MP4" }));

    await waitFor(() =>
      expect(submitFramePreviewJob).toHaveBeenLastCalledWith(
        "proj-src-1",
        expect.objectContaining({
          scene_source: "workbench",
          use_custom_scene: false,
        }),
      ),
    );
    expect(submitClipPreviewJob).toHaveBeenLastCalledWith(
      "proj-src-1",
      expect.objectContaining({
        scene_source: "workbench",
        use_custom_scene: false,
      }),
    );
    expect(startFullRender).toHaveBeenLastCalledWith(
      "proj-src-1",
      expect.objectContaining({
        scene_source: "workbench",
        use_custom_scene: false,
      }),
    );
  });
});
