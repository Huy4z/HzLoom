import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { App } from "./App";
import {
  DEFAULT_VISUAL_COMPONENTS,
  type EscapeHatchStatusResponse,
  type ProjectApiClient,
  type SongProject,
} from "./api/projects";

function makeProject(): SongProject {
  return {
    schema_version: "1.0",
    project_id: "proj-eh-1",
    version: 2,
    name: "Escape Track",
    status: "analyzed",
    created_at: "2026-12-23T00:00:00Z",
    updated_at: "2026-12-23T00:00:00Z",
    archived: false,
    template_id: "cyber-hud",
    visual_components: DEFAULT_VISUAL_COMPONENTS,
    track: {
      title: "Escape Track",
      artist: "Tester",
      genre: "Electronic",
      duration_sec: 120,
      sample_rate: 44100,
      channels: 2,
      has_embedded_cover: false,
      source_filename: "escape.wav",
      metadata_source: "filename_fallback",
    },
    assets: {
      audio_filename: "escape.wav",
      audio_relpath: "assets/escape.wav",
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
      climax: { start_sec: 30, end_sec: 35, duration_sec: 5, energy_score: 0.9 },
      loudness_curve: [0.2, 0.8, 0.5],
      bass_curve: [0.3, 0.9, 0.4],
      cover_palette: ["#FF2244", "#38E4FF", "#101420"],
      beat_count: 256,
      stems_enabled: false,
      stems_available: [],
      analyzed_at: "2026-12-23T00:00:00Z",
    },
    audio_features_relpath: "analysis/audio_features.json",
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
      audio: "/api/projects/proj-eh-1/files/audio?v=2",
      cover: null,
      background: null,
      effective_background: null,
    },
  };
}

function makeStatus(overrides: Partial<EscapeHatchStatusResponse> = {}): EscapeHatchStatusResponse {
  return {
    project_id: "proj-eh-1",
    exists: false,
    scene_blend_relpath: null,
    scene_blend_abspath: null,
    is_custom_edited: false,
    use_custom_scene_for_render: false,
    exported_sha256: null,
    exported_at: null,
    last_detected_sha256: null,
    last_detected_at: null,
    message: "尚未导出独立 Blender 工程",
    ...overrides,
  };
}

describe("Blender Escape Hatch UI flow (#16)", () => {
  it("supports export, custom-edit protection, custom render, and explicit reassemble", async () => {
    const user = userEvent.setup();
    const project = makeProject();

    const getEscapeHatchStatus = vi
      .fn<NonNullable<ProjectApiClient["getEscapeHatchStatus"]>>()
      .mockResolvedValueOnce(makeStatus())
      .mockResolvedValueOnce(
        makeStatus({
          exists: true,
          scene_blend_relpath: "scene.blend",
          scene_blend_abspath: "/tmp/projects/proj-eh-1/scene.blend",
          is_custom_edited: true,
          use_custom_scene_for_render: true,
          message: "已检测到手工精修",
        }),
      );

    const exportEscapeHatchScene = vi
      .fn<NonNullable<ProjectApiClient["exportEscapeHatchScene"]>>()
      .mockResolvedValue(
        makeStatus({
          exists: true,
          scene_blend_relpath: "scene.blend",
          scene_blend_abspath: "/tmp/projects/proj-eh-1/scene.blend",
          is_custom_edited: false,
          message: "已完成导出独立 Blender 工程",
        }),
      );

    const openEscapeHatchScene = vi
      .fn<NonNullable<ProjectApiClient["openEscapeHatchScene"]>>()
      .mockResolvedValue({
        project_id: "proj-eh-1",
        opened: true,
        scene_blend_abspath: "/tmp/projects/proj-eh-1/scene.blend",
        message: "已在本地 Blender 中打开 scene.blend",
      });

    const reassembleEscapeHatchScene = vi
      .fn<NonNullable<ProjectApiClient["reassembleEscapeHatchScene"]>>()
      .mockResolvedValue(
        makeStatus({
          exists: true,
          scene_blend_relpath: "scene.blend",
          scene_blend_abspath: "/tmp/projects/proj-eh-1/scene.blend",
          is_custom_edited: false,
          use_custom_scene_for_render: false,
          message: "已完成按 Web 参数重新装配",
        }),
      );

    const startFullRender = vi
      .fn<NonNullable<ProjectApiClient["startFullRender"]>>()
      .mockResolvedValue({
        project_id: "proj-eh-1",
        render_state: {
          job_id: "render-1",
          status: "completed",
          preset: "1080p60",
          width: 1920,
          height: 1080,
          fps: 60,
          total_frames: 60,
          completed_frames: 60,
          skipped_frames: 0,
          progress_pct: 100,
          stage_message: "全片 MP4 渲染完成",
          error: null,
          output_relpath: "output/final_1080p60.mp4",
          output_url: "/api/projects/proj-eh-1/output/final_1080p60.mp4",
          frames_dir_relpath: "render/frames_1080p60",
          resumed: false,
          started_at: "2026-12-23T00:00:00Z",
          finished_at: "2026-12-23T00:00:10Z",
        },
        steps: project.steps,
        pipeline_logs: [],
      });

    const api: ProjectApiClient = {
      listProjects: vi.fn().mockResolvedValue({ items: [project], total: 1 }),
      createProject: vi.fn(),
      getProject: vi.fn().mockResolvedValue(project),
      updateProject: vi.fn().mockResolvedValue(project),
      uploadAssets: vi.fn().mockResolvedValue(project),
      analyzeProject: vi.fn().mockResolvedValue(project),
      deleteProject: vi.fn().mockResolvedValue(undefined),
      getEscapeHatchStatus,
      exportEscapeHatchScene,
      openEscapeHatchScene,
      reassembleEscapeHatchScene,
      startFullRender,
    };

    render(<App api={api} />);

    // 1. Export scene.blend
    const exportBtn = await screen.findByRole("button", { name: "一键导出独立 Blender 工程" });
    await user.click(exportBtn);
    await waitFor(() => expect(exportEscapeHatchScene).toHaveBeenCalledWith("proj-eh-1"));

    // 2. Open in Blender
    const openBtn = await screen.findByRole("button", { name: "在本地 Blender 中打开" });
    await user.click(openBtn);
    await waitFor(() => expect(openEscapeHatchScene).toHaveBeenCalledWith("proj-eh-1"));

    // 3. Detect manual edit
    const refreshBtn = screen.getByRole("button", { name: "检测手改状态" });
    await user.click(refreshBtn);
    expect(await screen.findByText("已手工精修（受保护）")).toBeInTheDocument();

    // 4. Render MP4 using custom scene
    const customMp4Btn = screen.getByRole("button", { name: "基于手改工程渲染完整 MP4" });
    await user.click(customMp4Btn);
    await waitFor(() =>
      expect(startFullRender).toHaveBeenCalledWith(
        "proj-eh-1",
        expect.objectContaining({ use_custom_scene: true }),
      ),
    );

    // 5. Explicit two-step confirmation for reassemble
    await user.click(screen.getByRole("button", { name: "按 Web 参数重新装配" }));
    const confirmBtn = screen.getByRole("button", { name: "确认放弃手改并重新装配" });
    await user.click(confirmBtn);
    await waitFor(() =>
      expect(reassembleEscapeHatchScene).toHaveBeenCalledWith("proj-eh-1", true),
    );
    expect(await screen.findByText("工程已导出")).toBeInTheDocument();
  });
});
