import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { App } from "./App";
import {
  DEFAULT_VISUAL_COMPONENTS,
  ProjectInUseError,
  type ProjectApiClient,
  type ProjectCacheSummaryResponse,
  type SongProject,
} from "./api/projects";

function buildProject(overrides: Partial<SongProject> = {}): SongProject {
  return {
    schema_version: "1.0",
    project_id: "safe-delete-track",
    version: 3,
    edit_version: 2,
    notes_version: 1,
    name: "Safe Delete Track",
    status: "rendered",
    created_at: "2026-12-23T00:00:00Z",
    updated_at: "2026-12-23T00:05:00Z",
    archived: false,
    template_id: "cyber-hud",
    visual_components: DEFAULT_VISUAL_COMPONENTS,
    recommended_preview_window: {
      start_sec: 4.0,
      end_sec: 9.0,
      duration_sec: 5.0,
      energy_score: 0.9,
    },
    track: {
      title: "Safe Delete Track",
      artist: "HzLoom",
      genre: "Electronic",
      duration_sec: 20.0,
      sample_rate: 44100,
      channels: 2,
      has_embedded_cover: false,
      source_filename: "safe.wav",
      metadata_source: "manual",
    },
    assets: {
      audio_filename: "safe.wav",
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
      duration_sec: 20.0,
      fps: 60,
      num_frames: 1200,
      bands_count: 64,
      climax: {
        start_sec: 4.0,
        end_sec: 9.0,
        duration_sec: 5.0,
        energy_score: 0.9,
      },
      loudness_curve: [0.3, 0.7, 0.5],
      bass_curve: [0.4, 0.8, 0.6],
      cover_palette: ["#FF0A28", "#38E4FF", "#101420"],
      beat_count: 40,
      stems_enabled: false,
      stems_available: [],
      analyzed_at: "2026-12-23T00:01:00Z",
    },
    audio_features_relpath: "audio_features.json",
    steps: {
      upload: "completed",
      analyze: "completed",
      ai_kickstart: "pending",
      preview: "completed",
      render: "completed",
    },
    render_state: {
      job_id: "render-1",
      status: "completed",
      preset: "1080p30",
      width: 1920,
      height: 1080,
      fps: 30,
      total_frames: 600,
      completed_frames: 600,
      skipped_frames: 0,
      progress_pct: 100,
      stage_message: "全片 MP4 渲染完成",
      error: null,
      output_relpath: "output/final_1080p30.mp4",
      output_url: "/api/projects/safe-delete-track/output/final_1080p30.mp4",
      frames_dir_relpath: "render/frames_1080p30",
      resumed: false,
      started_at: "2026-12-23T00:02:00Z",
      finished_at: "2026-12-23T00:05:00Z",
    },
    effective_background_relpath: null,
    uses_default_music_icon: true,
    needs_cover_reminder: false,
    cover_reminder_message: null,
    notes_relpath: "notes.md",
    asset_urls: {
      audio: "/api/projects/safe-delete-track/files/audio?v=3",
      cover: null,
      background: null,
      effective_background: null,
    },
    ...overrides,
  };
}

function buildCacheSummary(
  overrides: Partial<ProjectCacheSummaryResponse> = {},
): ProjectCacheSummaryResponse {
  return {
    project_id: "safe-delete-track",
    current_previews: ["frame_0123456789abcdef.png"],
    total_preview_count: 2,
    expired_preview_count: 1,
    preview_bytes: 20480,
    resumable_frame_count: 600,
    resumable_frames_bytes: 10485760,
    has_resumable_frames: true,
    clear_frames_warning:
      "清理续渲帧将删除已落盘的 600 帧 PNG 缓存，下次导出或重编码需从头重新渲染；原始素材、音频特征、宣发灵感笔记、手改 Blender 场景和已有成片 MP4 不会因缓存清理被删除。",
    preserved_artifacts_note:
      "原始素材、音频特征、宣发灵感笔记、手改 Blender 场景和已有成片 MP4 不会因缓存清理被删除。",
    ...overrides,
  };
}

describe("Project deletion protection & cache cleanup UI (#40)", () => {
  it("reminds user to close external Blender on delete and displays 409 conflict reason", async () => {
    const user = userEvent.setup();
    const project = buildProject();
    const deleteProject = vi
      .fn()
      .mockRejectedValue(
        new ProjectInUseError(
          "工程正被使用（全片渲染任务 render-1），请等待相关任务结束或取消并确认退出后再操作。",
          project.project_id,
          ["全片渲染任务 render-1"],
        ),
      );
    const api: ProjectApiClient = {
      listProjects: vi.fn().mockResolvedValue({ items: [project], total: 1 }),
      createProject: vi.fn().mockResolvedValue(project),
      getProject: vi.fn().mockResolvedValue(project),
      updateProject: vi.fn().mockResolvedValue(project),
      uploadAssets: vi.fn().mockResolvedValue(project),
      analyzeProject: vi.fn().mockResolvedValue(project),
      deleteProject,
    };

    render(<App api={api} />);
    await screen.findByRole("heading", { name: "Safe Delete Track" });

    await user.click(screen.getByRole("button", { name: "删除工程" }));
    expect(screen.getByText(/外部.*Blender/)).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "确认删除" }));
    await waitFor(() => {
      expect(deleteProject).toHaveBeenCalledWith(project.project_id);
    });
    expect(screen.getByRole("alert")).toHaveTextContent(
      "全片渲染任务 render-1",
    );
    expect(
      screen.getByRole("heading", { name: "Safe Delete Track" }),
    ).toBeInTheDocument();
  });

  it("warns about losing resume before cleaning resumable frame cache", async () => {
    const user = userEvent.setup();
    const project = buildProject();
    const getProjectCacheSummary = vi
      .fn()
      .mockResolvedValueOnce(buildCacheSummary())
      .mockResolvedValue(
        buildCacheSummary({
          resumable_frame_count: 0,
          resumable_frames_bytes: 0,
          has_resumable_frames: false,
          clear_frames_warning: null,
        }),
      );
    const cleanupProjectCache = vi.fn().mockResolvedValue({
      project_id: project.project_id,
      removed_previews: [],
      kept_current_previews: ["frame_0123456789abcdef.png"],
      removed_frame_count: 600,
      freed_bytes: 10485760,
      requires_rerender: true,
      warning: "已清理 600 帧续渲缓存，下次全片导出或重编码需从头重新渲染。",
      message: "已清理 0 个旧预览和 600 个续渲帧。",
    });
    const api: ProjectApiClient = {
      listProjects: vi.fn().mockResolvedValue({ items: [project], total: 1 }),
      createProject: vi.fn().mockResolvedValue(project),
      getProject: vi.fn().mockResolvedValue(project),
      updateProject: vi.fn().mockResolvedValue(project),
      uploadAssets: vi.fn().mockResolvedValue(project),
      analyzeProject: vi.fn().mockResolvedValue(project),
      deleteProject: vi.fn().mockResolvedValue(undefined),
      startFullRender: vi.fn(),
      getProjectCacheSummary,
      cleanupProjectCache,
    };

    render(<App api={api} />);
    await screen.findByRole("heading", { name: "Safe Delete Track" });

    const clearBtn = await screen.findByRole("button", {
      name: "清理续渲帧缓存",
    });
    await user.click(clearBtn);
    expect(cleanupProjectCache).not.toHaveBeenCalled();
    expect(
      screen.getByText(/下次导出或重编码需从头重新渲染/),
    ).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "确认清理续渲帧" }));
    await waitFor(() => {
      expect(cleanupProjectCache).toHaveBeenCalledWith(project.project_id, {
        clear_expired_previews: true,
        clear_resumable_frames: true,
        confirm_lose_resume: true,
      });
    });
  });
});
