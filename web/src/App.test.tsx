import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import {
  formatApiErrorDetail,
  type ProjectApiClient,
  type SongProject,
} from "./api/projects";
import { App } from "./App";

function buildProject(overrides: Partial<SongProject> = {}): SongProject {
  const base: SongProject = {
    schema_version: "1.0",
    project_id: "proj-alpha",
    version: 1,
    name: "Untitled Track",
    status: "draft",
    created_at: "2026-12-23T09:00:00Z",
    updated_at: "2026-12-23T09:00:00Z",
    archived: false,
    template_id: "cyber-hud",
    track: {
      title: "",
      artist: "",
      genre: "Electronic",
      duration_sec: null,
      sample_rate: null,
      channels: null,
      has_embedded_cover: false,
      source_filename: null,
      metadata_source: "filename_fallback",
    },
    assets: {
      audio_filename: null,
      audio_relpath: null,
      cover_filename: null,
      cover_relpath: null,
      cover_source: "none",
      background_filename: null,
      background_relpath: null,
      background_source: "none",
    },
    audio_overview: null,
    audio_features_relpath: null,
    steps: {
      upload: "pending",
      analyze: "pending",
      preview: "pending",
      render: "pending",
    },
    notes_relpath: "notes.md",
    effective_background_relpath: null,
    uses_default_music_icon: true,
    needs_cover_reminder: false,
    cover_reminder_message: null,
    asset_urls: {
      audio: null,
      cover: null,
      background: null,
      effective_background: null,
    },
  };
  return { ...base, ...overrides };
}

function buildAnalyzedNoCoverProject(): SongProject {
  return buildProject({
    project_id: "peppsen-20261223-abc123",
    version: 2,
    name: "A Place Of Our Own",
    status: "analyzed",
    track: {
      title: "A Place Of Our Own",
      artist: "Peppsen",
      genre: "Electronic",
      duration_sec: 238.1,
      sample_rate: 48000,
      channels: 2,
      has_embedded_cover: false,
      source_filename: "Peppsen - A Place Of Our Own.mp3",
      metadata_source: "filename_fallback",
    },
    assets: {
      audio_filename: "Peppsen - A Place Of Our Own.mp3",
      audio_relpath: "inputs/audio.mp3",
      cover_filename: null,
      cover_relpath: null,
      cover_source: "none",
      background_filename: null,
      background_relpath: null,
      background_source: "none",
    },
    audio_overview: {
      bpm: 99.4,
      duration_sec: 238.1,
      fps: 60,
      num_frames: 14286,
      bands_count: 64,
      climax: {
        start_sec: 71.5,
        end_sec: 76.5,
        duration_sec: 5.0,
        energy_score: 0.87,
      },
      loudness_curve: [0.15, 0.25, 0.62, 0.89, 0.94, 0.48],
      bass_curve: [0.1, 0.2, 0.58, 0.85, 0.91, 0.4],
      cover_palette: ["#FF2244", "#38E4FF", "#101420"],
      beat_count: 392,
      stems_enabled: false,
      stems_available: [],
      analyzed_at: "2026-12-23T09:05:00Z",
    },
    audio_features_relpath: "audio_features.json",
    steps: {
      upload: "completed",
      analyze: "completed",
      preview: "pending",
      render: "pending",
    },
    uses_default_music_icon: true,
    needs_cover_reminder: true,
    cover_reminder_message:
      "未检测到音频内嵌封面且尚未上传封面图，渲染将默认使用简约音乐图标占位；建议上传封面图以获得更佳视觉效果（不阻塞后续制作）。",
    asset_urls: {
      audio: "/api/projects/peppsen-20261223-abc123/files/audio?v=2",
      cover: null,
      background: null,
      effective_background: null,
    },
  });
}

function createStubApi(overrides: Partial<ProjectApiClient> = {}): ProjectApiClient {
  return {
    listProjects: vi.fn().mockResolvedValue({ items: [], total: 0 }),
    createProject: vi.fn().mockResolvedValue(buildProject()),
    getProject: vi.fn().mockResolvedValue(buildProject()),
    updateProject: vi.fn().mockResolvedValue(buildProject()),
    uploadAssets: vi.fn().mockResolvedValue(buildAnalyzedNoCoverProject()),
    analyzeProject: vi.fn().mockResolvedValue(buildAnalyzedNoCoverProject()),
    deleteProject: vi.fn().mockResolvedValue(undefined),
    ...overrides,
  };
}

describe("HzLoom Web Workbench", () => {
  it("creates a project, uploads untagged audio, displays analysis and non-blocking cover reminder, then resolves cover reuse", async () => {
    const user = userEvent.setup();
    const draft = buildProject({ project_id: "peppsen-20261223-abc123", name: "Untitled Track" });
    const analyzedNoCover = buildAnalyzedNoCoverProject();
    const withCoverReuse: SongProject = {
      ...analyzedNoCover,
      version: 3,
      assets: {
        ...analyzedNoCover.assets,
        cover_filename: "cover.png",
        cover_relpath: "inputs/cover.png",
        cover_source: "uploaded",
        background_source: "cover_reuse",
      },
      effective_background_relpath: "inputs/cover.png",
      uses_default_music_icon: false,
      needs_cover_reminder: false,
      cover_reminder_message: null,
      asset_urls: {
        ...analyzedNoCover.asset_urls,
        cover: "/api/projects/peppsen-20261223-abc123/files/cover?v=3",
        effective_background:
          "/api/projects/peppsen-20261223-abc123/files/effective_background?v=3",
      },
    };

    const uploadAssets = vi
      .fn()
      .mockResolvedValueOnce(analyzedNoCover)
      .mockResolvedValueOnce(withCoverReuse);

    const api = createStubApi({
      listProjects: vi
        .fn()
        .mockResolvedValueOnce({ items: [], total: 0 })
        .mockResolvedValueOnce({ items: [analyzedNoCover], total: 1 })
        .mockResolvedValue({ items: [withCoverReuse], total: 1 }),
      createProject: vi.fn().mockResolvedValue(draft),
      uploadAssets,
    });

    render(<App api={api} />);

    await screen.findByRole("heading", { name: /创建新曲目工程/i });

    const audioFile = new File(["fake-mp3"], "Peppsen - A Place Of Our Own.mp3", {
      type: "audio/mpeg",
    });
    const audioInput = screen.getByLabelText(/原曲音频/i);
    await user.upload(audioInput, audioFile);

    await user.click(screen.getByRole("button", { name: /上传素材并极速分析/i }));

    await waitFor(() => {
      expect(api.createProject).toHaveBeenCalledTimes(1);
      expect(uploadAssets).toHaveBeenCalledWith(
        "peppsen-20261223-abc123",
        expect.objectContaining({ audio: audioFile, autoAnalyze: true }),
      );
    });

    // Extracted metadata, BPM, climax window, default music icon, and cover reminder appear
    expect(await screen.findByDisplayValue("A Place Of Our Own")).toBeInTheDocument();
    expect(screen.getByDisplayValue("Peppsen")).toBeInTheDocument();
    expect(screen.getByText(/99\.4/)).toBeInTheDocument();
    expect(
      within(screen.getByTestId("energy-timeline")).getByText(/1:11\s*→\s*1:16/),
    ).toBeInTheDocument();
    expect(screen.getByTestId("default-music-icon")).toBeInTheDocument();

    const reminder = screen.getByRole("status");
    expect(reminder).toHaveTextContent(/简约音乐图标占位/);
    expect(reminder).toHaveTextContent(/建议上传封面图/);

    // Upload cover image via quick upload in the reminder banner -> clears reminder & reuses as backdrop
    const coverFile = new File(["png-bytes"], "cover.png", { type: "image/png" });
    const quickCoverInput = screen.getByLabelText(/立即补充封面图/i);
    await user.upload(quickCoverInput, coverFile);

    await waitFor(() => {
      expect(uploadAssets).toHaveBeenLastCalledWith(
        "peppsen-20261223-abc123",
        expect.objectContaining({ cover: coverFile, autoAnalyze: false }),
      );
    });

    await waitFor(() => {
      expect(screen.queryByText(/建议上传封面图/)).not.toBeInTheDocument();
    });
    expect(screen.getByText(/自动复用封面铺底/)).toBeInTheDocument();
  });

  it("lists historical projects and reopens a selected project to restore full state", async () => {
    const user = userEvent.setup();
    const projOne = buildAnalyzedNoCoverProject();
    const projTwo = buildProject({
      project_id: "starlight-20261223-xyz789",
      name: "Starlight Echo",
      status: "analyzed",
      track: {
        title: "Starlight Echo",
        artist: "Aoi Kaze",
        genre: "Future Bass",
        duration_sec: 195.0,
        sample_rate: 44100,
        channels: 2,
        has_embedded_cover: true,
        source_filename: "starlight.flac",
        metadata_source: "tags",
      },
      assets: {
        audio_filename: "starlight.flac",
        audio_relpath: "inputs/audio.flac",
        cover_filename: "embedded_cover.png",
        cover_relpath: "inputs/cover.png",
        cover_source: "embedded",
        background_filename: null,
        background_relpath: null,
        background_source: "cover_reuse",
      },
      audio_overview: {
        bpm: 142.0,
        duration_sec: 195.0,
        fps: 60,
        num_frames: 11700,
        bands_count: 64,
        climax: {
          start_sec: 60.0,
          end_sec: 65.0,
          duration_sec: 5.0,
          energy_score: 0.92,
        },
        loudness_curve: [0.2, 0.5, 0.9, 0.8],
        bass_curve: [0.15, 0.45, 0.88, 0.75],
        cover_palette: ["#FA285A", "#38E4FF", "#101420"],
        beat_count: 460,
        stems_enabled: false,
        stems_available: [],
        analyzed_at: "2026-12-23T09:10:00Z",
      },
      steps: {
        upload: "completed",
        analyze: "completed",
        preview: "pending",
        render: "pending",
      },
      effective_background_relpath: "inputs/cover.png",
      uses_default_music_icon: false,
      needs_cover_reminder: false,
      cover_reminder_message: null,
      asset_urls: {
        audio: "/api/projects/starlight-20261223-xyz789/files/audio?v=1",
        cover: "/api/projects/starlight-20261223-xyz789/files/cover?v=1",
        background: null,
        effective_background:
          "/api/projects/starlight-20261223-xyz789/files/effective_background?v=1",
      },
    });

    const api = createStubApi({
      listProjects: vi.fn().mockResolvedValue({ items: [projOne, projTwo], total: 2 }),
      getProject: vi.fn().mockImplementation(async (id: string) => {
        return id === projTwo.project_id ? projTwo : projOne;
      }),
    });

    render(<App api={api} />);

    // First project loads automatically, both appear in sidebar history list
    expect(await screen.findByDisplayValue("A Place Of Our Own")).toBeInTheDocument();
    const secondBtn = screen.getByRole("button", { name: /Starlight Echo/i });

    await user.click(secondBtn);

    await waitFor(() => {
      expect(api.getProject).toHaveBeenCalledWith("starlight-20261223-xyz789");
    });

    expect(await screen.findByDisplayValue("Starlight Echo")).toBeInTheDocument();
    expect(screen.getByDisplayValue("Aoi Kaze")).toBeInTheDocument();
    expect(screen.getByText(/142\.0/)).toBeInTheDocument();
    expect(
      within(screen.getByTestId("energy-timeline")).getByText(/1:00\s*→\s*1:05/),
    ).toBeInTheDocument();
    expect(screen.queryByText(/建议上传封面图/)).not.toBeInTheDocument();
  });

  it("allows editing extracted track metadata and saving back through ProjectStore API", async () => {
    const user = userEvent.setup();
    const analyzed = buildAnalyzedNoCoverProject();
    const updated: SongProject = {
      ...analyzed,
      version: 3,
      name: "A Place Of Our Own (VIP)",
      track: {
        ...analyzed.track,
        title: "A Place Of Our Own (VIP)",
        artist: "Peppsen Feat. Aria",
        metadata_source: "manual",
      },
    };

    const updateProject = vi.fn().mockResolvedValue(updated);
    const api = createStubApi({
      listProjects: vi
        .fn()
        .mockResolvedValueOnce({ items: [analyzed], total: 1 })
        .mockResolvedValue({ items: [updated], total: 1 }),
      getProject: vi.fn().mockResolvedValue(analyzed),
      updateProject,
    });

    render(<App api={api} />);

    const titleInput = await screen.findByLabelText(/曲目名称/i);
    const artistInput = screen.getByLabelText(/歌手 \/ 创作者/i);

    await user.clear(titleInput);
    await user.type(titleInput, "A Place Of Our Own (VIP)");
    await user.clear(artistInput);
    await user.type(artistInput, "Peppsen Feat. Aria");

    await user.click(screen.getByRole("button", { name: /保存曲目信息/i }));

    await waitFor(() => {
      expect(updateProject).toHaveBeenCalledWith("peppsen-20261223-abc123", {
        name: "A Place Of Our Own (VIP)",
        track: {
          title: "A Place Of Our Own (VIP)",
          artist: "Peppsen Feat. Aria",
          genre: "Electronic",
        },
      });
    });

    expect(await screen.findByText(/手动编辑/)).toBeInTheDocument();
  });

  it("does not show saved badge when metadata update fails and formats FastAPI 422 array errors", async () => {
    const user = userEvent.setup();
    const analyzed = buildAnalyzedNoCoverProject();
    const api = createStubApi({
      listProjects: vi.fn().mockResolvedValue({ items: [analyzed], total: 1 }),
      updateProject: vi.fn().mockRejectedValue(new Error("Field must not be blank")),
    });

    render(<App api={api} />);

    await screen.findByLabelText(/曲目名称/i);
    await user.click(screen.getByRole("button", { name: /保存曲目信息/i }));

    expect(await screen.findByRole("alert")).toHaveTextContent(/Field must not be blank/);
    expect(screen.queryByText("已保存")).not.toBeInTheDocument();

    expect(
      formatApiErrorDetail([
        { loc: ["body", "name"], msg: "Field must not be blank" },
        { loc: ["body", "template_id"], msg: "String should have at least 1 character" },
      ]),
    ).toBe("Field must not be blank; String should have at least 1 character");
  });

  it("loads additional historical projects via pagination and requires two-step delete confirmation", async () => {
    const user = userEvent.setup();
    const projOne = buildAnalyzedNoCoverProject();
    const projTwo = buildProject({
      project_id: "second-proj",
      name: "Second Track",
      status: "analyzed",
    });

    const listProjects = vi
      .fn()
      .mockResolvedValueOnce({ items: [projOne], total: 2 })
      .mockResolvedValueOnce({ items: [projTwo], total: 2 })
      .mockResolvedValue({ items: [projTwo], total: 1 });
    const deleteProject = vi.fn().mockResolvedValue(undefined);
    const api = createStubApi({ listProjects, deleteProject });

    render(<App api={api} />);

    const loadMoreBtn = await screen.findByRole("button", { name: /加载更多历史工程/i });
    await user.click(loadMoreBtn);

    expect(await screen.findByRole("button", { name: /Second Track/i })).toBeInTheDocument();

    // Clicking "删除工程" asks for confirmation instead of immediately deleting
    await user.click(screen.getByRole("button", { name: "删除工程" }));
    expect(deleteProject).not.toHaveBeenCalled();

    await user.click(screen.getByRole("button", { name: "确认删除" }));
    await waitFor(() => {
      expect(deleteProject).toHaveBeenCalledWith(projOne.project_id);
    });
  });

  it("refreshes server state after failed 422 analysis during create-upload so retry is available", async () => {
    const user = userEvent.setup();
    const draft = buildProject({ project_id: "corrupt-proj", name: "Broken Audio" });
    const failedOnServer = buildProject({
      project_id: "corrupt-proj",
      name: "Broken Audio",
      status: "assets_uploaded",
      assets: {
        audio_filename: "broken.mp3",
        audio_relpath: "inputs/audio.mp3",
        cover_filename: null,
        cover_relpath: null,
        cover_source: "none",
        background_filename: null,
        background_relpath: null,
        background_source: "none",
      },
      steps: {
        upload: "completed",
        analyze: "failed",
        preview: "pending",
        render: "pending",
      },
    });

    const api = createStubApi({
      listProjects: vi
        .fn()
        .mockResolvedValueOnce({ items: [], total: 0 })
        .mockResolvedValue({ items: [failedOnServer], total: 1 }),
      createProject: vi.fn().mockResolvedValue(draft),
      uploadAssets: vi.fn().mockRejectedValue(new Error("Audio analysis failed")),
      getProject: vi.fn().mockResolvedValue(failedOnServer),
    });

    render(<App api={api} />);

    const audioInput = await screen.findByLabelText(/原曲音频/i);
    await user.upload(audioInput, new File(["bad"], "broken.mp3", { type: "audio/mpeg" }));
    await user.click(screen.getByRole("button", { name: /上传素材并极速分析/i }));

    expect(await screen.findByRole("alert")).toHaveTextContent(/Audio analysis failed/);
    expect(await screen.findByRole("button", { name: /重新分析音频/i })).toBeInTheDocument();
  });

  it("configures custom OpenAI-Compatible model, tests connectivity, runs AI kickstart, and edits PublishingNotes", async () => {
    const user = userEvent.setup();
    const analyzed = buildAnalyzedNoCoverProject();
    const kickstarted: SongProject = {
      ...analyzed,
      version: 3,
      template_id: "anime-ambient",
      ai_kickstart: {
        status: "applied",
        source: "llm",
        rationale: "夜景氛围曲风推荐插画氛围光效模板。",
        model: "deepseek-chat",
        warning: null,
        updated_at: "2026-12-23T09:10:00Z",
      },
      pipeline_logs: [
        {
          timestamp: "2026-12-23T09:10:00Z",
          step: "ai_kickstart",
          level: "info",
          message: "AI 起手完成：已选用模板 插画氛围光效。",
        },
      ],
    };

    const updateLlmConfig = vi.fn().mockResolvedValue({
      configured: true,
      base_url: "https://api.deepseek.com/v1",
      model: "deepseek-chat",
      auto_kickstart: true,
      timeout_sec: 30,
      has_api_key: true,
      api_key_masked: "sk-...9876",
    });
    const testLlmConnection = vi.fn().mockResolvedValue({
      ok: true,
      model: "deepseek-chat",
      latency_ms: 48,
      message: "连接成功（模型返回：OK）",
    });
    const kickstartProject = vi.fn().mockResolvedValue(kickstarted);
    const saveNotes = vi.fn().mockResolvedValue({
      content: "自定义 B 站标题与简介",
      notes_relpath: "notes.md",
      updated_at: "2026-12-23T09:12:00Z",
    });

    const api = createStubApi({
      listProjects: vi.fn().mockResolvedValue({ items: [analyzed], total: 1 }),
      getLlmConfig: vi.fn().mockResolvedValue({
        configured: false,
        base_url: "",
        model: "",
        auto_kickstart: false,
        timeout_sec: 30,
        has_api_key: false,
        api_key_masked: null,
      }),
      updateLlmConfig,
      testLlmConnection,
      kickstartProject,
      getNotes: vi
        .fn()
        .mockResolvedValueOnce({ content: "", notes_relpath: "notes.md", updated_at: null })
        .mockResolvedValue({
          content: "# 宣发灵感笔记\n- 【音乐可视化】A Place Of Our Own",
          notes_relpath: "notes.md",
          updated_at: "2026-12-23T09:10:00Z",
        }),
      saveNotes,
    });

    render(<App api={api} />);

    expect(await screen.findByText(/AI 未配置（纯手动模式 100% 可用）/i)).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: /AI 模型设置/i }));
    await user.type(screen.getByLabelText(/LLM Base URL/i), "https://api.deepseek.com/v1");
    await user.type(screen.getByLabelText(/LLM 模型名称/i), "deepseek-chat");
    await user.type(screen.getByLabelText(/LLM API Key/i), "sk-secret-9876");
    await user.click(screen.getByRole("button", { name: /保存模型配置/i }));

    await waitFor(() => {
      expect(updateLlmConfig).toHaveBeenCalledWith(
        expect.objectContaining({
          base_url: "https://api.deepseek.com/v1",
          model: "deepseek-chat",
          api_key: "sk-secret-9876",
        }),
      );
    });
    expect(await screen.findByText(/AI 模型已连接：deepseek-chat/i)).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: /测试连通性/i }));
    expect(await screen.findByText(/连通性正常/i)).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: /运行 AI 智能起手/i }));
    await waitFor(() => {
      expect(kickstartProject).toHaveBeenCalledWith(analyzed.project_id);
    });
    expect(await screen.findByText(/当前模板：anime-ambient/i)).toBeInTheDocument();
    expect(screen.getByText(/夜景氛围曲风推荐插画氛围光效模板/i)).toBeInTheDocument();

    const notesBox = screen.getByLabelText(/宣发灵感笔记内容/i);
    await user.clear(notesBox);
    await user.type(notesBox, "自定义 B 站标题与简介");
    await user.click(screen.getByRole("button", { name: /保存灵感笔记/i }));

    await waitFor(() => {
      expect(saveNotes).toHaveBeenCalledWith(analyzed.project_id, "自定义 B 站标题与简介");
    });

    // Can collapse/ignore PublishingNotes without blocking anything
    await user.click(screen.getByRole("button", { name: /忽略 \/ 收起/i }));
    expect(screen.queryByLabelText(/宣发灵感笔记内容/i)).not.toBeInTheDocument();
  });

  it("stays 100% manually usable when LLM key is unconfigured or LLM config fails", async () => {
    const user = userEvent.setup();
    const analyzed = buildAnalyzedNoCoverProject();
    const updated: SongProject = {
      ...analyzed,
      version: 3,
      name: "Manual Override Title",
      track: {
        ...analyzed.track,
        title: "Manual Override Title",
        metadata_source: "manual",
      },
    };
    const updateProject = vi.fn().mockResolvedValue(updated);

    const api = createStubApi({
      listProjects: vi.fn().mockResolvedValue({ items: [analyzed], total: 1 }),
      getLlmConfig: vi.fn().mockRejectedValue(new Error("LLM config unavailable")),
      updateProject,
    });

    render(<App api={api} />);

    const titleInput = await screen.findByLabelText(/曲目名称/i);
    expect(screen.getByText(/AI 未配置（纯手动模式 100% 可用）/i)).toBeInTheDocument();
    await user.clear(titleInput);
    await user.type(titleInput, "Manual Override Title");
    await user.click(screen.getByRole("button", { name: /保存曲目信息/i }));

    await waitFor(() => {
      expect(updateProject).toHaveBeenCalledWith(
        analyzed.project_id,
        expect.objectContaining({
          track: expect.objectContaining({ title: "Manual Override Title" }),
        }),
      );
    });
  });
});
