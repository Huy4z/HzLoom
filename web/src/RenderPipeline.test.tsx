import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { App } from "./App";
import {
  DEFAULT_VISUAL_COMPONENTS,
  type ProjectApiClient,
  type RenderJobResponse,
  type SongProject,
} from "./api/projects";

function makeProject(overrides: Partial<SongProject> = {}): SongProject {
  return {
    schema_version: "1.0",
    project_id: "neon-20261223-abc123",
    version: 3,
    name: "Neon Pulse",
    status: "preview_ready",
    created_at: "2026-12-23T10:00:00Z",
    updated_at: "2026-12-23T10:05:00Z",
    archived: false,
    template_id: "cyber-hud",
    visual_components: DEFAULT_VISUAL_COMPONENTS,
    track: {
      title: "Neon Pulse",
      artist: "HzLoom",
      genre: "Synthwave",
      duration_sec: 120.0,
      sample_rate: 44100,
      channels: 2,
      has_embedded_cover: false,
      source_filename: "neon.wav",
      metadata_source: "tags",
    },
    assets: {
      audio_filename: "neon.wav",
      audio_relpath: "inputs/audio.wav",
      cover_filename: null,
      cover_relpath: null,
      cover_source: "none",
      background_filename: null,
      background_relpath: null,
      background_source: "none",
    },
    audio_overview: {
      bpm: 128.0,
      duration_sec: 120.0,
      fps: 60,
      num_frames: 7200,
      bands_count: 64,
      climax: { start_sec: 40, end_sec: 45, duration_sec: 5, energy_score: 0.92 },
      loudness_curve: [0.2, 0.5, 0.9, 0.6],
      bass_curve: [0.3, 0.7, 0.95, 0.5],
      cover_palette: ["#FF2244", "#38E4FF"],
      beat_count: 256,
      stems_enabled: false,
      stems_available: [],
      analyzed_at: "2026-12-23T10:01:00Z",
    },
    audio_features_relpath: "analysis/audio_features.json",
    steps: {
      upload: "completed",
      analyze: "completed",
      ai_kickstart: "completed",
      preview: "completed",
      render: "pending",
    },
    pipeline_logs: [
      {
        timestamp: "2026-12-23T10:01:00Z",
        step: "analyze",
        level: "info",
        message: "音频分析完成（128.0 BPM）",
      },
    ],
    render_state: {
      job_id: null,
      status: "idle",
      preset: "1080p60",
      width: 1920,
      height: 1080,
      fps: 60,
      total_frames: 0,
      completed_frames: 0,
      skipped_frames: 0,
      progress_pct: 0,
      stage_message: "",
      error: null,
      output_relpath: null,
      output_url: null,
      frames_dir_relpath: null,
      resumed: false,
      started_at: null,
      finished_at: null,
    },
    notes_relpath: "notes.md",
    effective_background_relpath: null,
    uses_default_music_icon: true,
    needs_cover_reminder: true,
    cover_reminder_message: null,
    asset_urls: {
      audio: "/api/projects/neon-20261223-abc123/files/audio?v=3",
      cover: null,
      background: null,
      effective_background: null,
    },
    ...overrides,
  };
}

function makeBaseClient(project: SongProject, extra: Partial<ProjectApiClient> = {}): ProjectApiClient {
  return {
    listTemplates: vi.fn().mockResolvedValue({ items: [] }),
    listProjects: vi.fn().mockResolvedValue({ items: [project], total: 1 }),
    createProject: vi.fn().mockResolvedValue(project),
    getProject: vi.fn().mockResolvedValue(project),
    updateProject: vi.fn().mockResolvedValue(project),
    uploadAssets: vi.fn().mockResolvedValue(project),
    analyzeProject: vi.fn().mockResolvedValue(project),
    deleteProject: vi.fn().mockResolvedValue(undefined),
    ...extra,
  };
}

describe("RenderPipelinePanel & full MP4 export workflow (#15)", () => {
  it("selects quality preset, starts full render, shows progress and completed MP4", async () => {
    const user = userEvent.setup();
    const project = makeProject();

    const completedJob: RenderJobResponse = {
      project_id: project.project_id,
      render_state: {
        ...project.render_state!,
        job_id: "render-abcd1234",
        status: "completed",
        preset: "4k30",
        width: 3840,
        height: 2160,
        fps: 30,
        total_frames: 3600,
        completed_frames: 3600,
        skipped_frames: 120,
        progress_pct: 100,
        stage_message: "全片 MP4 渲染完成",
        output_relpath: "output/final_4k30.mp4",
        output_url: "/api/projects/neon-20261223-abc123/output/final_4k30.mp4?job=render-abcd1234",
        resumed: true,
      },
      steps: { ...project.steps, render: "completed" },
      pipeline_logs: [
        ...project.pipeline_logs!,
        {
          timestamp: "2026-12-23T10:10:00Z",
          step: "render",
          level: "info",
          message: "全片 MP4 导出成功：output/final_4k30.mp4",
        },
      ],
    };

    const startFullRender = vi.fn().mockResolvedValue(completedJob);
    const getRenderStatus = vi.fn().mockResolvedValue(completedJob);

    const client = makeBaseClient(project, { startFullRender, getRenderStatus });
    render(<App api={client} />);

    const presetSelect = await screen.findByLabelText("输出画质档位");
    expect((presetSelect as HTMLSelectElement).value).toBe("1080p60");

    await user.selectOptions(presetSelect, "4k30");
    await user.click(screen.getByRole("button", { name: "开始全片渲染 MP4" }));

    await waitFor(() => {
      expect(startFullRender).toHaveBeenCalledWith(project.project_id, {
        preset: "4k30",
        resume: true,
      });
    });

    expect(await screen.findByText("output/final_4k30.mp4")).toBeInTheDocument();
    expect(screen.getByText(/已跳过 120 帧/)).toBeInTheDocument();
    expect(screen.getByLabelText("最终成片 MP4 预览")).toBeInTheDocument();
  });

  it("cancels a running render job and triggers single-step reruns", async () => {
    const user = userEvent.setup();
    const runningProject = makeProject({
      steps: {
        upload: "completed",
        analyze: "completed",
        ai_kickstart: "completed",
        preview: "completed",
        render: "running",
      },
      render_state: {
        job_id: "render-live01",
        status: "rendering_frames",
        preset: "1080p60",
        width: 1920,
        height: 1080,
        fps: 60,
        total_frames: 600,
        completed_frames: 150,
        skipped_frames: 0,
        progress_pct: 21.2,
        stage_message: "渲染帧序列 150/600",
        error: null,
        output_relpath: null,
        output_url: null,
        frames_dir_relpath: "render/frames_1080p60",
        resumed: false,
        started_at: "2026-12-23T10:06:00Z",
        finished_at: null,
      },
    });

    const cancelledJob: RenderJobResponse = {
      project_id: runningProject.project_id,
      render_state: {
        ...runningProject.render_state!,
        status: "cancelled",
        stage_message: "渲染任务已取消（已落盘帧已保留，可断点续渲）",
      },
      steps: { ...runningProject.steps, render: "pending" },
      pipeline_logs: runningProject.pipeline_logs!,
    };

    const cancelFullRender = vi.fn().mockResolvedValue(cancelledJob);
    const getRenderStatus = vi.fn().mockResolvedValue({
      project_id: runningProject.project_id,
      render_state: runningProject.render_state!,
      steps: runningProject.steps,
      pipeline_logs: runningProject.pipeline_logs!,
    });
    const rerunStep = vi.fn().mockResolvedValue({
      step: "encode",
      status: "running",
      message: "已启动仅重编码 MP4 任务",
      render_job: cancelledJob,
    });

    const client = makeBaseClient(runningProject, {
      cancelFullRender,
      getRenderStatus,
      rerunStep,
    });
    render(<App api={client} />);

    // Cancel running job
    const cancelBtn = await screen.findByRole("button", { name: "取消渲染" });
    await user.click(cancelBtn);
    await waitFor(() => {
      expect(cancelFullRender).toHaveBeenCalledWith(runningProject.project_id);
    });

    // Trigger single-step encode rerun
    const reencodeBtn = await screen.findByRole("button", { name: "仅重编码 MP4" });
    await user.click(reencodeBtn);
    await waitFor(() => {
      expect(rerunStep).toHaveBeenCalledWith(runningProject.project_id, "encode", {
        preset: "1080p60",
      });
    });
  });
});
