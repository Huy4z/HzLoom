import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import {
  DEFAULT_VISUAL_COMPONENTS,
  type PreviewArtifactResponse,
  type PreviewJobResponse,
  type ProjectApiClient,
  type SongProject,
  type TemplateSummary,
} from "./api/projects";
import { App } from "./App";

const TEMPLATES: TemplateSummary[] = [
  {
    template_id: "cyber-hud",
    version: "2.0.0",
    name: "Cyber HUD Pulse",
    description: "Cyber HUD",
    style_tags: ["cyber"],
    aspect_ratio: "16:9",
    default_resolution: [1920, 1080],
    default_fps: 60,
    default_components: DEFAULT_VISUAL_COMPONENTS,
  },
];

function buildProject(
  projectId = "proj-q-1",
  name = "Queue Track",
): SongProject {
  return {
    schema_version: "1.0",
    project_id: projectId,
    version: 3,
    edit_version: 2,
    name,
    status: "analyzed",
    created_at: "2026-12-25T09:00:00Z",
    updated_at: "2026-12-25T09:05:00Z",
    archived: false,
    template_id: "cyber-hud",
    visual_components: DEFAULT_VISUAL_COMPONENTS,
    track: {
      title: name,
      artist: "Loom",
      genre: "Synthwave",
      duration_sec: 120.0,
      sample_rate: 48000,
      channels: 2,
      has_embedded_cover: true,
      source_filename: "queue.wav",
      metadata_source: "tags",
    },
    assets: {
      audio_filename: "queue.wav",
      audio_relpath: "inputs/audio.wav",
      cover_filename: "cover.png",
      cover_relpath: "inputs/cover.png",
      cover_source: "uploaded",
      background_filename: null,
      background_relpath: null,
      background_source: "cover_reuse",
    },
    audio_overview: {
      bpm: 128.0,
      duration_sec: 120.0,
      fps: 60,
      num_frames: 7200,
      bands_count: 64,
      climax: {
        start_sec: 30.0,
        end_sec: 35.0,
        duration_sec: 5.0,
        energy_score: 0.9,
      },
      loudness_curve: [0.2, 0.5, 0.8, 0.95],
      bass_curve: [0.15, 0.4, 0.75, 0.9],
      cover_palette: ["#FF0A28", "#38E4FF", "#101420"],
      beat_count: 256,
      stems_enabled: false,
      stems_available: [],
      analyzed_at: "2026-12-25T09:05:00Z",
    },
    audio_features_relpath: "audio_features.json",
    steps: {
      upload: "completed",
      analyze: "completed",
      preview: "pending",
      render: "pending",
    },
    notes_relpath: "notes.md",
    effective_background_relpath: "inputs/cover.png",
    uses_default_music_icon: false,
    needs_cover_reminder: false,
    cover_reminder_message: null,
    asset_urls: {
      audio: `/api/projects/${projectId}/files/audio?v=3`,
      cover: `/api/projects/${projectId}/files/cover?v=3`,
      background: null,
      effective_background: `/api/projects/${projectId}/files/effective_background?v=3`,
    },
  };
}

describe("Async TruePreview GPU Queue Workbench Flow (#41)", () => {
  it("supports select -> submit clip preview -> queued wait position -> play video -> force refresh", async () => {
    const user = userEvent.setup();
    const project = buildProject();

    const clipArtifactV1: PreviewArtifactResponse = {
      kind: "clip",
      cache_key: "clipkey111122223",
      cache_hit: false,
      filename: "clip_clipkey111122223.mp4",
      url: "/api/projects/proj-q-1/previews/clip_clipkey111122223.mp4",
      width: 1280,
      height: 720,
      fps: 30,
      start_sec: 30.0,
      duration_sec: 6.0,
      elapsed_sec: 2.34,
      created_at: "2026-12-25T09:10:00Z",
    };

    const clipArtifactForced: PreviewArtifactResponse = {
      ...clipArtifactV1,
      elapsed_sec: 2.89,
      created_at: "2026-12-25T09:11:00Z",
    };

    const queuedJob: PreviewJobResponse = {
      job_id: "pj_clip_001",
      project_id: "proj-q-1",
      kind: "clip",
      status: "queued",
      queue_position: 2,
      ahead_count: 2,
      cache_key: clipArtifactV1.cache_key,
      cache_hit: false,
      coalesced: false,
      force: false,
      source_edit_version: 2,
      use_custom_scene: false,
      start_sec: 30.0,
      duration_sec: 6.0,
      width: 1280,
      height: 720,
      fps: 30,
      artifact: null,
      error: null,
      created_at: "2026-12-25T09:09:50Z",
    };

    const runningJob: PreviewJobResponse = {
      ...queuedJob,
      status: "running",
      queue_position: null,
      ahead_count: 0,
      started_at: "2026-12-25T09:09:55Z",
    };

    const completedJob: PreviewJobResponse = {
      ...runningJob,
      status: "completed",
      artifact: clipArtifactV1,
      finished_at: "2026-12-25T09:10:00Z",
    };

    const forcedQueuedJob: PreviewJobResponse = {
      ...queuedJob,
      job_id: "pj_clip_002",
      force: true,
      queue_position: 1,
      ahead_count: 1,
    };

    const forcedCompletedJob: PreviewJobResponse = {
      ...forcedQueuedJob,
      status: "completed",
      queue_position: null,
      ahead_count: 0,
      artifact: clipArtifactForced,
      finished_at: "2026-12-25T09:11:00Z",
    };

    const submitClipPreviewJob = vi
      .fn()
      .mockResolvedValueOnce(queuedJob)
      .mockResolvedValueOnce(forcedQueuedJob);
    const getPreviewJob = vi
      .fn()
      .mockResolvedValueOnce(runningJob)
      .mockResolvedValueOnce(completedJob)
      .mockResolvedValueOnce(forcedCompletedJob);

    const api: ProjectApiClient = {
      listTemplates: vi.fn().mockResolvedValue({ items: TEMPLATES }),
      listProjects: vi.fn().mockResolvedValue({ items: [project], total: 1 }),
      createProject: vi.fn().mockResolvedValue(project),
      getProject: vi.fn().mockResolvedValue(project),
      updateProject: vi.fn().mockResolvedValue(project),
      uploadAssets: vi.fn().mockResolvedValue(project),
      analyzeProject: vi.fn().mockResolvedValue(project),
      deleteProject: vi.fn().mockResolvedValue(undefined),
      submitFramePreviewJob: vi.fn(),
      submitClipPreviewJob,
      getPreviewJob,
      listPreviewJobs: vi.fn().mockResolvedValue({ items: [] }),
      cancelPreviewJob: vi.fn(),
    };

    render(<App api={api} />);

    // Select 6s clip duration and submit async clip preview
    const durSelect = await screen.findByLabelText(/预览片段时长/i);
    await user.selectOptions(durSelect, "6");
    await user.click(screen.getByRole("button", { name: /局部动效预览/i }));

    await waitFor(() => {
      expect(submitClipPreviewJob).toHaveBeenCalledWith(
        "proj-q-1",
        expect.objectContaining({
          start_sec: 30,
          duration_sec: 6,
          force: false,
          expected_edit_version: 2,
        }),
      );
    });

    // Queued status with job_id and queue position is visible
    const statusBox = await screen.findByTestId("preview-job-status-clip");
    expect(statusBox).toHaveTextContent("pj_clip_001");
    expect(statusBox).toHaveTextContent(/排队中/);
    expect(statusBox).toHaveTextContent(/前面还有 2 项/);

    // Polls through running -> completed -> renders playable <video>
    const videoEl = await screen.findByTestId(
      "true-preview-video",
      {},
      { timeout: 4000 },
    );
    expect(videoEl).toHaveAttribute("src", clipArtifactV1.url);
    expect(videoEl).toHaveAttribute("controls");

    // Force refresh bypasses cache (force: true) and updates displayed elapsed time
    await user.click(screen.getByTestId("force-refresh-clip-btn"));
    await waitFor(() => {
      expect(submitClipPreviewJob).toHaveBeenLastCalledWith(
        "proj-q-1",
        expect.objectContaining({
          start_sec: 30,
          duration_sec: 6,
          force: true,
          expected_edit_version: 2,
        }),
      );
    });
    await waitFor(
      () => {
        expect(screen.getByText(/2\.89s/)).toBeInTheDocument();
      },
      { timeout: 4000 },
    );
  });

  it("cancels a queued preview job without affecting other preview artifacts", async () => {
    const user = userEvent.setup();
    const project = buildProject();

    const cachedFrameArtifact: PreviewArtifactResponse = {
      kind: "frame",
      cache_key: "framecached12345",
      cache_hit: true,
      filename: "frame_framecached12345.png",
      url: "/api/projects/proj-q-1/previews/frame_framecached12345.png",
      width: 1280,
      height: 720,
      frame_time_sec: 32.25,
      elapsed_sec: 0.0,
      created_at: "2026-12-25T09:10:00Z",
    };

    const cachedFrameJob: PreviewJobResponse = {
      job_id: "pj_frame_cached",
      project_id: "proj-q-1",
      kind: "frame",
      status: "completed",
      queue_position: null,
      ahead_count: 0,
      cache_key: cachedFrameArtifact.cache_key,
      cache_hit: true,
      coalesced: false,
      force: false,
      source_edit_version: 2,
      use_custom_scene: false,
      frame_time_sec: 32.25,
      width: 1280,
      height: 720,
      artifact: cachedFrameArtifact,
      error: null,
      created_at: "2026-12-25T09:10:00Z",
    };

    const queuedClipJob: PreviewJobResponse = {
      job_id: "pj_clip_cancel_me",
      project_id: "proj-q-1",
      kind: "clip",
      status: "queued",
      queue_position: 1,
      ahead_count: 1,
      cache_key: "clipcancel123456",
      cache_hit: false,
      coalesced: false,
      force: false,
      source_edit_version: 2,
      use_custom_scene: false,
      start_sec: 30.0,
      duration_sec: 5.0,
      width: 1280,
      height: 720,
      fps: 30,
      artifact: null,
      error: null,
      created_at: "2026-12-25T09:10:05Z",
    };

    const cancelledClipJob: PreviewJobResponse = {
      ...queuedClipJob,
      status: "cancelled",
      queue_position: null,
      ahead_count: 0,
      finished_at: "2026-12-25T09:10:06Z",
    };

    const cancelPreviewJob = vi.fn().mockResolvedValue(cancelledClipJob);

    const api: ProjectApiClient = {
      listTemplates: vi.fn().mockResolvedValue({ items: TEMPLATES }),
      listProjects: vi.fn().mockResolvedValue({ items: [project], total: 1 }),
      createProject: vi.fn().mockResolvedValue(project),
      getProject: vi.fn().mockResolvedValue(project),
      updateProject: vi.fn().mockResolvedValue(project),
      uploadAssets: vi.fn().mockResolvedValue(project),
      analyzeProject: vi.fn().mockResolvedValue(project),
      deleteProject: vi.fn().mockResolvedValue(undefined),
      submitFramePreviewJob: vi.fn().mockResolvedValue(cachedFrameJob),
      submitClipPreviewJob: vi.fn().mockResolvedValue(queuedClipJob),
      getPreviewJob: vi.fn().mockResolvedValue(queuedClipJob),
      listPreviewJobs: vi.fn().mockResolvedValue({ items: [] }),
      cancelPreviewJob,
    };

    render(<App api={api} />);

    // 1. Cached frame preview appears immediately
    await user.click(await screen.findByRole("button", { name: /单帧快览/i }));
    const frameImg = await screen.findByAltText(/Blender 单帧真渲染预览/i);
    expect(frameImg).toHaveAttribute("src", cachedFrameArtifact.url);

    // 2. Submit clip preview -> enters queued state with cancel button
    await user.click(screen.getByRole("button", { name: /局部动效预览/i }));
    const cancelBtn = await screen.findByTestId("cancel-preview-job-clip");
    await user.click(cancelBtn);

    await waitFor(() => {
      expect(cancelPreviewJob).toHaveBeenCalledWith(
        "proj-q-1",
        "pj_clip_cancel_me",
      );
    });
    expect(
      await screen.findByTestId("preview-job-status-clip"),
    ).toHaveTextContent(/已取消/);

    // 3. Existing frame preview remains intact
    expect(screen.getByAltText(/Blender 单帧真渲染预览/i)).toHaveAttribute(
      "src",
      cachedFrameArtifact.url,
    );
  });
});
