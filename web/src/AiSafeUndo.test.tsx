import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import {
  DEFAULT_VISUAL_COMPONENTS,
  type AiTuneResponse,
  type AiTuneUndoResponse,
  type LlmConfigPublicView,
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

function buildProject(overrides: Partial<SongProject> = {}): SongProject {
  const pid = overrides.project_id ?? "proj-undo-1";
  return {
    schema_version: "1.0",
    project_id: pid,
    version: 3,
    edit_version: 3,
    notes_version: 1,
    name: "Starlight",
    status: "analyzed",
    created_at: "2026-12-23T09:00:00Z",
    updated_at: "2026-12-23T09:05:00Z",
    archived: false,
    template_id: "cyber-hud",
    visual_components: DEFAULT_VISUAL_COMPONENTS,
    can_undo_ai_tune: true,
    track: {
      title: "手动保留标题",
      artist: "Luna",
      genre: "Synthwave",
      duration_sec: 120.0,
      sample_rate: 48000,
      channels: 2,
      has_embedded_cover: true,
      source_filename: "starlight.wav",
      metadata_source: "manual",
      manual_fields: ["title"],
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
      climax: {
        start_sec: 40.0,
        end_sec: 45.0,
        duration_sec: 5.0,
        energy_score: 0.85,
      },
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
      audio: `/api/projects/${pid}/files/audio?v=3`,
      cover: `/api/projects/${pid}/files/cover?v=3`,
      background: null,
      effective_background: `/api/projects/${pid}/files/effective_background?v=3`,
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

describe("Safe Field-Level AI Undo & Cross-Project Isolation (#48)", () => {
  it("reverts only AI-touched fields while preserving unrelated manual edits in the workbench", async () => {
    const user = userEvent.setup();
    const beforeUndo = buildProject({
      version: 4,
      edit_version: 4,
      can_undo_ai_tune: true,
      visual_components: {
        ...DEFAULT_VISUAL_COMPONENTS,
        spectrum: {
          ...DEFAULT_VISUAL_COMPONENTS.spectrum,
          style: "particles",
        },
        cover: {
          ...DEFAULT_VISUAL_COMPONENTS.cover,
          shape: "circle",
        },
        effects: {
          ...DEFAULT_VISUAL_COMPONENTS.effects,
          bloom_intensity: 1.25,
        },
      },
    });
    const afterUndo = buildProject({
      version: 5,
      edit_version: 5,
      can_undo_ai_tune: false,
      visual_components: {
        ...DEFAULT_VISUAL_COMPONENTS,
        spectrum: {
          ...DEFAULT_VISUAL_COMPONENTS.spectrum,
          style: "waveform",
        },
        cover: {
          ...DEFAULT_VISUAL_COMPONENTS.cover,
          shape: "circle",
        },
        effects: {
          ...DEFAULT_VISUAL_COMPONENTS.effects,
          bloom_intensity: 0.6,
        },
      },
    });

    let current = beforeUndo;
    const undoAiTune = vi.fn(async (): Promise<AiTuneUndoResponse> => {
      current = afterUndo;
      return {
        reverted: true,
        status: "reverted",
        message:
          "已安全撤回最近一次 AI 修改（已还原 2 项字段，其余手动修改已保留）。",
        restored_fields: [
          "visual_components.spectrum.style",
          "visual_components.effects.bloom_intensity",
        ],
        conflict_fields: [],
        conflicts: [],
        can_undo: false,
        project: afterUndo,
      };
    });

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
      proposeAiTune: vi.fn(),
      applyAiTune: vi.fn(),
      undoAiTune,
    };

    render(<App api={api} />);

    expect(await screen.findByLabelText("频谱形态")).toHaveValue("particles");
    expect(screen.getByLabelText("封面框形状")).toHaveValue("circle");
    expect(screen.getByLabelText("曲目名称")).toHaveValue("手动保留标题");

    await user.click(screen.getByRole("button", { name: "撤回上次 AI 调参" }));
    await waitFor(() => {
      expect(undoAiTune).toHaveBeenCalledWith("proj-undo-1");
    });

    expect(screen.getByLabelText("频谱形态")).toHaveValue("waveform");
    expect(screen.getByLabelText("封面框形状")).toHaveValue("circle");
    expect(screen.getByLabelText("曲目名称")).toHaveValue("手动保留标题");
    expect(
      screen.queryByRole("button", { name: "撤回上次 AI 调参" }),
    ).not.toBeInTheDocument();
  });

  it("displays conflicting fields and leaves workbench controls untouched when a field was manually modified", async () => {
    const user = userEvent.setup();
    const current = buildProject({
      version: 4,
      edit_version: 4,
      can_undo_ai_tune: true,
      visual_components: {
        ...DEFAULT_VISUAL_COMPONENTS,
        spectrum: {
          ...DEFAULT_VISUAL_COMPONENTS.spectrum,
          style: "particles",
        },
        effects: {
          ...DEFAULT_VISUAL_COMPONENTS.effects,
          bloom_intensity: 1.8,
        },
      },
    });

    const undoAiTune = vi.fn(
      async (): Promise<AiTuneUndoResponse> => ({
        reverted: false,
        status: "conflict",
        message:
          "无法安全撤回最近一次 AI 修改：以下字段在 AI 应用后已被修改，未写入任何撤回内容，已保留当前值：光学辉光强度（visual_components.effects.bloom_intensity）。",
        restored_fields: [],
        conflict_fields: ["visual_components.effects.bloom_intensity"],
        conflicts: [
          {
            field: "visual_components.effects.bloom_intensity",
            label: "光学辉光强度",
            ai_before: 0.6,
            ai_after: 1.25,
            current: 1.8,
          },
        ],
        can_undo: false,
        project: current,
      }),
    );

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
      proposeAiTune: vi.fn(),
      applyAiTune: vi.fn(),
      undoAiTune,
    };

    render(<App api={api} />);

    await user.click(
      await screen.findByRole("button", { name: "撤回上次 AI 调参" }),
    );
    const conflictBox = await screen.findByTestId("ai-undo-conflict-details");
    expect(within(conflictBox).getByText(/光学辉光强度/)).toBeInTheDocument();
    expect(
      within(conflictBox).getByText(
        /visual_components\.effects\.bloom_intensity/,
      ),
    ).toBeInTheDocument();
    expect(within(conflictBox).getByText(/1\.25/)).toBeInTheDocument();
    expect(within(conflictBox).getByText(/1\.8/)).toBeInTheDocument();
    // Controls must remain untouched (no partial revert)
    expect(screen.getByLabelText("频谱形态")).toHaveValue("particles");
  });

  it("prevents duplicate undo submissions and syncs nothing_to_undo without rewriting", async () => {
    const user = userEvent.setup();
    const initial = buildProject({ can_undo_ai_tune: true });
    const syncedAlreadyUndone = buildProject({ can_undo_ai_tune: false });

    let resolveUndo: ((res: AiTuneUndoResponse) => void) | null = null;
    const undoAiTune = vi.fn(
      () =>
        new Promise<AiTuneUndoResponse>((resolve) => {
          resolveUndo = resolve;
        }),
    );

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
      proposeAiTune: vi.fn(),
      applyAiTune: vi.fn(),
      undoAiTune,
    };

    render(<App api={api} />);

    const undoBtn = await screen.findByRole("button", {
      name: "撤回上次 AI 调参",
    });
    await user.click(undoBtn);
    await user.click(undoBtn);
    expect(undoAiTune).toHaveBeenCalledTimes(1);

    resolveUndo!({
      reverted: false,
      status: "nothing_to_undo",
      message: "当前没有可撤回的 AI 修改记录，未执行写入。",
      restored_fields: [],
      conflict_fields: [],
      conflicts: [],
      can_undo: false,
      project: syncedAlreadyUndone,
    });

    expect(
      await screen.findByText(/当前没有可撤回的 AI 修改记录/),
    ).toBeInTheDocument();
    await waitFor(() => {
      expect(
        screen.queryByRole("button", { name: "撤回上次 AI 调参" }),
      ).not.toBeInTheDocument();
    });
  });

  it("isolates late AI undo and apply responses from Project A after switching to Project B", async () => {
    const user = userEvent.setup();
    const projectA = buildProject({
      project_id: "proj-a",
      name: "Track A",
      can_undo_ai_tune: true,
      visual_components: {
        ...DEFAULT_VISUAL_COMPONENTS,
        spectrum: { ...DEFAULT_VISUAL_COMPONENTS.spectrum, style: "particles" },
      },
    });
    const projectAReverted = buildProject({
      project_id: "proj-a",
      name: "Track A",
      version: 4,
      edit_version: 4,
      can_undo_ai_tune: false,
      visual_components: {
        ...DEFAULT_VISUAL_COMPONENTS,
        spectrum: { ...DEFAULT_VISUAL_COMPONENTS.spectrum, style: "waveform" },
      },
    });
    const projectB = buildProject({
      project_id: "proj-b",
      name: "Track B",
      can_undo_ai_tune: false,
      visual_components: {
        ...DEFAULT_VISUAL_COMPONENTS,
        spectrum: { ...DEFAULT_VISUAL_COMPONENTS.spectrum, style: "bars" },
      },
    });

    let resolveUndoA: ((res: AiTuneUndoResponse) => void) | null = null;
    const undoAiTune = vi.fn(
      () =>
        new Promise<AiTuneUndoResponse>((resolve) => {
          resolveUndoA = resolve;
        }),
    );

    const api: ProjectApiClient = {
      listTemplates: vi.fn(async () => ({ items: TEMPLATES })),
      listProjects: vi.fn(async () => ({
        items: [projectA, projectB],
        total: 2,
      })),
      createProject: vi.fn(async () => projectA),
      getProject: vi.fn(async (pid) =>
        pid === "proj-b" ? projectB : projectA,
      ),
      updateProject: vi.fn(async () => projectB),
      uploadAssets: vi.fn(async () => projectB),
      analyzeProject: vi.fn(async () => projectB),
      deleteProject: vi.fn(async () => undefined),
      getLlmConfig: vi.fn(async () => makeLlmConfig(true)),
      proposeAiTune: vi.fn(),
      applyAiTune: vi.fn(
        async (): Promise<AiTuneResponse> => ({
          status: "applied",
          applied: true,
          message: "ok",
          patch: {},
          changed_fields: [],
          can_undo: true,
          suggest_preview: false,
          project: projectA,
        }),
      ),
      undoAiTune,
    };

    render(<App api={api} />);

    await user.click(
      await screen.findByRole("button", { name: "撤回上次 AI 调参" }),
    );
    await user.click(screen.getByRole("button", { name: /Track B/ }));
    await waitFor(() => {
      expect(screen.getByLabelText("频谱形态")).toHaveValue("bars");
    });

    resolveUndoA!({
      reverted: true,
      status: "reverted",
      message: "来自 A 的撤回成功回包",
      restored_fields: ["visual_components.spectrum.style"],
      conflict_fields: [],
      conflicts: [],
      can_undo: false,
      project: projectAReverted,
    });

    await waitFor(() => {
      expect(screen.getByLabelText("频谱形态")).toHaveValue("bars");
    });
    expect(screen.queryByText(/来自 A 的撤回成功回包/)).not.toBeInTheDocument();
  });

  it("isolates late AI apply responses from Project A and allows undo when LLM is unconfigured", async () => {
    const user = userEvent.setup();
    const projectA = buildProject({
      project_id: "proj-a",
      name: "Track A",
      can_undo_ai_tune: false,
    });
    const projectAApplied = buildProject({
      project_id: "proj-a",
      name: "Track A",
      version: 4,
      edit_version: 4,
      can_undo_ai_tune: true,
      visual_components: {
        ...DEFAULT_VISUAL_COMPONENTS,
        spectrum: { ...DEFAULT_VISUAL_COMPONENTS.spectrum, style: "particles" },
      },
    });
    const projectB = buildProject({
      project_id: "proj-b",
      name: "Track B",
      can_undo_ai_tune: true,
      visual_components: {
        ...DEFAULT_VISUAL_COMPONENTS,
        spectrum: { ...DEFAULT_VISUAL_COMPONENTS.spectrum, style: "radial" },
      },
    });
    const projectBReverted = buildProject({
      project_id: "proj-b",
      name: "Track B",
      version: 4,
      edit_version: 4,
      can_undo_ai_tune: false,
      visual_components: {
        ...DEFAULT_VISUAL_COMPONENTS,
        spectrum: { ...DEFAULT_VISUAL_COMPONENTS.spectrum, style: "waveform" },
      },
    });

    let resolveTuneA: ((res: AiTuneResponse) => void) | null = null;
    const tuneProject = vi.fn(
      () =>
        new Promise<AiTuneResponse>((resolve) => {
          resolveTuneA = resolve;
        }),
    );
    const undoAiTune = vi.fn(
      async (): Promise<AiTuneUndoResponse> => ({
        reverted: true,
        status: "reverted",
        message: "已安全撤回 B 的 AI 修改。",
        restored_fields: ["visual_components.spectrum.style"],
        conflict_fields: [],
        conflicts: [],
        can_undo: false,
        project: projectBReverted,
      }),
    );

    const api: ProjectApiClient = {
      listTemplates: vi.fn(async () => ({ items: TEMPLATES })),
      listProjects: vi.fn(async () => ({
        items: [projectA, projectB],
        total: 2,
      })),
      createProject: vi.fn(async () => projectA),
      getProject: vi.fn(async (pid) =>
        pid === "proj-b" ? projectB : projectA,
      ),
      updateProject: vi.fn(async () => projectB),
      uploadAssets: vi.fn(async () => projectB),
      analyzeProject: vi.fn(async () => projectB),
      deleteProject: vi.fn(async () => undefined),
      getLlmConfig: vi.fn(async () => makeLlmConfig(true)),
      tuneProject,
      undoAiTune,
    };

    render(<App api={api} />);

    // Start legacy AI tune on Track A, switch to Track B before it resolves
    await user.type(await screen.findByLabelText("自然语言调参指令"), "换粒子");
    await user.click(screen.getByRole("button", { name: "发送调参指令" }));
    await user.click(screen.getByRole("button", { name: /Track B/ }));
    await waitFor(() => {
      expect(screen.getByLabelText("频谱形态")).toHaveValue("radial");
    });

    // Late apply response from Track A must NOT affect Track B
    resolveTuneA!({
      status: "applied",
      applied: true,
      message: "来自 A 的迟到调参结果",
      patch: { visual_components: { spectrum: { style: "particles" } } },
      changed_fields: ["spectrum.style"],
      can_undo: true,
      suggest_preview: true,
      project: projectAApplied,
    });
    await waitFor(() => {
      expect(screen.getByLabelText("频谱形态")).toHaveValue("radial");
    });
    expect(screen.queryByText(/来自 A 的迟到调参结果/)).not.toBeInTheDocument();

    // Track B can still undo independently
    await user.click(screen.getByRole("button", { name: "撤回上次 AI 调参" }));
    await waitFor(() => {
      expect(undoAiTune).toHaveBeenCalledWith("proj-b");
    });
    expect(screen.getByLabelText("频谱形态")).toHaveValue("waveform");
  });
});
