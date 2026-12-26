import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { App } from "./App";
import {
  DEFAULT_VISUAL_COMPONENTS,
  ProjectEditConflictError,
  type PreviewJobResponse,
  type ProjectApiClient,
  type PublishingNotesResponse,
  type RenderJobResponse,
  type SongProject,
  type TemplateSummary,
  type UpdateProjectPatch,
} from "./api/projects";
import { loadProjectDraft } from "./workbench/draftStore";

function createDeferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

function setDocumentVisibility(state: "visible" | "hidden") {
  Object.defineProperty(document, "visibilityState", {
    configurable: true,
    value: state,
  });
  Object.defineProperty(document, "hidden", {
    configurable: true,
    value: state === "hidden",
  });
}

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
    name: "Anime Ambient Glow",
    description: "Anime Ambient",
    style_tags: ["ambient"],
    aspect_ratio: "16:9",
    default_resolution: [1920, 1080],
    default_fps: 60,
    default_components: {
      ...DEFAULT_VISUAL_COMPONENTS,
      spectrum: {
        ...DEFAULT_VISUAL_COMPONENTS.spectrum,
        style: "bars",
      },
    },
  },
];

function makeProject(
  projectId: string,
  title: string,
  overrides: Partial<SongProject> = {},
): SongProject {
  return {
    schema_version: "1.0",
    project_id: projectId,
    version: 3,
    edit_version: 2,
    notes_version: 1,
    name: title,
    status: "analyzed",
    created_at: "2026-12-25T09:00:00Z",
    updated_at: "2026-12-25T09:05:00Z",
    archived: false,
    template_id: "cyber-hud",
    visual_components: structuredClone(DEFAULT_VISUAL_COMPONENTS),
    track: {
      title,
      artist: `${title} Artist`,
      genre: "Electronic",
      duration_sec: 120,
      sample_rate: 48000,
      channels: 2,
      has_embedded_cover: false,
      source_filename: `${projectId}.wav`,
      metadata_source: "manual",
    },
    assets: {
      audio_filename: `${projectId}.wav`,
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
      loudness_curve: [0.3, 0.7, 0.9],
      bass_curve: [0.2, 0.6, 0.8],
      cover_palette: ["#FF2244", "#38E4FF", "#101420"],
      beat_count: 256,
      stems_enabled: false,
      stems_available: [],
      analyzed_at: "2026-12-25T09:05:00Z",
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
      audio: `/api/projects/${projectId}/files/audio?v=3`,
      cover: null,
      background: null,
      effective_background: null,
    },
    ...overrides,
  };
}

function makePreviewJob(
  projectId: string,
  kind: "frame" | "clip",
  overrides: Partial<PreviewJobResponse> = {},
): PreviewJobResponse {
  return {
    job_id: `pj_${kind}_${projectId}_1`,
    project_id: projectId,
    kind,
    status: "completed",
    queue_position: null,
    ahead_count: 0,
    cache_key: `key_${kind}_1`,
    cache_hit: false,
    coalesced: false,
    force: false,
    source_edit_version: 2,
    use_custom_scene: false,
    width: 1280,
    height: 720,
    artifact: {
      kind,
      cache_key: `key_${kind}_1`,
      cache_hit: false,
      filename: kind === "frame" ? "frame_v2.png" : "clip_v2.mp4",
      url:
        kind === "frame"
          ? `/api/projects/${projectId}/previews/frame_v2.png`
          : `/api/projects/${projectId}/previews/clip_v2.mp4`,
      width: 1280,
      height: 720,
      elapsed_sec: 0.8,
      created_at: "2026-12-25T09:10:00Z",
    },
    error: null,
    created_at: "2026-12-25T09:09:50Z",
    ...overrides,
  };
}

function makeRenderJob(
  projectId: string,
  overrides: Partial<RenderJobResponse["render_state"]> = {},
): RenderJobResponse {
  const status = overrides.status ?? "rendering_frames";
  const phase = overrides.phase ?? status;
  return {
    project_id: projectId,
    render_state: {
      job_id: `render-${projectId}-1`,
      status,
      phase,
      preset: "1080p60",
      width: 1920,
      height: 1080,
      fps: 60,
      total_frames: 100,
      completed_frames: 40,
      skipped_frames: 0,
      progress_pct: 40,
      stage_message: "渲染帧 40/100",
      error: null,
      output_relpath: null,
      output_url: null,
      frames_dir_relpath: "render/frames_1080p60",
      resumed: false,
      started_at: "2026-12-25T09:10:00Z",
      finished_at: null,
      ...overrides,
    },
    steps: {
      upload: "completed",
      analyze: "completed",
      ai_kickstart: "pending",
      preview: "completed",
      render: status === "completed" ? "completed" : "running",
    },
    pipeline_logs: [],
  };
}

function createTwoProjectServer(extra: Partial<ProjectApiClient> = {}) {
  const store = new Map<string, SongProject>([
    ["proj-a", makeProject("proj-a", "Song Alpha")],
    ["proj-b", makeProject("proj-b", "Song Beta")],
  ]);
  const notes = new Map<string, { content: string; version: number }>([
    ["proj-a", { content: "Alpha notes", version: 1 }],
    ["proj-b", { content: "Beta notes", version: 1 }],
  ]);

  const api: ProjectApiClient = {
    listTemplates: vi.fn(async () => ({ items: TEMPLATES })),
    listProjects: vi.fn(async () => ({
      items: Array.from(store.values()).map((p) => structuredClone(p)),
      total: store.size,
    })),
    createProject: vi.fn(async () => structuredClone(store.get("proj-a")!)),
    getProject: vi.fn(async (id: string) => structuredClone(store.get(id)!)),
    updateProject: vi.fn(async (id: string, patch: UpdateProjectPatch) => {
      const cur = store.get(id)!;
      const curEdit = cur.edit_version ?? 1;
      if (
        patch.expected_edit_version !== undefined &&
        patch.expected_edit_version !== curEdit
      ) {
        throw new ProjectEditConflictError(
          `工程已在别处修改（当前编辑版本 ${curEdit}，提交基于版本 ${patch.expected_edit_version}）`,
          patch.expected_edit_version,
          curEdit,
          structuredClone(cur),
        );
      }
      const next: SongProject = {
        ...cur,
        version: cur.version + 1,
        edit_version: curEdit + 1,
        name: patch.name ?? cur.name,
        template_id: patch.template_id ?? cur.template_id,
        visual_components: patch.visual_components ?? cur.visual_components,
        track: patch.track
          ? {
              ...cur.track,
              title: patch.track.title ?? cur.track.title,
              artist: patch.track.artist ?? cur.track.artist,
              genre: patch.track.genre ?? cur.track.genre,
            }
          : cur.track,
      };
      store.set(id, next);
      return structuredClone(next);
    }),
    uploadAssets: vi.fn(async (id: string) => structuredClone(store.get(id)!)),
    analyzeProject: vi.fn(async (id: string) =>
      structuredClone(store.get(id)!),
    ),
    deleteProject: vi.fn(async () => undefined),
    getNotes: vi.fn(async (id: string) => {
      const entry = notes.get(id) ?? { content: "", version: 1 };
      return {
        content: entry.content,
        notes_relpath: "notes.md",
        notes_version: entry.version,
        updated_at: "2026-12-25T09:05:00Z",
      };
    }),
    saveNotes: vi.fn(async (id: string, content: string) => {
      const entry = notes.get(id) ?? { content: "", version: 1 };
      const next = { content, version: entry.version + 1 };
      notes.set(id, next);
      const cur = store.get(id)!;
      store.set(id, { ...cur, notes_version: next.version });
      return {
        content: next.content,
        notes_relpath: "notes.md",
        notes_version: next.version,
        updated_at: "2026-12-25T09:10:00Z",
      };
    }),
    listPreviewJobs: vi.fn(async () => ({ items: [] })),
    ...extra,
  };

  return { api, store, notes };
}

describe("Workbench resilience & draft/task isolation (#46)", () => {
  afterEach(() => {
    vi.useRealTimers();
    setDocumentVisibility("visible");
  });

  // --- AC1 ---
  it("persists per-project drafts across page refresh, offers 3 switch choices, and only clears draft on explicit discard", async () => {
    const user = userEvent.setup();
    const server = createTwoProjectServer();

    const firstMount = render(<App api={server.api} />);

    const titleInput = await screen.findByLabelText(/曲目名称/i);
    await user.clear(titleInput);
    await user.type(titleInput, "Alpha Unsaved Draft");
    await user.selectOptions(screen.getByLabelText(/频谱形态/i), "radial");
    const notesBox = await screen.findByDisplayValue("Alpha notes");
    await user.clear(notesBox);
    await user.type(notesBox, "Alpha draft notes");

    // 1. Clicking Song Beta opens 3-option switch dialog
    await user.click(screen.getByRole("button", { name: /Song Beta/i }));
    const switchDialog = await screen.findByTestId("unsaved-switch-dialog");
    expect(
      within(switchDialog).getByRole("button", { name: "保存并切换" }),
    ).toBeInTheDocument();
    expect(
      within(switchDialog).getByRole("button", { name: "暂存草稿并切换" }),
    ).toBeInTheDocument();
    expect(
      within(switchDialog).getByRole("button", { name: "留在这里" }),
    ).toBeInTheDocument();

    // 2. "留在这里" stays on Alpha with draft intact
    await user.click(
      within(switchDialog).getByRole("button", { name: "留在这里" }),
    );
    expect(
      screen.queryByTestId("unsaved-switch-dialog"),
    ).not.toBeInTheDocument();
    expect(screen.getByLabelText(/曲目名称/i)).toHaveValue(
      "Alpha Unsaved Draft",
    );

    // 3. "暂存草稿并切换" stashes Alpha's draft and switches to Beta
    await user.click(screen.getByRole("button", { name: /Song Beta/i }));
    await user.click(
      await within(screen.getByTestId("unsaved-switch-dialog")).findByRole(
        "button",
        { name: "暂存草稿并切换" },
      ),
    );
    expect(await screen.findByDisplayValue("Song Beta")).toBeInTheDocument();

    // 4. Switch back to Alpha -> stashed draft is restored!
    await user.click(screen.getByRole("button", { name: /Song Alpha/i }));
    expect(
      await screen.findByDisplayValue("Alpha Unsaved Draft"),
    ).toBeInTheDocument();
    expect(screen.getByLabelText(/频谱形态/i)).toHaveValue("radial");
    expect(screen.getByLabelText(/宣发灵感笔记内容/i)).toHaveValue(
      "Alpha draft notes",
    );

    // 5. Simulate browser refresh (unmount & remount same tab) -> draft restored!
    firstMount.unmount();
    render(<App api={server.api} />);

    expect(
      await screen.findByDisplayValue("Alpha Unsaved Draft"),
    ).toBeInTheDocument();
    expect(screen.getByLabelText(/频谱形态/i)).toHaveValue("radial");
    expect(screen.getByLabelText(/宣发灵感笔记内容/i)).toHaveValue(
      "Alpha draft notes",
    );

    // 6. Explicit discard restores saved server snapshot
    await user.click(screen.getByTestId("discard-draft-btn"));
    expect(await screen.findByDisplayValue("Song Alpha")).toBeInTheDocument();
    expect(screen.getByLabelText(/频谱形态/i)).toHaveValue("waveform");
    expect(screen.getByLabelText(/宣发灵感笔记内容/i)).toHaveValue(
      "Alpha notes",
    );
  });

  it("stays on current project with draft intact when '保存并切换' fails or hits 409 conflict, and isolates dual-tab drafts", async () => {
    const user = userEvent.setup();
    const server = createTwoProjectServer();

    const tab1 = render(<App api={server.api} />);
    const tab2 = render(<App api={server.api} />);

    // Tab 1 edits & saves Alpha -> edit_version becomes 3
    const tab1Title = await within(tab1.container).findByLabelText(/曲目名称/i);
    await user.clear(tab1Title);
    await user.type(tab1Title, "Tab 1 Winner");
    await user.click(
      within(tab1.container).getByRole("button", { name: /保存曲目信息/i }),
    );
    await waitFor(() => {
      expect(server.store.get("proj-a")?.edit_version).toBe(3);
    });

    // Tab 2 edits Alpha independently (based on edit_version=2) and clicks switch -> "保存并切换"
    const tab2Title = await within(tab2.container).findByLabelText(/曲目名称/i);
    await user.clear(tab2Title);
    await user.type(tab2Title, "Tab 2 Conflicting Draft");
    await user.click(
      within(tab2.container).getByRole("button", { name: /Song Beta/i }),
    );
    const dialog = await within(tab2.container).findByTestId(
      "unsaved-switch-dialog",
    );
    await user.click(
      within(dialog).getByRole("button", { name: "保存并切换" }),
    );

    // 409 conflict keeps Tab 2 on Alpha with its draft intact and shows conflict banner
    expect(
      await within(tab2.container).findByTestId("project-conflict-banner"),
    ).toBeInTheDocument();
    expect(within(tab2.container).getByLabelText(/曲目名称/i)).toHaveValue(
      "Tab 2 Conflicting Draft",
    );
    expect(server.store.get("proj-a")?.track.title).toBe("Tab 1 Winner");
  });

  // --- AC2 ---
  it("shows '保存并预览' when dirty, submits preview strictly against saved version, and blocks preview on save failure/409", async () => {
    const user = userEvent.setup();
    const submitClipPreviewJob = vi.fn(async (pid, input) =>
      makePreviewJob(pid, "clip", {
        source_edit_version: input?.expected_edit_version ?? 3,
      }),
    );
    const server = createTwoProjectServer({ submitClipPreviewJob });

    render(<App api={server.api} />);

    const titleInput = await screen.findByLabelText(/曲目名称/i);
    await user.clear(titleInput);
    await user.type(titleInput, "Alpha Ready For Preview");

    // Primary preview CTA switches to "保存并预览"
    const saveAndPreviewBtn = screen.getByRole("button", {
      name: "保存并预览",
    });
    await user.click(saveAndPreviewBtn);

    await waitFor(() => {
      expect(submitClipPreviewJob).toHaveBeenCalledWith(
        "proj-a",
        expect.objectContaining({ expected_edit_version: 3 }),
      );
    });
    expect(server.store.get("proj-a")?.track.title).toBe(
      "Alpha Ready For Preview",
    );

    // Now simulate server bumped to v4 by another tab -> edit draft -> click "保存并预览" -> 409 blocks preview!
    const currentServer = server.store.get("proj-a")!;
    server.store.set("proj-a", { ...currentServer, edit_version: 4 });
    submitClipPreviewJob.mockClear();

    await user.clear(titleInput);
    await user.type(titleInput, "Conflicting Preview Draft");
    await user.click(screen.getByRole("button", { name: "保存并预览" }));

    expect(
      await screen.findByTestId("project-conflict-banner"),
    ).toBeInTheDocument();
    expect(titleInput).toHaveValue("Conflicting Preview Draft");
    expect(submitClipPreviewJob).not.toHaveBeenCalled();
  });

  it("isolates delayed project A save, preview, and render responses after switching to project B, and ignores stale preview versions", async () => {
    const user = userEvent.setup();
    const delayedSaveA = createDeferred<SongProject>();
    const delayedPreviewA = createDeferred<PreviewJobResponse>();
    const delayedRenderA = createDeferred<RenderJobResponse>();
    const staleFrameV2 = createDeferred<PreviewJobResponse>();

    const server = createTwoProjectServer({
      updateProject: vi.fn(async (id: string, patch: UpdateProjectPatch) => {
        if (id === "proj-a" && patch.track?.title === "Delayed Alpha Save") {
          return delayedSaveA.promise;
        }
        const cur = server.store.get(id)!;
        const next = {
          ...cur,
          version: cur.version + 1,
          edit_version: (cur.edit_version ?? 1) + 1,
          track: patch.track ? { ...cur.track, ...patch.track } : cur.track,
        };
        server.store.set(id, next);
        return structuredClone(next);
      }),
      submitFramePreviewJob: vi.fn(async (pid, input) => {
        if (pid === "proj-a") {
          return delayedPreviewA.promise;
        }
        if (input?.expected_edit_version === 2) {
          return makePreviewJob("proj-b", "frame", {
            job_id: "pj_b_v2",
            status: "queued",
            queue_position: 1,
            ahead_count: 1,
            source_edit_version: 2,
            artifact: null,
          });
        }
        return makePreviewJob("proj-b", "frame", {
          job_id: "pj_b_v3",
          status: "completed",
          source_edit_version: 3,
          artifact: {
            kind: "frame",
            cache_key: "key_b_v3",
            cache_hit: false,
            filename: "frame_b_v3.png",
            url: "/api/projects/proj-b/previews/frame_b_v3.png",
            width: 1280,
            height: 720,
            elapsed_sec: 0.4,
            created_at: "2026-12-25T09:20:00Z",
          },
        });
      }),
      getPreviewJob: vi.fn(async (_pid, jobId) => {
        if (jobId === "pj_b_v2") {
          return staleFrameV2.promise;
        }
        return makePreviewJob("proj-b", "frame", { job_id: jobId });
      }),
      cancelPreviewJob: vi.fn(async () =>
        makePreviewJob("proj-b", "frame", {
          job_id: "pj_b_v2",
          status: "cancelled",
          source_edit_version: 2,
          artifact: null,
        }),
      ),
      startFullRender: vi.fn(async () => delayedRenderA.promise),
    });

    render(<App api={server.api} />);

    // 1. Trigger delayed preview, delayed render, and delayed save on Project A
    await screen.findByDisplayValue("Song Alpha");
    await user.click(screen.getByRole("button", { name: "单帧快览" }));
    await user.click(screen.getByRole("button", { name: "开始全片渲染 MP4" }));
    const titleA = screen.getByLabelText(/曲目名称/i);
    await user.clear(titleA);
    await user.type(titleA, "Delayed Alpha Save");
    await user.click(screen.getByRole("button", { name: "保存曲目信息" }));

    // 2. Switch immediately to Project B while A's requests are still in flight (via stash)
    await user.click(screen.getByRole("button", { name: /Song Beta/i }));
    const dialog = await screen.findByTestId("unsaved-switch-dialog");
    await user.click(
      within(dialog).getByRole("button", { name: "暂存草稿并切换" }),
    );
    const titleB = await screen.findByDisplayValue("Song Beta");

    // Edit a local draft on B
    await user.clear(titleB);
    await user.type(titleB, "Beta Local Draft");

    // 3. Resolve all of A's delayed responses AFTER switching to B
    await act(async () => {
      delayedSaveA.resolve(
        makeProject("proj-a", "Delayed Alpha Save", { edit_version: 3 }),
      );
      delayedPreviewA.resolve(
        makePreviewJob("proj-a", "frame", {
          job_id: "pj_a_late",
          status: "completed",
          source_edit_version: 2,
          artifact: {
            kind: "frame",
            cache_key: "key_a_late",
            cache_hit: false,
            filename: "frame_a_late.png",
            url: "/api/projects/proj-a/previews/frame_a_late.png",
            width: 1280,
            height: 720,
            elapsed_sec: 0.9,
            created_at: "2026-12-25T09:15:00Z",
          },
        }),
      );
      delayedRenderA.resolve(
        makeRenderJob("proj-a", {
          completed_frames: 60,
          progress_pct: 60,
          stage_message: "Alpha Render Progress",
        }),
      );
      await Promise.resolve();
    });

    // Project B's heading, draft, preview, and render state must remain 100% untouched!
    expect(
      screen.getByRole("heading", { name: "Song Beta" }),
    ).toBeInTheDocument();
    expect(titleB).toHaveValue("Beta Local Draft");
    expect(
      screen.queryByAltText(/Blender 单帧真渲染预览/i),
    ).not.toBeInTheDocument();
    expect(screen.queryByText(/Alpha Render Progress/)).not.toBeInTheDocument();

    // 4. Stale preview response for older version (v2) must NOT replace newer v3 preview on Project B
    await user.click(screen.getByTestId("discard-draft-btn"));
    await user.click(screen.getByRole("button", { name: "单帧快览" }));
    expect(
      await screen.findByTestId("preview-job-status-frame"),
    ).toHaveTextContent("pj_b_v2");
    // Cancel the queued v2 job so a newer preview submission is allowed
    await user.click(screen.getByTestId("cancel-preview-job-frame"));
    await waitFor(() => {
      expect(screen.getByTestId("preview-job-status-frame")).toHaveTextContent(
        /已取消/,
      );
    });

    // Save B to v3 and preview v3 -> displays frame_b_v3.png
    const titleB2 = screen.getByLabelText(/曲目名称/i);
    await user.clear(titleB2);
    await user.type(titleB2, "Beta Saved V3");
    await user.click(screen.getByRole("button", { name: "保存并预览单帧" }));

    const imgV3 = await screen.findByAltText(/Blender 单帧真渲染预览/i);
    expect(imgV3).toHaveAttribute(
      "src",
      "/api/projects/proj-b/previews/frame_b_v3.png",
    );

    // Late v2 preview job resolves -> MUST NOT replace v3 preview!
    await act(async () => {
      staleFrameV2.resolve(
        makePreviewJob("proj-b", "frame", {
          job_id: "pj_b_v2",
          status: "completed",
          source_edit_version: 2,
          artifact: {
            kind: "frame",
            cache_key: "key_b_v2",
            cache_hit: false,
            filename: "frame_b_v2_stale.png",
            url: "/api/projects/proj-b/previews/frame_b_v2_stale.png",
            width: 1280,
            height: 720,
            elapsed_sec: 1.5,
            created_at: "2026-12-25T09:12:00Z",
          },
        }),
      );
      await Promise.resolve();
    });

    expect(screen.getByAltText(/Blender 单帧真渲染预览/i)).toHaveAttribute(
      "src",
      "/api/projects/proj-b/previews/frame_b_v3.png",
    );
  });

  // --- AC3 ---
  it("keeps busy states independent across save/upload/AI/preview/export and serializes same-project writes", async () => {
    const user = userEvent.setup();
    const uploadDeferred = createDeferred<SongProject>();
    const writeEvents: string[] = [];
    const firstWriteDeferred = createDeferred<SongProject>();

    const server = createTwoProjectServer({
      startFullRender: vi.fn(async () =>
        makeRenderJob("proj-a", {
          status: "rendering_frames",
          phase: "rendering_frames",
          completed_frames: 25,
          progress_pct: 25,
        }),
      ),
      getRenderStatus: vi.fn(async () =>
        makeRenderJob("proj-a", {
          status: "rendering_frames",
          phase: "rendering_frames",
          completed_frames: 30,
          progress_pct: 30,
        }),
      ),
      analyzeProject: vi.fn(async () => uploadDeferred.promise),
      updateProject: vi.fn(async (id, patch) => {
        writeEvents.push(`update:start:v${patch.expected_edit_version}`);
        if (writeEvents.length === 1) {
          const res = await firstWriteDeferred.promise;
          writeEvents.push("update:end");
          return res;
        }
        const cur = server.store.get(id)!;
        const next = { ...cur, edit_version: (cur.edit_version ?? 2) + 1 };
        server.store.set(id, next);
        writeEvents.push("update:end");
        return next;
      }),
      saveNotes: vi.fn(async (_id, content) => {
        writeEvents.push("notes:start");
        return {
          content,
          notes_relpath: "notes.md",
          notes_version: 2,
          updated_at: "2026-12-25T09:15:00Z",
        };
      }),
    });

    render(<App api={server.api} />);

    // 1. Start full render AND trigger re-analyze upload concurrently
    await screen.findByDisplayValue("Song Alpha");
    await user.click(screen.getByRole("button", { name: "开始全片渲染 MP4" }));
    expect(
      await screen.findByTestId("activity-badge-export"),
    ).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "重新分析音频" }));
    expect(
      await screen.findByTestId("activity-badge-upload"),
    ).toBeInTheDocument();

    // While export & upload are both busy, editing metadata, saving, and switching projects remain enabled!
    const titleInput = screen.getByLabelText(/曲目名称/i);
    expect(titleInput).not.toBeDisabled();
    expect(
      screen.getByRole("button", { name: /Song Beta/i }),
    ).not.toBeDisabled();

    // 2. Overlapping writes on same project serialize strictly (updateProject completes before saveNotes starts)
    await user.clear(titleInput);
    await user.type(titleInput, "Alpha During Export");
    const notesBox = await screen.findByDisplayValue("Alpha notes");
    await user.clear(notesBox);
    await user.type(notesBox, "Notes During Export");

    // Fire metadata save (deferred) and notes save synchronously without awaiting first
    fireEvent.click(screen.getByRole("button", { name: "保存曲目信息" }));
    // Trigger notes save via queue (note: button disables when save channel active; verify rapid double-trigger serialization)
    fireEvent.click(screen.getByRole("button", { name: "保存灵感笔记" }));

    await waitFor(() => {
      expect(writeEvents).toEqual(["update:start:v2"]);
    });

    await act(async () => {
      const updatedA = makeProject("proj-a", "Alpha During Export", {
        edit_version: 3,
      });
      server.store.set("proj-a", updatedA);
      firstWriteDeferred.resolve(updatedA);
      uploadDeferred.resolve(updatedA);
      await Promise.resolve();
    });

    await waitFor(() => {
      expect(writeEvents[0]).toBe("update:start:v2");
      expect(writeEvents[1]).toBe("update:end");
    });
  });

  // --- AC4 ---
  it("polls ~1s when visible, throttles when hidden, catches up on visibilitychange, stops when done, and never regresses on out-of-order polls", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });

    const slowPoll1 = createDeferred<RenderJobResponse>();
    const fastPoll2 = createDeferred<RenderJobResponse>();
    let pollCount = 0;

    const getRenderStatus = vi.fn(async () => {
      pollCount += 1;
      if (pollCount === 1) return slowPoll1.promise;
      if (pollCount === 2) return fastPoll2.promise;
      if (pollCount === 3) {
        return makeRenderJob("proj-a", {
          status: "encoding",
          phase: "verifying",
          completed_frames: 100,
          progress_pct: 95,
          stage_message: "校验 MP4 中...",
        });
      }
      return makeRenderJob("proj-a", {
        status: "completed",
        phase: "completed",
        completed_frames: 100,
        progress_pct: 100,
        stage_message: "完成",
        output_relpath: "output/final_1080p60.mp4",
        output_url: "/api/projects/proj-a/output/final_1080p60.mp4",
      });
    });

    const server = createTwoProjectServer({
      startFullRender: vi.fn(async () =>
        makeRenderJob("proj-a", {
          status: "rendering_frames",
          phase: "rendering_frames",
          completed_frames: 10,
          progress_pct: 10,
          stage_message: "渲染帧 10/100",
        }),
      ),
      getRenderStatus,
    });

    render(<App api={server.api} />);

    await screen.findByDisplayValue("Song Alpha");
    await user.click(screen.getByRole("button", { name: "开始全片渲染 MP4" }));
    expect(await screen.findByText(/渲染帧 10\/100/)).toBeInTheDocument();

    // 1. Visible tick #1 fires at 1000ms (slowPoll1 still pending)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1000);
    });
    expect(getRenderStatus).toHaveBeenCalledTimes(1);

    // Resolve slowPoll1 with 45/100
    await act(async () => {
      slowPoll1.resolve(
        makeRenderJob("proj-a", {
          completed_frames: 45,
          progress_pct: 45,
          stage_message: "渲染帧 45/100",
        }),
      );
      await Promise.resolve();
    });
    expect(await screen.findByText(/渲染帧 45\/100/)).toBeInTheDocument();

    // 2. Hide tab -> throttles to 5000ms (no tick at 3000ms)
    setDocumentVisibility("hidden");
    document.dispatchEvent(new Event("visibilitychange"));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(3000);
    });
    expect(getRenderStatus).toHaveBeenCalledTimes(1);

    // 3. Return visible -> immediate catch-up poll #2 fires!
    setDocumentVisibility("visible");
    document.dispatchEvent(new Event("visibilitychange"));
    await act(async () => {
      await Promise.resolve();
    });
    expect(getRenderStatus).toHaveBeenCalledTimes(2);

    // Poll #2 returns regressed frames (20/100 < 45/100) -> MUST be ignored (monotonic!)
    await act(async () => {
      fastPoll2.resolve(
        makeRenderJob("proj-a", {
          completed_frames: 20,
          progress_pct: 20,
          stage_message: "渲染帧 20/100",
        }),
      );
      await Promise.resolve();
    });
    expect(screen.getByText(/渲染帧 45\/100/)).toBeInTheDocument();
    expect(screen.queryByText(/渲染帧 20\/100/)).not.toBeInTheDocument();

    // 4. Next ticks advance verifying -> completed, then STOP polling!
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1000);
    });
    expect(await screen.findByText("校验中")).toBeInTheDocument();

    await act(async () => {
      await vi.advanceTimersByTimeAsync(1000);
    });
    expect(await screen.findByText("成片已导出")).toBeInTheDocument();

    const callsAtCompletion = getRenderStatus.mock.calls.length;
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10000);
    });
    expect(getRenderStatus).toHaveBeenCalledTimes(callsAtCompletion);
  });

  it("recovers active preview and full-render jobs on page refresh and reconciles transient offline errors without duplicate submission", async () => {
    const user = userEvent.setup();
    const startGate = createDeferred<RenderJobResponse>();
    let firstStartAttempt = true;

    const activeRenderOnServer = makeRenderJob("proj-a", {
      job_id: "render-net-1",
      status: "encoding",
      phase: "encoding",
      completed_frames: 100,
      progress_pct: 88,
      stage_message: "NVENC 编码中 88%",
    });

    const completedClipOnServer = makePreviewJob("proj-a", "clip", {
      job_id: "pj_clip_recover",
      status: "completed",
      source_edit_version: 2,
      artifact: {
        kind: "clip",
        cache_key: "clip_rec_key",
        cache_hit: false,
        filename: "clip_recovered.mp4",
        url: "/api/projects/proj-a/previews/clip_recovered.mp4",
        width: 1280,
        height: 720,
        elapsed_sec: 1.1,
        created_at: "2026-12-25T09:30:00Z",
      },
    });

    const startFullRender = vi.fn(async () => {
      if (firstStartAttempt) {
        firstStartAttempt = false;
        return startGate.promise;
      }
      return activeRenderOnServer;
    });
    const getRenderStatus = vi.fn(async () => activeRenderOnServer);
    const submitClipPreviewJob = vi.fn(async () =>
      makePreviewJob("proj-a", "clip", {
        job_id: "pj_clip_recover",
        status: "queued",
        queue_position: 1,
        ahead_count: 1,
        artifact: null,
      }),
    );
    const getPreviewJob = vi.fn(async () => completedClipOnServer);

    const server = createTwoProjectServer({
      startFullRender,
      getRenderStatus,
      submitClipPreviewJob,
      getPreviewJob,
      listPreviewJobs: vi.fn(async () => ({ items: [] })),
    });

    const firstView = render(<App api={server.api} />);

    await screen.findByDisplayValue("Song Alpha");

    // 1. Rapid double-click on startFullRender -> in-flight lock prevents duplicate submission
    const startBtn = screen.getByRole("button", { name: "开始全片渲染 MP4" });
    fireEvent.click(startBtn);
    fireEvent.click(startBtn);
    expect(startFullRender).toHaveBeenCalledTimes(1);

    // 2. Network drops on submit response AFTER server accepted job -> reconciles via getRenderStatus!
    await act(async () => {
      startGate.reject(new TypeError("Failed to fetch"));
      await Promise.resolve();
    });
    expect(await screen.findByText(/NVENC 编码中 88%/)).toBeInTheDocument();
    expect(startFullRender).toHaveBeenCalledTimes(1);

    // 3. Also submit a queued clip preview so its job_id is tracked in sessionStorage
    await user.click(screen.getByRole("button", { name: "局部动效预览" }));
    expect(
      await screen.findByTestId("preview-job-status-clip"),
    ).toHaveTextContent("pj_clip_recover");

    // 4. Simulate full browser refresh (unmount + remount): recovers BOTH full render & completed clip preview!
    firstView.unmount();
    render(<App api={server.api} />);

    expect(await screen.findByText(/NVENC 编码中 88%/)).toBeInTheDocument();
    const recoveredVideo = await screen.findByTestId("true-preview-video");
    expect(recoveredVideo).toHaveAttribute(
      "src",
      "/api/projects/proj-a/previews/clip_recovered.mp4",
    );
  });

  it("saves all dirty drafts and clears draft state on '保存并切换', and detects stale stashed drafts on switch-back", async () => {
    const user = userEvent.setup();
    const server = createTwoProjectServer();

    render(<App api={server.api} />);

    // 1. Edit metadata + notes on Alpha and choose "保存并切换" -> saves & switches to Beta
    const titleInput = await screen.findByLabelText(/曲目名称/i);
    await user.clear(titleInput);
    await user.type(titleInput, "Alpha Saved Before Switch");
    const notesBox = await screen.findByDisplayValue("Alpha notes");
    await user.clear(notesBox);
    await user.type(notesBox, "Alpha saved notes");

    await user.click(screen.getByRole("button", { name: /Song Beta/i }));
    const dialog = await screen.findByTestId("unsaved-switch-dialog");
    await user.click(
      within(dialog).getByRole("button", { name: "保存并切换" }),
    );

    expect(await screen.findByDisplayValue("Song Beta")).toBeInTheDocument();
    expect(server.store.get("proj-a")?.track.title).toBe(
      "Alpha Saved Before Switch",
    );
    expect(server.notes.get("proj-a")?.content).toBe("Alpha saved notes");

    // 2. Edit Beta, stash & switch to Alpha, then another tab updates Beta on server -> switching back detects stale draft!
    const betaTitle = screen.getByLabelText(/曲目名称/i);
    await user.clear(betaTitle);
    await user.type(betaTitle, "Beta Stashed Draft");
    await user.click(
      screen.getByRole("button", { name: /Alpha Saved Before Switch/i }),
    );
    await user.click(
      within(await screen.findByTestId("unsaved-switch-dialog")).getByRole(
        "button",
        { name: "暂存草稿并切换" },
      ),
    );
    expect(
      await screen.findByDisplayValue("Alpha Saved Before Switch"),
    ).toBeInTheDocument();

    // Another tab updates Beta on the server from edit_version 2 -> 3
    const serverBeta = server.store.get("proj-b")!;
    server.store.set("proj-b", {
      ...serverBeta,
      edit_version: 3,
      name: "Beta Updated By Other Tab",
      track: { ...serverBeta.track, title: "Beta Updated By Other Tab" },
    });

    await user.click(screen.getByRole("button", { name: /Song Beta/i }));
    const staleBanner = await screen.findByTestId("project-conflict-banner");
    expect(staleBanner).toHaveTextContent(/已在别处修改/);
    expect(screen.getByLabelText(/曲目名称/i)).toHaveValue(
      "Beta Stashed Draft",
    );

    // Clicking "采用最新版本" replaces inputs with the server's latest version
    await user.click(
      within(staleBanner).getByRole("button", { name: "采用最新版本" }),
    );
    expect(
      await screen.findByDisplayValue("Beta Updated By Other Tab"),
    ).toBeInTheDocument();
    expect(
      screen.queryByTestId("project-conflict-banner"),
    ).not.toBeInTheDocument();
  });

  it("handles transient offline poll errors gracefully with online recovery, and supports switch-back render cancel", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });

    let pollIdx = 0;
    const getRenderStatus = vi.fn(async () => {
      pollIdx += 1;
      if (pollIdx === 1) {
        throw new TypeError("Failed to fetch");
      }
      return makeRenderJob("proj-a", {
        job_id: "render-bg-1",
        status: "rendering_frames",
        phase: "rendering_frames",
        completed_frames: 70,
        progress_pct: 70,
        stage_message: "渲染帧 70/100",
      });
    });
    const cancelFullRender = vi.fn(async () =>
      makeRenderJob("proj-a", {
        job_id: "render-bg-1",
        status: "cancelled",
        phase: "cancelled",
        completed_frames: 70,
        progress_pct: 70,
        stage_message: "已取消渲染",
      }),
    );

    const server = createTwoProjectServer({
      startFullRender: vi.fn(async () =>
        makeRenderJob("proj-a", {
          job_id: "render-bg-1",
          status: "rendering_frames",
          phase: "rendering_frames",
          completed_frames: 35,
          progress_pct: 35,
          stage_message: "渲染帧 35/100",
        }),
      ),
      getRenderStatus,
      cancelFullRender,
    });

    render(<App api={server.api} />);

    await screen.findByDisplayValue("Song Alpha");
    await user.click(screen.getByRole("button", { name: "开始全片渲染 MP4" }));
    expect(await screen.findByText(/渲染帧 35\/100/)).toBeInTheDocument();

    // First poll hits transient network failure -> shows retry banner while preserving 35/100 progress
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1000);
    });
    expect(
      await screen.findByTestId("render-poll-retry-banner"),
    ).toBeInTheDocument();
    expect(screen.getByText(/渲染帧 35\/100/)).toBeInTheDocument();

    // Network comes back online -> immediate catch-up poll advances to 70/100 and clears retry banner
    await act(async () => {
      window.dispatchEvent(new Event("online"));
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(await screen.findByText(/渲染帧 70\/100/)).toBeInTheDocument();
    expect(
      screen.queryByTestId("render-poll-retry-banner"),
    ).not.toBeInTheDocument();

    // Switch to Beta while Alpha is rendering in background, then switch back to Alpha and cancel original job
    await user.click(screen.getByRole("button", { name: /Song Beta/i }));
    expect(await screen.findByDisplayValue("Song Beta")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: /Song Alpha/i }));
    expect(await screen.findByText(/渲染帧 70\/100/)).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "取消渲染" }));
    await waitFor(() => {
      expect(cancelFullRender).toHaveBeenCalledWith("proj-a", "render-bg-1");
    });
    expect(await screen.findByText("已取消")).toBeInTheDocument();
  });

  it("clears notes immediately on project switch and never lets late notes responses bleed into the active project", async () => {
    const user = userEvent.setup();
    const deferredB = createDeferred<PublishingNotesResponse>();
    let getNotesBCalls = 0;
    const server = createTwoProjectServer({
      getNotes: vi.fn(async (id: string) => {
        if (id === "proj-a") {
          return {
            content: "Alpha notes",
            notes_relpath: "notes.md",
            notes_version: 1,
            updated_at: "2026-12-25T09:05:00Z",
          };
        }
        getNotesBCalls += 1;
        if (getNotesBCalls === 1) {
          return deferredB.promise;
        }
        return {
          content: "Beta notes",
          notes_relpath: "notes.md",
          notes_version: 1,
          updated_at: "2026-12-25T09:05:00Z",
        };
      }),
    });

    render(<App api={server.api} />);
    expect(await screen.findByDisplayValue("Alpha notes")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: /Song Beta/i }));
    expect(await screen.findByDisplayValue("Song Beta")).toBeInTheDocument();
    // While B notes are still loading, A's notes must not prefill B's editor.
    expect(screen.getByLabelText("宣发灵感笔记内容")).toHaveValue("");

    // Switch back to A before B's notes request resolves.
    await user.click(screen.getByRole("button", { name: /Song Alpha/i }));
    expect(await screen.findByDisplayValue("Alpha notes")).toBeInTheDocument();

    await act(async () => {
      deferredB.resolve({
        content: "Beta notes",
        notes_relpath: "notes.md",
        notes_version: 1,
        updated_at: "2026-12-25T09:05:00Z",
      });
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(screen.getByLabelText("宣发灵感笔记内容")).toHaveValue(
      "Alpha notes",
    );
    expect(screen.queryByDisplayValue("Beta notes")).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: /Song Beta/i }));
    expect(await screen.findByDisplayValue("Beta notes")).toBeInTheDocument();
  });

  it("does not steal active selection when a delayed delete response resolves after switching projects", async () => {
    const user = userEvent.setup();
    const deleteDeferred = createDeferred<void>();
    const server = createTwoProjectServer();
    server.store.set("proj-c", makeProject("proj-c", "Song Gamma"));
    server.api.deleteProject = vi.fn(async (id: string) => {
      if (id === "proj-a") {
        await deleteDeferred.promise;
      }
      server.store.delete(id);
    });

    render(<App api={server.api} />);
    await screen.findByDisplayValue("Song Alpha");

    await user.click(screen.getByRole("button", { name: "删除工程" }));
    await user.click(screen.getByRole("button", { name: "确认删除" }));
    await waitFor(() => {
      expect(server.api.deleteProject).toHaveBeenCalledWith("proj-a");
    });

    await user.click(screen.getByRole("button", { name: /Song Gamma/i }));
    expect(await screen.findByDisplayValue("Song Gamma")).toBeInTheDocument();

    await act(async () => {
      deleteDeferred.resolve();
      await Promise.resolve();
      await Promise.resolve();
    });
    await waitFor(() => {
      expect(server.api.listProjects).toHaveBeenCalledTimes(2);
    });

    expect(
      screen.getByRole("heading", { name: "Song Gamma" }),
    ).toBeInTheDocument();
    expect(screen.getByDisplayValue("Song Gamma")).toBeInTheDocument();
    expect(screen.queryByDisplayValue("Song Beta")).not.toBeInTheDocument();
  });

  it("keeps the user-selected project when a delayed create/upload finishes after switching away", async () => {
    const user = userEvent.setup();
    const uploadDeferred = createDeferred<SongProject>();
    const created = makeProject("proj-new", "New Created");
    const server = createTwoProjectServer({
      createProject: vi.fn(async () => structuredClone(created)),
      uploadAssets: vi.fn(async () => uploadDeferred.promise),
    });

    render(<App api={server.api} />);
    await screen.findByDisplayValue("Song Alpha");

    await user.click(screen.getByRole("button", { name: /新建曲目工程/i }));
    const audioFile = new File(["audio"], "new.wav", { type: "audio/wav" });
    await user.upload(screen.getByLabelText(/原曲音频/i), audioFile);
    await user.click(
      screen.getByRole("button", { name: /上传素材并极速分析/i }),
    );
    await waitFor(() => {
      expect(server.api.createProject).toHaveBeenCalledTimes(1);
      expect(server.api.uploadAssets).toHaveBeenCalledTimes(1);
    });

    await user.click(screen.getByRole("button", { name: /Song Beta/i }));
    expect(await screen.findByDisplayValue("Song Beta")).toBeInTheDocument();

    await act(async () => {
      uploadDeferred.resolve(created);
      await Promise.resolve();
      await Promise.resolve();
    });
    await waitFor(() => {
      expect(server.api.listProjects).toHaveBeenCalledTimes(2);
    });

    expect(screen.getByDisplayValue("Song Beta")).toBeInTheDocument();
    expect(screen.queryByDisplayValue("New Created")).not.toBeInTheDocument();
  });

  it("cancels in-flight preview save continuation and preserves the stashed draft after unmount/switch", async () => {
    const user = userEvent.setup();
    const updateDeferred = createDeferred<SongProject>();
    const submitFramePreviewJob = vi.fn();
    const server = createTwoProjectServer();
    server.api.updateProject = vi.fn(
      async (id: string, patch: UpdateProjectPatch) => {
        if (id === "proj-a" && patch.track?.title === "Alpha Stash Preview") {
          return updateDeferred.promise;
        }
        return structuredClone(server.store.get(id)!);
      },
    );
    server.api.submitFramePreviewJob = submitFramePreviewJob;

    render(<App api={server.api} tabId="tab-ws-preview" />);
    const titleInput = await screen.findByLabelText(/曲目名称/i);
    await user.clear(titleInput);
    await user.type(titleInput, "Alpha Stash Preview");
    await user.click(screen.getByRole("button", { name: "保存并预览单帧" }));
    await waitFor(() => {
      expect(server.api.updateProject).toHaveBeenCalled();
    });

    await user.click(screen.getByRole("button", { name: /Song Beta/i }));
    const dialog = await screen.findByTestId("unsaved-switch-dialog");
    await user.click(
      within(dialog).getByRole("button", { name: "暂存草稿并切换" }),
    );
    expect(await screen.findByDisplayValue("Song Beta")).toBeInTheDocument();

    await act(async () => {
      updateDeferred.resolve(
        makeProject("proj-a", "Alpha Stash Preview", { edit_version: 3 }),
      );
      await Promise.resolve();
      await Promise.resolve();
    });

    expect(submitFramePreviewJob).not.toHaveBeenCalled();
    expect(screen.getByDisplayValue("Song Beta")).toBeInTheDocument();
    const draft = loadProjectDraft(
      "tab-ws-preview",
      "proj-a",
      window.sessionStorage,
    );
    expect(draft?.metadata.title).toBe("Alpha Stash Preview");
    expect(draft?.metadataDirty).toBe(true);

    await user.click(screen.getByRole("button", { name: /Song Alpha/i }));
    expect(
      await screen.findByDisplayValue("Alpha Stash Preview"),
    ).toBeInTheDocument();
  });

  it("does not overwrite or delete a newer stashed draft when a late notes save resolves after unmount", async () => {
    const user = userEvent.setup();
    const notesDeferred = createDeferred<PublishingNotesResponse>();
    const server = createTwoProjectServer({
      saveNotes: vi.fn(async (id: string, content: string) => {
        if (id === "proj-a" && content === "Alpha Pending Notes") {
          return notesDeferred.promise;
        }
        return {
          content,
          notes_relpath: "notes.md",
          notes_version: 2,
          updated_at: "2026-12-25T09:10:00Z",
        };
      }),
    });

    render(<App api={server.api} tabId="tab-ws-notes" />);
    const notesBox = await screen.findByDisplayValue("Alpha notes");
    await user.clear(notesBox);
    await user.type(notesBox, "Alpha Pending Notes");
    await user.click(screen.getByRole("button", { name: /保存灵感笔记/i }));
    await waitFor(() => {
      expect(server.api.saveNotes).toHaveBeenCalledWith(
        "proj-a",
        "Alpha Pending Notes",
        1,
      );
    });

    await user.click(screen.getByRole("button", { name: /Song Beta/i }));
    const dialog = await screen.findByTestId("unsaved-switch-dialog");
    await user.click(
      within(dialog).getByRole("button", { name: "暂存草稿并切换" }),
    );
    expect(await screen.findByDisplayValue("Song Beta")).toBeInTheDocument();

    await act(async () => {
      notesDeferred.resolve({
        content: "Alpha Pending Notes",
        notes_relpath: "notes.md",
        notes_version: 2,
        updated_at: "2026-12-25T09:10:00Z",
      });
      await Promise.resolve();
      await Promise.resolve();
    });

    const draft = loadProjectDraft(
      "tab-ws-notes",
      "proj-a",
      window.sessionStorage,
    );
    expect(draft?.notes).toBe("Alpha Pending Notes");
    expect(draft?.notesDirty).toBe(true);

    await user.click(screen.getByRole("button", { name: /Song Alpha/i }));
    expect(
      await screen.findByDisplayValue("Alpha Pending Notes"),
    ).toBeInTheDocument();
  });

  it("blocks duplicate preview submissions while a queued/running preview job is active", async () => {
    const submitClipPreviewJob = vi.fn(
      async (pid: string, input?: { expected_edit_version?: number }) =>
        makePreviewJob(pid, "clip", {
          status: "queued",
          queue_position: 1,
          ahead_count: 1,
          source_edit_version: input?.expected_edit_version ?? 2,
          artifact: null,
        }),
    );
    const server = createTwoProjectServer({ submitClipPreviewJob });

    render(<App api={server.api} />);
    await screen.findByDisplayValue("Song Alpha");

    const clipBtn = screen.getByRole("button", { name: "局部动效预览" });
    fireEvent.click(clipBtn);
    fireEvent.click(clipBtn);
    await waitFor(() => {
      expect(submitClipPreviewJob).toHaveBeenCalledTimes(1);
    });
    expect(
      await screen.findByTestId("preview-job-status-clip"),
    ).toHaveTextContent(/排队中/);
    expect(screen.getByRole("button", { name: /渲染短片中/ })).toBeDisabled();
    expect(screen.getByRole("button", { name: /单帧快览/ })).toBeDisabled();
    expect(screen.getByTestId("force-refresh-clip-btn")).toBeDisabled();

    fireEvent.click(clipBtn);
    await act(async () => {
      await Promise.resolve();
    });
    expect(submitClipPreviewJob).toHaveBeenCalledTimes(1);
  });

  it("marks loaded preview artifacts stale with source/current edit versions after saved edits advance", async () => {
    const user = userEvent.setup();
    const submitFramePreviewJob = vi.fn(
      async (pid: string, input?: { expected_edit_version?: number }) => {
        const version = input?.expected_edit_version ?? 2;
        return makePreviewJob(pid, "frame", {
          job_id: `pj_frame_v${version}`,
          status: "completed",
          source_edit_version: version,
          artifact: {
            kind: "frame",
            cache_key: `key_frame_v${version}`,
            cache_hit: false,
            filename: `frame_v${version}.png`,
            url: `/api/projects/${pid}/previews/frame_v${version}.png`,
            width: 1280,
            height: 720,
            elapsed_sec: 0.5,
            created_at: "2026-12-25T09:10:00Z",
          },
        });
      },
    );
    const server = createTwoProjectServer({ submitFramePreviewJob });

    render(<App api={server.api} />);
    await screen.findByDisplayValue("Song Alpha");
    await user.click(screen.getByRole("button", { name: "单帧快览" }));
    const imgV2 = await screen.findByAltText(/Blender 单帧真渲染预览/i);
    expect(imgV2).toHaveAttribute(
      "src",
      "/api/projects/proj-a/previews/frame_v2.png",
    );
    expect(screen.getByTestId("frame-artifact-version")).toHaveTextContent(
      "基于编辑版本 v2",
    );
    expect(
      screen.queryByTestId("stale-frame-artifact"),
    ).not.toBeInTheDocument();

    const titleInput = screen.getByLabelText(/曲目名称/i);
    await user.clear(titleInput);
    await user.type(titleInput, "Alpha Saved V3");
    await user.click(screen.getByRole("button", { name: "保存曲目信息" }));
    await waitFor(() => {
      expect(server.store.get("proj-a")?.edit_version).toBe(3);
    });

    expect(await screen.findByTestId("stale-frame-artifact")).toHaveTextContent(
      /旧版本预览（当前 v3）/,
    );
    expect(screen.getByTestId("stale-frame-artifact-notice")).toHaveTextContent(
      /基于旧版本 v2/,
    );
    expect(screen.getByAltText(/Blender 单帧真渲染预览/i)).toHaveAttribute(
      "data-stale",
      "true",
    );

    await user.click(screen.getByRole("button", { name: "单帧快览" }));
    await waitFor(() => {
      expect(submitFramePreviewJob).toHaveBeenLastCalledWith(
        "proj-a",
        expect.objectContaining({ expected_edit_version: 3 }),
      );
    });
    await waitFor(() => {
      expect(screen.getByTestId("frame-artifact-version")).toHaveTextContent(
        "基于编辑版本 v3",
      );
    });
    expect(
      screen.queryByTestId("stale-frame-artifact"),
    ).not.toBeInTheDocument();
  });
});
