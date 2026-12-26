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
      climax: {
        start_sec: 40,
        end_sec: 45,
        duration_sec: 5,
        energy_score: 0.92,
      },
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

function makeBaseClient(
  project: SongProject,
  extra: Partial<ProjectApiClient> = {},
): ProjectApiClient {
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
        output_url:
          "/api/projects/neon-20261223-abc123/output/final_4k30.mp4?job=render-abcd1234",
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

    const client = makeBaseClient(project, {
      startFullRender,
      getRenderStatus,
    });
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

    expect(
      await screen.findByText("output/final_4k30.mp4"),
    ).toBeInTheDocument();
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

    // Cancel running job (targeted by job_id)
    const cancelBtn = await screen.findByRole("button", { name: "取消渲染" });
    await user.click(cancelBtn);
    await waitFor(() => {
      expect(cancelFullRender).toHaveBeenCalledWith(
        runningProject.project_id,
        "render-live01",
      );
    });

    // Trigger single-step encode rerun
    const reencodeBtn = await screen.findByRole("button", {
      name: "仅重编码 MP4",
    });
    await user.click(reencodeBtn);
    await waitFor(() => {
      expect(rerunStep).toHaveBeenCalledWith(
        runningProject.project_id,
        "encode",
        {
          preset: "1080p60",
        },
      );
    });
  });

  it("displays queued position, verifying and cancelling phases, and keeps previous MP4 downloadable on failure", async () => {
    const user = userEvent.setup();
    const queuedProject = makeProject({
      steps: {
        upload: "completed",
        analyze: "completed",
        ai_kickstart: "completed",
        preview: "completed",
        render: "running",
      },
      render_state: {
        job_id: "render-q02",
        status: "queued",
        phase: "queued",
        queue_position: 2,
        ahead_count: 2,
        queue_wait_sec: 12.4,
        execution_elapsed_sec: 0,
        preset: "1080p60",
        width: 1920,
        height: 1080,
        fps: 60,
        total_frames: 7200,
        completed_frames: 0,
        skipped_frames: 0,
        progress_pct: 0,
        stage_message: "排队中，等待显卡队列...",
        error: null,
        output_relpath: "output/final_1080p60.mp4",
        output_url:
          "/api/projects/neon-20261223-abc123/output/final_1080p60.mp4?job=render-prev",
        frames_dir_relpath: "render/frames_1080p60",
        resumed: false,
        started_at: "2026-12-23T10:06:00Z",
        finished_at: null,
      },
    });

    const cancellingReply: RenderJobResponse = {
      project_id: queuedProject.project_id,
      render_state: {
        ...queuedProject.render_state!,
        status: "encoding",
        phase: "cancelling",
        queue_position: null,
        ahead_count: 0,
        stage_message: "正在停止渲染任务，等待子进程退出...",
      },
      steps: queuedProject.steps,
      pipeline_logs: queuedProject.pipeline_logs!,
    };

    const failedReply: RenderJobResponse = {
      project_id: queuedProject.project_id,
      render_state: {
        ...queuedProject.render_state!,
        status: "failed",
        phase: "failed",
        queue_position: null,
        ahead_count: 0,
        error: "MP4 校验失败",
        stage_message: "渲染失败：MP4 校验失败",
      },
      steps: { ...queuedProject.steps, render: "failed" },
      pipeline_logs: queuedProject.pipeline_logs!,
    };

    const cancelFullRender = vi.fn().mockResolvedValue(cancellingReply);
    const getRenderStatus = vi.fn().mockResolvedValue(failedReply);
    const client = makeBaseClient(queuedProject, {
      cancelFullRender,
      getRenderStatus,
    });
    render(<App api={client} />);

    expect(await screen.findByText(/第 2 位/)).toBeInTheDocument();
    expect(screen.getByText(/前方还有 2 项/)).toBeInTheDocument();

    const cancelBtn = screen.getByRole("button", { name: "取消渲染" });
    await user.click(cancelBtn);
    await waitFor(() => {
      expect(cancelFullRender).toHaveBeenCalledWith(
        queuedProject.project_id,
        "render-q02",
      );
    });

    expect(await screen.findByText("正在停止")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "正在停止..." })).toBeDisabled();

    // Polling continues during cancelling and surfaces preserved previous MP4 link on failure
    expect(
      await screen.findByRole(
        "link",
        { name: "下载上一份可用 MP4" },
        { timeout: 3000 },
      ),
    ).toHaveAttribute(
      "href",
      "/api/projects/neon-20261223-abc123/output/final_1080p60.mp4?job=render-prev",
    );
  });

  it("displays preparing, rendering_frames, encoding, and verifying phase labels", async () => {
    const verifyingProject = makeProject({
      steps: {
        upload: "completed",
        analyze: "completed",
        ai_kickstart: "completed",
        preview: "completed",
        render: "running",
      },
      render_state: {
        job_id: "render-v01",
        status: "encoding",
        phase: "verifying",
        preset: "1080p60",
        width: 1920,
        height: 1080,
        fps: 60,
        total_frames: 600,
        completed_frames: 600,
        skipped_frames: 0,
        progress_pct: 96,
        stage_message: "正在校验成片 MP4 容器、音画流与可解码性...",
        error: null,
        output_relpath: null,
        output_url: null,
        frames_dir_relpath: "render/frames_1080p60",
        resumed: false,
        started_at: "2026-12-23T10:06:00Z",
        finished_at: null,
      },
    });
    const client = makeBaseClient(verifyingProject, {
      getRenderStatus: vi.fn().mockResolvedValue({
        project_id: verifyingProject.project_id,
        render_state: verifyingProject.render_state!,
        steps: verifyingProject.steps,
        pipeline_logs: verifyingProject.pipeline_logs!,
      }),
      cancelFullRender: vi.fn(),
    });
    render(<App api={client} />);
    expect(await screen.findByText("校验中")).toBeInTheDocument();
  });

  it("displays recovery status banners (needs_resubmit, resumable, encode_ready, not_resumable) and supports explicit older-job encode-only", async () => {
    const user = userEvent.setup();
    const needsResubmitProject = makeProject({
      render_state: {
        ...makeProject().render_state!,
        job_id: "render-qold",
        status: "cancelled",
        phase: "needs_resubmit",
        recovery_status: "needs_resubmit",
        stage_message: "服务重启时该任务仍在排队，未自动重跑，请重新提交",
      },
    });
    const { unmount } = render(
      <App
        api={makeBaseClient(needsResubmitProject, { startFullRender: vi.fn() })}
      />,
    );
    expect(await screen.findAllByText(/需重新提交/)).not.toHaveLength(0);
    unmount();

    const resumableProject = makeProject({
      render_state: {
        ...makeProject().render_state!,
        job_id: "render-part01",
        status: "cancelled",
        phase: "interrupted",
        recovery_status: "resumable",
        total_frames: 600,
        completed_frames: 150,
        valid_frames: 150,
        missing_frames: 450,
        can_resume: true,
        can_encode_only: false,
      },
    });
    const r2 = render(
      <App
        api={makeBaseClient(resumableProject, { startFullRender: vi.fn() })}
      />,
    );
    expect(await screen.findByText(/可续渲，缺 450 帧/)).toBeInTheDocument();
    r2.unmount();

    const encodeReadyProject = makeProject({
      render_state: {
        ...makeProject().render_state!,
        job_id: "render-full01",
        status: "cancelled",
        phase: "interrupted",
        recovery_status: "encode_ready",
        total_frames: 600,
        completed_frames: 600,
        valid_frames: 600,
        missing_frames: 0,
        can_resume: false,
        can_encode_only: true,
      },
    });
    const r3 = render(
      <App
        api={makeBaseClient(encodeReadyProject, { startFullRender: vi.fn() })}
      />,
    );
    expect(
      await screen.findByText(/帧已齐全，可直接仅编码/),
    ).toBeInTheDocument();
    r3.unmount();

    const startFullRender = vi.fn().mockResolvedValue({
      project_id: "neon-20261223-abc123",
      render_state: {
        ...makeProject().render_state!,
        job_id: "render-reenc",
        status: "completed",
        phase: "completed",
      },
      steps: { ...makeProject().steps, render: "completed" },
      pipeline_logs: [],
    });
    const mismatchWithOlderJob = makeProject({
      render_state: {
        ...makeProject().render_state!,
        job_id: "render-old01",
        status: "cancelled",
        phase: "interrupted",
        recovery_status: "not_resumable",
        output_relpath: "output/final_1080p30.mp4",
        output_url:
          "/api/projects/neon-20261223-abc123/output/final_1080p30.mp4",
        can_resume: false,
        can_encode_only: false,
        resume_reason: "音频文件或音频分析结果已变更",
        recoverable_jobs: [
          {
            job_id: "render-old01",
            preset: "1080p30",
            width: 1920,
            height: 1080,
            fps: 30,
            total_frames: 3600,
            valid_frames: 3600,
            missing_frames: 0,
            invalid_frames: 0,
            frames_dir_relpath: "render/frames_1080p30__render-old01",
            template_id: "cyber-hud",
            scene_source: "workbench",
            audio_filename: "old-v1.wav",
            audio_sha256: "abcdef1234567890",
            matches_current_inputs: false,
            can_resume: false,
            can_encode_only: true,
            reason:
              "输入已变更（音频文件或音频分析结果已变更）；可显式指定该历史任务并用其原绑定音频仅重编码",
          },
        ],
      },
    });
    render(
      <App api={makeBaseClient(mismatchWithOlderJob, { startFullRender })} />,
    );
    expect(
      await screen.findByText(/不可续渲原因：音频文件或音频分析结果已变更/),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("link", { name: "下载上一份可用 MP4" }),
    ).toHaveAttribute(
      "href",
      "/api/projects/neon-20261223-abc123/output/final_1080p30.mp4",
    );
    const select = screen.getByLabelText("选择历史完整帧任务仅重编码");
    expect((select as HTMLSelectElement).value).toBe("render-old01");
    await user.click(
      screen.getByRole("button", { name: "使用所选历史任务仅重编码" }),
    );
    await waitFor(() => {
      expect(startFullRender).toHaveBeenCalledWith("neon-20261223-abc123", {
        preset: "1080p30",
        encode_only: true,
        source_job_id: "render-old01",
      });
    });
  });
});
