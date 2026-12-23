import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import {
  DEFAULT_VISUAL_COMPONENTS,
  type AiTuneResponse,
  type AiTuneUndoResponse,
  type LlmConfigPublicView,
  type PreviewArtifactResponse,
  type ProjectApiClient,
  type SongProject,
  type TemplateSummary,
} from "./api/projects";
import { App } from "./App";

const TEMPLATES: TemplateSummary[] = [
  {
    template_id: "cyber-hud",
    version: "1.0.0",
    name: "Cyber HUD Pulse",
    description: "Cyber HUD",
    style_tags: ["cyber"],
    aspect_ratio: "16:9",
    default_resolution: [1920, 1080],
    default_fps: 60,
    default_components: DEFAULT_VISUAL_COMPONENTS,
  },
];

function buildProject(overrides: Partial<SongProject> = {}): SongProject {
  return {
    schema_version: "1.0",
    project_id: "proj-tune-1",
    version: 2,
    name: "Starlight",
    status: "analyzed",
    created_at: "2026-12-23T09:00:00Z",
    updated_at: "2026-12-23T09:05:00Z",
    archived: false,
    template_id: "cyber-hud",
    visual_components: DEFAULT_VISUAL_COMPONENTS,
    can_undo_ai_tune: false,
    track: {
      title: "Starlight",
      artist: "Luna",
      genre: "Synthwave",
      duration_sec: 120.0,
      sample_rate: 48000,
      channels: 2,
      has_embedded_cover: true,
      source_filename: "starlight.wav",
      metadata_source: "tags",
    },
    assets: {
      audio_filename: "starlight.wav",
      audio_relpath: "inputs/audio.wav",
      cover_filename: "cover.png",
      cover_relpath: "inputs/cover.png",
      cover_source: "uploaded",
      background_filename: null,
      background_relpath: null,
      background_source: "cover_reuse",
    },
    audio_overview: {
      bpm: 124.0,
      duration_sec: 120.0,
      fps: 60,
      num_frames: 7200,
      bands_count: 64,
      climax: { start_sec: 40.0, end_sec: 45.0, duration_sec: 5.0, energy_score: 0.85 },
      loudness_curve: [0.3, 0.5, 0.8, 0.6],
      bass_curve: [0.2, 0.4, 0.9, 0.5],
      cover_palette: ["#1E88E5", "#38E4FF", "#0D1117"],
      beat_count: 240,
      stems_enabled: false,
      stems_available: [],
      analyzed_at: "2026-12-23T09:05:00Z",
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
    effective_background_relpath: "inputs/cover.png",
    uses_default_music_icon: false,
    needs_cover_reminder: false,
    cover_reminder_message: null,
    asset_urls: {
      audio: "/api/projects/proj-tune-1/files/audio?v=2",
      cover: "/api/projects/proj-tune-1/files/cover?v=2",
      background: null,
      effective_background: "/api/projects/proj-tune-1/files/effective_background?v=2",
    },
    ...overrides,
  };
}

function makeLlmConfig(configured: boolean): LlmConfigPublicView {
  return {
    configured,
    base_url: configured ? "https://api.deepseek.com/v1" : "",
    model: configured ? "deepseek-chat" : "",
    auto_kickstart: false,
    timeout_sec: 30,
    has_api_key: configured,
    api_key_masked: configured ? "sk-***1234" : null,
  };
}

describe("Workbench AI Natural Language Tuning Sidebar (Issue #18)", () => {
  it("applies validated multi-field patch, syncs controls & 2D layout, triggers preview, and supports one-click undo", async () => {
    const user = userEvent.setup();
    const initial = buildProject();
    const tunedProject = buildProject({
      version: 3,
      can_undo_ai_tune: true,
      visual_components: {
        ...DEFAULT_VISUAL_COMPONENTS,
        spectrum: {
          ...DEFAULT_VISUAL_COMPONENTS.spectrum,
          style: "particles",
          primary_color: "#38E4FF",
        },
        cover: {
          ...DEFAULT_VISUAL_COMPONENTS.cover,
          shape: "circle",
          rect: { x: 0.04, y: 0.05, w: 0.18, h: 0.32 },
        },
        effects: {
          ...DEFAULT_VISUAL_COMPONENTS.effects,
          bloom_intensity: 1.15,
        },
      },
    });
    const revertedProject = buildProject({
      version: 4,
      can_undo_ai_tune: false,
    });

    let current = initial;
    const frameArtifact: PreviewArtifactResponse = {
      kind: "frame",
      cache_key: "frame-after-tune",
      cache_hit: false,
      filename: "frame-after-tune.png",
      url: "/api/projects/proj-tune-1/previews/frame-after-tune.png",
      width: 1280,
      height: 720,
      frame_time_sec: 42.25,
      elapsed_sec: 1.2,
      created_at: "2026-12-23T09:10:00Z",
    };

    const tuneProject = vi.fn(async (): Promise<AiTuneResponse> => {
      current = tunedProject;
      return {
        status: "applied",
        applied: true,
        message: "已将频谱切换为粒子、封面改为圆形放左上角并增强辉光。",
        patch: {
          visual_components: {
            spectrum: { style: "particles", primary_color: "#38E4FF" },
            cover: { shape: "circle", rect: { x: 0.04, y: 0.05, w: 0.18, h: 0.32 } },
            effects: { bloom_intensity: 1.15 },
          },
        },
        changed_fields: [
          "spectrum.style",
          "spectrum.primary_color",
          "cover.shape",
          "cover.rect",
          "effects.bloom_intensity",
        ],
        can_undo: true,
        suggest_preview: true,
        project: tunedProject,
      };
    });

    const undoAiTune = vi.fn(async (): Promise<AiTuneUndoResponse> => {
      current = revertedProject;
      return {
        reverted: true,
        message: "已撤回最近一次 AI 调参。",
        can_undo: false,
        project: revertedProject,
      };
    });

    const renderFramePreview = vi.fn(async () => frameArtifact);

    const api: ProjectApiClient = {
      listTemplates: vi.fn(async () => ({ items: TEMPLATES })),
      listProjects: vi.fn(async () => ({ items: [current], total: 1 })),
      createProject: vi.fn(async () => current),
      getProject: vi.fn(async () => current),
      updateProject: vi.fn(async () => current),
      uploadAssets: vi.fn(async () => current),
      analyzeProject: vi.fn(async () => current),
      deleteProject: vi.fn(async () => undefined),
      getLlmConfig: vi.fn(async () => makeLlmConfig(true)),
      updateLlmConfig: vi.fn(async () => makeLlmConfig(true)),
      renderFramePreview,
      renderClipPreview: vi.fn(async () => frameArtifact),
      tuneProject,
      undoAiTune,
    };

    render(<App api={api} />);

    const input = await screen.findByLabelText("自然语言调参指令");
    await user.type(input, "频谱换成粒子、封面改为圆形放左上角、高潮辉光强一点");
    await user.click(screen.getByRole("button", { name: "发送调参指令" }));

    await waitFor(() => {
      expect(tuneProject).toHaveBeenCalledWith(
        "proj-tune-1",
        "频谱换成粒子、封面改为圆形放左上角、高潮辉光强一点",
      );
    });

    // Component panel synced
    expect(screen.getByLabelText("频谱形态")).toHaveValue("particles");
    expect(screen.getByLabelText("封面框形状")).toHaveValue("circle");

    // 2D layout canvas cover box synced to new coordinates (x: 0.04 -> 4%, y: 0.05 -> 5%)
    const coverBox = screen.getByTestId("layout-box-cover");
    expect(coverBox).toHaveStyle({ left: "4%", top: "5%" });

    // One-click preview trigger from AI tune prompt
    await user.click(screen.getByRole("button", { name: "立即单帧预览核对" }));
    await waitFor(() => {
      expect(renderFramePreview).toHaveBeenCalledTimes(1);
    });

    // One-click undo reverts controls & layout box
    await user.click(screen.getByRole("button", { name: "撤回上次 AI 调参" }));
    await waitFor(() => {
      expect(undoAiTune).toHaveBeenCalledWith("proj-tune-1");
    });
    expect(screen.getByLabelText("频谱形态")).toHaveValue("waveform");
    expect(screen.getByLabelText("封面框形状")).toHaveValue("square");
  });

  it("displays readable rejection reason when weak model output is intercepted without mutating state", async () => {
    const user = userEvent.setup();
    const initial = buildProject();

    const tuneProject = vi.fn(async (): Promise<AiTuneResponse> => ({
      status: "rejected",
      applied: false,
      message: "AI 输出未通过强校验，已拦截且未修改原工程配置：bloom_intensity must be <= 2.0",
      patch: {},
      changed_fields: [],
      can_undo: false,
      suggest_preview: false,
      project: initial,
    }));

    const api: ProjectApiClient = {
      listTemplates: vi.fn(async () => ({ items: TEMPLATES })),
      listProjects: vi.fn(async () => ({ items: [initial], total: 1 })),
      createProject: vi.fn(async () => initial),
      getProject: vi.fn(async () => initial),
      updateProject: vi.fn(async () => initial),
      uploadAssets: vi.fn(async () => initial),
      analyzeProject: vi.fn(async () => initial),
      deleteProject: vi.fn(async () => undefined),
      getLlmConfig: vi.fn(async () => makeLlmConfig(true)),
      updateLlmConfig: vi.fn(async () => makeLlmConfig(true)),
      tuneProject,
    };

    render(<App api={api} />);

    const input = await screen.findByLabelText("自然语言调参指令");
    await user.type(input, "把辉光拉到 999");
    await user.click(screen.getByRole("button", { name: "发送调参指令" }));

    expect(
      await screen.findByText(/AI 输出未通过强校验，已拦截且未修改原工程配置/),
    ).toBeInTheDocument();
    // Original spectrum style untouched
    expect(screen.getByLabelText("频谱形态")).toHaveValue("waveform");
  });

  it("degrades gracefully with friendly hint when LLM Key is not configured", async () => {
    const initial = buildProject();
    const api: ProjectApiClient = {
      listTemplates: vi.fn(async () => ({ items: TEMPLATES })),
      listProjects: vi.fn(async () => ({ items: [initial], total: 1 })),
      createProject: vi.fn(async () => initial),
      getProject: vi.fn(async () => initial),
      updateProject: vi.fn(async () => initial),
      uploadAssets: vi.fn(async () => initial),
      analyzeProject: vi.fn(async () => initial),
      deleteProject: vi.fn(async () => undefined),
      getLlmConfig: vi.fn(async () => makeLlmConfig(false)),
      updateLlmConfig: vi.fn(async () => makeLlmConfig(false)),
      tuneProject: vi.fn(),
    };

    render(<App api={api} />);

    expect(await screen.findByText(/未配置 LLM API Key/)).toBeInTheDocument();
    // Manual controls remain 100% enabled
    expect(screen.getByLabelText("频谱形态")).not.toBeDisabled();
  });
});
