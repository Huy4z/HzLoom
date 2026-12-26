import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import {
  DEFAULT_VISUAL_COMPONENTS,
  type AiKickstartApplyResponse,
  type AiKickstartProposalResponse,
  type AiTuneProposalResponse,
  type AiTuneResponse,
  type LlmConfigPublicView,
  type PreviewArtifactResponse,
  type ProjectApiClient,
  type RenderJobResponse,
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
  {
    template_id: "anime-ambient",
    version: "2.0.0",
    name: "Anime Ambient",
    description: "Anime Ambient",
    style_tags: ["anime"],
    aspect_ratio: "16:9",
    default_resolution: [1920, 1080],
    default_fps: 60,
    default_components: DEFAULT_VISUAL_COMPONENTS,
  },
];

function buildProject(overrides: Partial<SongProject> = {}): SongProject {
  const pid = overrides.project_id ?? "proj-ai-1";
  return {
    schema_version: "1.0",
    project_id: pid,
    version: 2,
    edit_version: 2,
    notes_version: 3,
    name: "Starlight",
    status: "analyzed",
    created_at: "2026-12-23T09:00:00Z",
    updated_at: "2026-12-23T09:05:00Z",
    archived: false,
    template_id: "cyber-hud",
    visual_components: DEFAULT_VISUAL_COMPONENTS,
    can_undo_ai_tune: false,
    track: {
      title: "原手写标题",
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
      audio: `/api/projects/${pid}/files/audio?v=2`,
      cover: `/api/projects/${pid}/files/cover?v=2`,
      background: null,
      effective_background: `/api/projects/${pid}/files/effective_background?v=2`,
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

describe("AI Preview-Before-Apply, Sensitive Opt-In, Notes Protection & Manual Independence (#47)", () => {
  it("previews AI tune field diffs without writing, keeps sensitive fields unchecked by default, and applies only confirmed selections", async () => {
    const user = userEvent.setup();
    const initial = buildProject();
    const appliedProject = buildProject({
      version: 3,
      edit_version: 3,
      can_undo_ai_tune: true,
      visual_components: {
        ...DEFAULT_VISUAL_COMPONENTS,
        spectrum: {
          ...DEFAULT_VISUAL_COMPONENTS.spectrum,
          style: "particles",
        },
      },
    });
    const proposal: AiTuneProposalResponse = {
      status: "ready",
      can_apply: true,
      message: "建议切换粒子频谱，并可选更换模板与标题。",
      project_id: initial.project_id,
      base_edit_version: 2,
      instruction: "频谱换粒子并推荐模板",
      patch: {
        template_id: "anime-ambient",
        visual_components: { spectrum: { style: "particles" } },
        track: { title: "AI 建议标题" },
      },
      diffs: [
        {
          field: "visual_components.spectrum.style",
          category: "visual_component",
          label: "频谱形态",
          before: "waveform",
          after: "particles",
          sensitive: false,
          protected_hand_edit: false,
          default_selected: true,
        },
        {
          field: "template_id",
          category: "template",
          label: "母版模板",
          before: "cyber-hud",
          after: "anime-ambient",
          sensitive: true,
          protected_hand_edit: false,
          default_selected: false,
        },
        {
          field: "track.title",
          category: "track_metadata",
          label: "曲目名称",
          before: "原手写标题",
          after: "AI 建议标题",
          sensitive: true,
          protected_hand_edit: true,
          default_selected: false,
        },
      ],
      sensitive_fields: ["template_id", "track.title"],
      protected_fields: ["track.title"],
    };

    const proposeAiTune = vi.fn(async () => proposal);
    const applyAiTune = vi.fn(
      async (): Promise<AiTuneResponse> => ({
        status: "applied",
        applied: true,
        message: "已应用 1 项 AI 建议变更。",
        patch: { visual_components: { spectrum: { style: "particles" } } },
        changed_fields: ["spectrum.style"],
        can_undo: true,
        suggest_preview: true,
        project: appliedProject,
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
      updateLlmConfig: vi.fn(async () => makeLlmConfig(true)),
      proposeAiTune,
      applyAiTune,
      tuneProject: vi.fn(),
    };

    render(<App api={api} />);

    const input = await screen.findByLabelText("自然语言调参指令");
    await user.type(input, "频谱换粒子并推荐模板");
    await user.click(screen.getByRole("button", { name: "获取调参建议" }));

    const diffCard = await screen.findByTestId("ai-tune-proposal-card");
    expect(proposeAiTune).toHaveBeenCalledWith(
      "proj-ai-1",
      "频谱换粒子并推荐模板",
    );
    expect(applyAiTune).not.toHaveBeenCalled();

    // Normal diff checked by default; sensitive diffs unchecked by default
    const normalCheckbox = within(diffCard).getByRole("checkbox", {
      name: /频谱形态/,
    });
    const templateCheckbox = within(diffCard).getByRole("checkbox", {
      name: /母版模板/,
    });
    const titleCheckbox = within(diffCard).getByRole("checkbox", {
      name: /曲目名称/,
    });
    expect(normalCheckbox).toBeChecked();
    expect(templateCheckbox).not.toBeChecked();
    expect(titleCheckbox).not.toBeChecked();
    expect(within(diffCard).getByText(/waveform/)).toBeInTheDocument();
    expect(within(diffCard).getByText(/particles/)).toBeInTheDocument();
    expect(within(diffCard).getByText(/已手改/)).toBeInTheDocument();

    // Confirm apply without checking sensitive fields
    await user.click(
      within(diffCard).getByRole("button", { name: "确认应用所选建议" }),
    );
    await waitFor(() => {
      expect(applyAiTune).toHaveBeenCalledWith(
        "proj-ai-1",
        expect.objectContaining({
          expected_edit_version: 2,
          selected_fields: ["visual_components.spectrum.style"],
          authorized_sensitive_fields: [],
        }),
      );
    });
    expect(screen.getByLabelText("频谱形态")).toHaveValue("particles");
  });

  it("marks AI tune proposal as stale and blocks blind apply after user saves a manual edit", async () => {
    const user = userEvent.setup();
    const initial = buildProject({ edit_version: 2 });
    const manuallySaved = buildProject({
      version: 3,
      edit_version: 3,
      track: { ...initial.track, artist: "Manual Artist" },
    });
    const proposal: AiTuneProposalResponse = {
      status: "ready",
      can_apply: true,
      message: "建议切换为柱状频谱。",
      project_id: initial.project_id,
      base_edit_version: 2,
      instruction: "换柱状频谱",
      patch: { visual_components: { spectrum: { style: "bars" } } },
      diffs: [
        {
          field: "visual_components.spectrum.style",
          category: "visual_component",
          label: "频谱形态",
          before: "waveform",
          after: "bars",
          sensitive: false,
          protected_hand_edit: false,
          default_selected: true,
        },
      ],
      sensitive_fields: [],
      protected_fields: [],
    };

    const applyAiTune = vi.fn();
    const api: ProjectApiClient = {
      listTemplates: vi.fn(async () => ({ items: TEMPLATES })),
      listProjects: vi.fn(async () => ({ items: [initial], total: 1 })),
      createProject: vi.fn(async () => initial),
      getProject: vi.fn(async () => initial),
      updateProject: vi.fn(async () => manuallySaved),
      uploadAssets: vi.fn(async () => initial),
      analyzeProject: vi.fn(async () => initial),
      deleteProject: vi.fn(async () => undefined),
      getLlmConfig: vi.fn(async () => makeLlmConfig(true)),
      proposeAiTune: vi.fn(async () => proposal),
      applyAiTune,
    };

    render(<App api={api} />);

    await user.type(
      await screen.findByLabelText("自然语言调参指令"),
      "换柱状频谱",
    );
    await user.click(screen.getByRole("button", { name: "获取调参建议" }));
    const diffCard = await screen.findByTestId("ai-tune-proposal-card");

    // User edits & saves metadata while proposal is open -> edit_version moves 2 -> 3
    const artistInput = screen.getByLabelText("歌手 / 创作者");
    await user.clear(artistInput);
    await user.type(artistInput, "Manual Artist");
    await user.click(screen.getByRole("button", { name: "保存曲目信息" }));

    expect(await within(diffCard).findByText(/已过期/)).toBeInTheDocument();
    expect(
      within(diffCard).getByRole("button", { name: "确认应用所选建议" }),
    ).toBeDisabled();
    expect(applyAiTune).not.toHaveBeenCalled();
  });

  it("shows AI kickstart diffs and copyable notes draft, requiring explicit append or replace when notes exist", async () => {
    const user = userEvent.setup();
    const initial = buildProject({ edit_version: 2, notes_version: 3 });
    const afterApply = buildProject({
      version: 3,
      edit_version: 3,
      notes_version: 4,
      visual_components: {
        ...DEFAULT_VISUAL_COMPONENTS,
        spectrum: { ...DEFAULT_VISUAL_COMPONENTS.spectrum, style: "radial" },
      },
    });
    const ksProposal: AiKickstartProposalResponse = {
      status: "ready",
      source: "llm",
      can_apply: true,
      model: "deepseek-chat",
      rationale: "推荐圆环频谱与柔和辉光。",
      warning: null,
      project_id: initial.project_id,
      base_edit_version: 2,
      base_notes_version: 3,
      patch: {
        template_id: "anime-ambient",
        visual_components: { spectrum: { style: "radial" } },
      },
      diffs: [
        {
          field: "visual_components.spectrum.style",
          category: "visual_component",
          label: "频谱形态",
          before: "waveform",
          after: "radial",
          sensitive: false,
          protected_hand_edit: false,
          default_selected: true,
        },
        {
          field: "template_id",
          category: "template",
          label: "母版模板",
          before: "cyber-hud",
          after: "anime-ambient",
          sensitive: true,
          protected_hand_edit: false,
          default_selected: false,
        },
      ],
      sensitive_fields: ["template_id"],
      protected_fields: ["track.title"],
      notes_draft: "# AI 宣发草稿\n- 推荐标题",
      existing_notes_non_empty: true,
    };

    const applyAiKickstart = vi.fn(
      async (): Promise<AiKickstartApplyResponse> => ({
        applied: true,
        notes_written: true,
        notes_action: "append",
        message: "已确认应用 AI 起手建议。",
        changed_fields: ["spectrum.style"],
        can_undo: true,
        suggest_preview: true,
        project: afterApply,
        notes: {
          content: "已有手写笔记\n\n# AI 宣发草稿\n- 推荐标题",
          notes_relpath: "notes.md",
          notes_version: 4,
          updated_at: "2026-12-23T09:10:00Z",
        },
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
      getNotes: vi.fn(async () => ({
        content: "已有手写笔记",
        notes_relpath: "notes.md",
        notes_version: 3,
        updated_at: "2026-12-23T09:05:00Z",
      })),
      saveNotes: vi.fn(async () => ({
        content: "已有手写笔记",
        notes_relpath: "notes.md",
        notes_version: 3,
        updated_at: "2026-12-23T09:05:00Z",
      })),
      proposeAiKickstart: vi.fn(async () => ksProposal),
      applyAiKickstart,
    };

    render(<App api={api} />);

    await user.click(
      await screen.findByRole("button", { name: "获取 AI 起手建议" }),
    );
    const card = await screen.findByTestId("ai-kickstart-proposal-card");
    expect(within(card).getByText(/AI 宣发草稿/)).toBeInTheDocument();
    expect(
      within(card).getByRole("button", { name: "复制建议笔记" }),
    ).toBeInTheDocument();
    expect(within(card).getByRole("radio", { name: /不修改/ })).toBeChecked();

    await user.click(within(card).getByRole("radio", { name: /追加/ }));
    await user.click(
      within(card).getByRole("button", { name: "确认应用起手建议" }),
    );

    await waitFor(() => {
      expect(applyAiKickstart).toHaveBeenCalledWith(
        "proj-ai-1",
        expect.objectContaining({
          expected_edit_version: 2,
          expected_notes_version: 3,
          notes_action: "append",
          selected_fields: ["visual_components.spectrum.style"],
          authorized_sensitive_fields: [],
        }),
      );
    });
  });

  it("isolates late AI proposal responses across project switches and keeps manual flow usable on AI failure", async () => {
    const user = userEvent.setup();
    const projectA = buildProject({ project_id: "proj-a", name: "Track A" });
    const projectB = buildProject({
      project_id: "proj-b",
      name: "Track B",
      visual_components: {
        ...DEFAULT_VISUAL_COMPONENTS,
        spectrum: { ...DEFAULT_VISUAL_COMPONENTS.spectrum, style: "bars" },
      },
    });
    let resolveLateA: ((v: AiTuneProposalResponse) => void) | null = null;
    const proposeAiTune = vi.fn((pid: string) => {
      if (pid === "proj-a") {
        return new Promise<AiTuneProposalResponse>((resolve) => {
          resolveLateA = resolve;
        });
      }
      return Promise.reject(new Error("Upstream LLM timeout"));
    });
    const renderFramePreview = vi.fn(
      async (): Promise<PreviewArtifactResponse> => ({
        kind: "frame",
        cache_key: "manual-frame",
        cache_hit: false,
        filename: "manual.png",
        url: "/api/projects/proj-b/previews/manual.png",
        width: 1280,
        height: 720,
        frame_time_sec: 42.0,
        elapsed_sec: 0.4,
        created_at: "2026-12-23T09:10:00Z",
      }),
    );
    const startFullRender = vi.fn(
      async (): Promise<RenderJobResponse> => ({
        project_id: "proj-b",
        render_state: {
          job_id: "job-b-1",
          status: "queued",
          phase: "queued",
          preset: "1080p60",
          width: 1920,
          height: 1080,
          fps: 60,
          total_frames: 100,
          completed_frames: 0,
          skipped_frames: 0,
          progress_pct: 0,
          stage_message: "排队中",
          error: null,
          output_relpath: null,
          output_url: null,
          frames_dir_relpath: null,
          resumed: false,
          started_at: null,
          finished_at: null,
        },
        steps: projectB.steps,
        pipeline_logs: [],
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
      proposeAiTune,
      applyAiTune: vi.fn(),
      renderFramePreview,
      startFullRender,
      getRenderStatus: vi.fn(
        async (): Promise<RenderJobResponse> => ({
          project_id: "proj-b",
          render_state: {
            job_id: "job-b-1",
            status: "completed",
            phase: "completed",
            preset: "1080p60",
            width: 1920,
            height: 1080,
            fps: 60,
            total_frames: 100,
            completed_frames: 100,
            skipped_frames: 0,
            progress_pct: 100,
            stage_message: "完成",
            error: null,
            output_relpath: "output/final.mp4",
            output_url: "/api/projects/proj-b/output/final.mp4",
            frames_dir_relpath: null,
            resumed: false,
            started_at: null,
            finished_at: null,
          },
          steps: projectB.steps,
          pipeline_logs: [],
        }),
      ),
    };

    render(<App api={api} />);

    // Start AI propose on Project A, then switch to Project B before A resolves
    await user.type(await screen.findByLabelText("自然语言调参指令"), "换粒子");
    await user.click(screen.getByRole("button", { name: "获取调参建议" }));
    await user.click(screen.getByRole("button", { name: /Track B/ }));
    await waitFor(() => {
      expect(screen.getByLabelText("频谱形态")).toHaveValue("bars");
    });

    // Late response for A resolves -> must NOT leak proposal card into B
    resolveLateA!({
      status: "ready",
      can_apply: true,
      message: "来自 A 的迟到建议",
      project_id: "proj-a",
      base_edit_version: 2,
      instruction: "换粒子",
      patch: { visual_components: { spectrum: { style: "particles" } } },
      diffs: [
        {
          field: "visual_components.spectrum.style",
          category: "visual_component",
          label: "频谱形态",
          before: "waveform",
          after: "particles",
          sensitive: false,
          protected_hand_edit: false,
          default_selected: true,
        },
      ],
      sensitive_fields: [],
      protected_fields: [],
    });
    await waitFor(() => {
      expect(
        screen.queryByTestId("ai-tune-proposal-card"),
      ).not.toBeInTheDocument();
    });

    // On Project B, AI timeout error does NOT block manual preview or full export
    await user.type(screen.getByLabelText("自然语言调参指令"), "超时测试");
    await user.click(screen.getByRole("button", { name: "获取调参建议" }));
    expect(await screen.findByText(/Upstream LLM timeout/)).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: /单帧快览/ }));
    await waitFor(() => {
      expect(renderFramePreview).toHaveBeenCalledTimes(1);
    });
    await user.click(screen.getByRole("button", { name: /开始全片渲染/ }));
    await waitFor(() => {
      expect(startFullRender).toHaveBeenCalledTimes(1);
    });
  });

  it("sends authorized_sensitive_fields when user explicitly checks sensitive fields and supports local default kickstart when unconfigured", async () => {
    const user = userEvent.setup();
    const initial = buildProject({ edit_version: 2, notes_version: 3 });
    const updatedProject = buildProject({
      version: 3,
      edit_version: 3,
      template_id: "anime-ambient",
    });
    const fallbackProposal: AiKickstartProposalResponse = {
      status: "unconfigured",
      source: "deterministic_fallback",
      can_apply: true,
      model: null,
      rationale: "根据 BPM 自动匹配确定性默认方案。",
      warning: "未配置自定义 LLM 接口或 API Key，已安全回退至确定性默认方案。",
      project_id: initial.project_id,
      base_edit_version: 2,
      base_notes_version: 3,
      patch: { template_id: "anime-ambient", visual_components: {} },
      diffs: [
        {
          field: "template_id",
          category: "template",
          label: "母版模板",
          before: "cyber-hud",
          after: "anime-ambient",
          sensitive: true,
          protected_hand_edit: false,
          default_selected: false,
        },
      ],
      sensitive_fields: ["template_id"],
      protected_fields: ["track.title"],
      notes_draft: "# 本地默认宣发笔记\n",
      existing_notes_non_empty: true,
    };

    const applyAiKickstart = vi.fn(
      async (): Promise<AiKickstartApplyResponse> => ({
        applied: true,
        notes_written: true,
        notes_action: "replace",
        message: "已确认应用 AI 起手建议。",
        changed_fields: ["template_id"],
        can_undo: true,
        suggest_preview: true,
        project: updatedProject,
        notes: {
          content: "# 本地默认宣发笔记\n",
          notes_relpath: "notes.md",
          notes_version: 4,
          updated_at: "2026-12-23T09:12:00Z",
        },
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
      getLlmConfig: vi.fn(async () => makeLlmConfig(false)),
      getNotes: vi.fn(async () => ({
        content: "旧手写笔记",
        notes_relpath: "notes.md",
        notes_version: 3,
        updated_at: "2026-12-23T09:05:00Z",
      })),
      proposeAiKickstart: vi.fn(async () => fallbackProposal),
      applyAiKickstart,
    };

    render(<App api={api} />);

    // Unconfigured LLM offers local default suggestion without writing
    await user.click(
      await screen.findByRole("button", { name: "获取本地默认建议" }),
    );
    const card = await screen.findByTestId("ai-kickstart-proposal-card");
    expect(within(card).getByText(/未自动写入/)).toBeInTheDocument();
    expect(applyAiKickstart).not.toHaveBeenCalled();

    // Explicitly opt in to sensitive template_id and explicit replace notes
    const tplBox = within(card).getByRole("checkbox", { name: /母版模板/ });
    expect(tplBox).not.toBeChecked();
    await user.click(tplBox);
    await user.click(within(card).getByRole("radio", { name: /替换现有笔记/ }));
    await user.click(
      within(card).getByRole("button", { name: "确认应用起手建议" }),
    );

    await waitFor(() => {
      expect(applyAiKickstart).toHaveBeenCalledWith(
        "proj-ai-1",
        expect.objectContaining({
          expected_edit_version: 2,
          expected_notes_version: 3,
          selected_fields: ["template_id"],
          authorized_sensitive_fields: ["template_id"],
          notes_action: "replace",
        }),
      );
    });
  });

  it("never preselects sensitive diffs even when server marks default_selected, and respects default_selected=false for template-coupled visual diffs", async () => {
    const user = userEvent.setup();
    const initial = buildProject({ edit_version: 2, notes_version: 3 });
    const tuneDiffs = [
      {
        field: "visual_components.spectrum.style",
        category: "visual_component" as const,
        label: "频谱形态",
        before: "waveform",
        after: "particles",
        sensitive: false,
        protected_hand_edit: false,
        default_selected: true,
      },
      {
        field: "template_id",
        category: "template" as const,
        label: "母版模板",
        before: "cyber-hud",
        after: "anime-ambient",
        sensitive: true,
        protected_hand_edit: false,
        default_selected: true,
      },
      {
        field: "visual_components.cover.shape",
        category: "visual_component" as const,
        label: "封面形态",
        before: "square",
        after: "circle",
        sensitive: false,
        protected_hand_edit: false,
        default_selected: false,
      },
    ];
    const tuneProposal: AiTuneProposalResponse = {
      status: "ready",
      can_apply: true,
      message: "建议切换模板及配套视觉参数。",
      project_id: initial.project_id,
      base_edit_version: 2,
      instruction: "切模板",
      patch: {
        template_id: "anime-ambient",
        visual_components: {
          spectrum: { style: "particles" },
          cover: { shape: "circle" },
        },
      },
      diffs: tuneDiffs,
      sensitive_fields: ["template_id"],
      protected_fields: [],
    };
    const kickstartProposal: AiKickstartProposalResponse = {
      status: "ready",
      source: "llm",
      can_apply: true,
      model: "deepseek-chat",
      rationale: "推荐切换模板与配套视觉参数。",
      warning: null,
      project_id: initial.project_id,
      base_edit_version: 2,
      base_notes_version: 3,
      patch: {
        template_id: "anime-ambient",
        visual_components: {
          spectrum: { style: "particles" },
          cover: { shape: "circle" },
        },
      },
      diffs: tuneDiffs,
      sensitive_fields: ["template_id"],
      protected_fields: [],
      notes_draft: "",
      existing_notes_non_empty: false,
    };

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
      proposeAiTune: vi.fn(async () => tuneProposal),
      applyAiTune: vi.fn(),
      proposeAiKickstart: vi.fn(async () => kickstartProposal),
      applyAiKickstart: vi.fn(),
      getNotes: vi.fn(async () => ({
        content: "旧手写笔记",
        notes_relpath: "notes.md",
        notes_version: 3,
        updated_at: "2026-12-23T09:05:00Z",
      })),
    };

    render(<App api={api} />);

    await user.type(await screen.findByLabelText("自然语言调参指令"), "切模板");
    await user.click(screen.getByRole("button", { name: "获取调参建议" }));
    const tuneCard = await screen.findByTestId("ai-tune-proposal-card");
    expect(
      within(tuneCard).getByRole("checkbox", { name: /频谱形态/ }),
    ).toBeChecked();
    expect(
      within(tuneCard).getByRole("checkbox", { name: /母版模板/ }),
    ).not.toBeChecked();
    expect(
      within(tuneCard).getByRole("checkbox", { name: /封面形态/ }),
    ).not.toBeChecked();

    await user.click(screen.getByRole("button", { name: "获取 AI 起手建议" }));
    const kickCard = await screen.findByTestId("ai-kickstart-proposal-card");
    expect(
      within(kickCard).getByRole("checkbox", { name: /频谱形态/ }),
    ).toBeChecked();
    expect(
      within(kickCard).getByRole("checkbox", { name: /母版模板/ }),
    ).not.toBeChecked();
    expect(
      within(kickCard).getByRole("checkbox", { name: /封面形态/ }),
    ).not.toBeChecked();
  });

  it("honors can_apply=false on AI kickstart proposals and shows the reason with apply disabled", async () => {
    const user = userEvent.setup();
    const initial = buildProject({ edit_version: 2, notes_version: 3 });
    const proposal: AiKickstartProposalResponse = {
      status: "rejected",
      source: "llm",
      can_apply: false,
      model: "deepseek-chat",
      rationale: "当前模板缺少手改场景所需资源，无法安全应用。",
      warning: "当前模板缺少手改场景所需资源，请先补齐资源或手动调整。",
      project_id: initial.project_id,
      base_edit_version: 2,
      base_notes_version: 3,
      patch: { visual_components: { spectrum: { style: "particles" } } },
      diffs: [
        {
          field: "visual_components.spectrum.style",
          category: "visual_component",
          label: "频谱形态",
          before: "waveform",
          after: "particles",
          sensitive: false,
          protected_hand_edit: false,
          default_selected: true,
        },
      ],
      sensitive_fields: [],
      protected_fields: [],
      notes_draft: "# 草稿",
      existing_notes_non_empty: true,
    };
    const applyAiKickstart = vi.fn();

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
      proposeAiKickstart: vi.fn(async () => proposal),
      applyAiKickstart,
      getNotes: vi.fn(async () => ({
        content: "旧手写笔记",
        notes_relpath: "notes.md",
        notes_version: 3,
        updated_at: "2026-12-23T09:05:00Z",
      })),
    };

    render(<App api={api} />);
    await user.click(
      await screen.findByRole("button", { name: "获取 AI 起手建议" }),
    );
    const card = await screen.findByTestId("ai-kickstart-proposal-card");
    expect(
      within(card).getByTestId("ai-kickstart-cannot-apply"),
    ).toHaveTextContent(/当前模板缺少手改场景所需资源/);
    const applyBtn = within(card).getByRole("button", {
      name: "确认应用起手建议",
    });
    expect(applyBtn).toBeDisabled();
    await user.click(applyBtn);
    expect(applyAiKickstart).not.toHaveBeenCalled();
  });
});
