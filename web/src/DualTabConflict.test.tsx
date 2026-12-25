import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import {
  createHttpProjectApiClient,
  NotesEditConflictError,
  ProjectEditConflictError,
  type ProjectApiClient,
  type PublishingNotesResponse,
  type RenderJobResponse,
  type SongProject,
  type UpdateProjectPatch,
} from "./api/projects";
import { App } from "./App";

function createInMemoryVersionedServer() {
  let project: SongProject = {
    schema_version: "1.0",
    project_id: "dual-tab-song",
    version: 2,
    edit_version: 1,
    notes_version: 1,
    name: "Initial Song",
    status: "analyzed",
    created_at: "2026-12-25T08:00:00Z",
    updated_at: "2026-12-25T08:00:00Z",
    archived: false,
    template_id: "cyber-hud",
    track: {
      title: "Initial Song",
      artist: "Orig Artist",
      genre: "Electronic",
      duration_sec: 120,
      sample_rate: 48000,
      channels: 2,
      has_embedded_cover: false,
      source_filename: "song.wav",
      metadata_source: "tags",
    },
    assets: {
      audio_filename: "song.wav",
      audio_relpath: "inputs/audio.wav",
      cover_filename: null,
      cover_relpath: null,
      cover_source: "none",
      background_filename: null,
      background_relpath: null,
      background_source: "none",
    },
    audio_overview: {
      bpm: 120,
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
      beat_count: 240,
      stems_enabled: false,
      stems_available: [],
      analyzed_at: "2026-12-25T08:00:00Z",
    },
    audio_features_relpath: "audio_features.json",
    steps: {
      upload: "completed",
      analyze: "completed",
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
  let notesContent = "Initial notes";

  const cloneProject = (): SongProject => structuredClone(project);
  const currentNotes = (): PublishingNotesResponse => ({
    content: notesContent,
    notes_relpath: "notes.md",
    notes_version: project.notes_version ?? 1,
    updated_at: project.updated_at,
  });

  const api: ProjectApiClient = {
    listTemplates: vi.fn(async () => ({ items: [] })),
    listProjects: vi.fn(async () => ({ items: [cloneProject()], total: 1 })),
    createProject: vi.fn(async () => cloneProject()),
    getProject: vi.fn(async () => cloneProject()),
    updateProject: vi.fn(async (_id: string, patch: UpdateProjectPatch) => {
      const currentEdit = project.edit_version ?? 1;
      if (
        patch.expected_edit_version !== undefined &&
        patch.expected_edit_version !== currentEdit
      ) {
        throw new ProjectEditConflictError(
          `工程已在别处修改（当前编辑版本 ${currentEdit}，提交基于版本 ${patch.expected_edit_version}）`,
          patch.expected_edit_version,
          currentEdit,
          cloneProject(),
        );
      }
      project = {
        ...project,
        version: project.version + 1,
        edit_version: currentEdit + 1,
        name: patch.name ?? project.name,
        template_id: patch.template_id ?? project.template_id,
        visual_components: patch.visual_components ?? project.visual_components,
        track: patch.track
          ? {
              ...project.track,
              title: patch.track.title ?? project.track.title,
              artist: patch.track.artist ?? project.track.artist,
              genre: patch.track.genre ?? project.track.genre,
              metadata_source: "manual",
            }
          : project.track,
      };
      return cloneProject();
    }),
    uploadAssets: vi.fn(async () => cloneProject()),
    analyzeProject: vi.fn(async () => cloneProject()),
    deleteProject: vi.fn(async () => undefined),
    getLlmConfig: vi.fn(async () => ({
      configured: false,
      base_url: "",
      model: "",
      auto_kickstart: false,
      timeout_sec: 30,
      has_api_key: false,
      api_key_masked: null,
    })),
    getNotes: vi.fn(async () => currentNotes()),
    saveNotes: vi.fn(
      async (_id: string, content: string, expectedNotesVersion?: number) => {
        const currentVer = project.notes_version ?? 1;
        if (
          expectedNotesVersion !== undefined &&
          expectedNotesVersion !== currentVer
        ) {
          throw new NotesEditConflictError(
            `宣发灵感笔记已在别处修改（当前版本 ${currentVer}，提交基于版本 ${expectedNotesVersion}）`,
            expectedNotesVersion,
            currentVer,
            currentNotes(),
          );
        }
        notesContent = content;
        project = {
          ...project,
          version: project.version + 1,
          notes_version: currentVer + 1,
        };
        return currentNotes();
      },
    ),
    getEscapeHatchStatus: vi.fn(async () => ({
      project_id: project.project_id,
      exists: false,
      scene_blend_relpath: null,
      scene_blend_abspath: null,
      is_custom_edited: false,
      use_custom_scene_for_render: false,
      exported_sha256: null,
      exported_at: null,
      last_detected_sha256: null,
      last_detected_at: null,
      message: "",
    })),
  };

  return {
    api,
    getServerProject: cloneProject,
    getServerNotes: currentNotes,
  };
}

describe("Dual-tab edit protection (#38)", () => {
  it("prevents a stale second tab from overwriting saved edits, keeps its draft, and supports compare + reapply", async () => {
    const user = userEvent.setup();
    const server = createInMemoryVersionedServer();

    const tab1 = render(<App api={server.api} />);
    const tab2 = render(<App api={server.api} />);

    const tab1Title = await within(tab1.container).findByLabelText(/曲目名称/i);
    const tab2Title = await within(tab2.container).findByLabelText(/曲目名称/i);

    // Tab 1 edits and saves first -> edit_version becomes 2
    await user.clear(tab1Title);
    await user.type(tab1Title, "Tab 1 Saved Title");
    await user.click(
      within(tab1.container).getByRole("button", { name: /保存曲目信息/i }),
    );

    await waitFor(() => {
      expect(server.getServerProject().track.title).toBe("Tab 1 Saved Title");
      expect(server.getServerProject().edit_version).toBe(2);
    });

    // Tab 2 still edits based on edit_version=1 and attempts to save -> 409 conflict
    await user.clear(tab2Title);
    await user.type(tab2Title, "Tab 2 Unsaved Draft");
    await user.click(
      within(tab2.container).getByRole("button", { name: /保存曲目信息/i }),
    );

    const conflictBanner = await within(tab2.container).findByTestId(
      "project-conflict-banner",
    );
    expect(conflictBanner).toHaveTextContent(/已在别处修改/);

    // Server still keeps Tab 1's saved value, and Tab 2's draft input is preserved!
    expect(server.getServerProject().track.title).toBe("Tab 1 Saved Title");
    expect(tab2Title).toHaveValue("Tab 2 Unsaved Draft");

    // User clicks "查看最新版本" to inspect Tab 1's saved version alongside draft
    await user.click(
      within(conflictBanner).getByRole("button", { name: /查看最新版本/i }),
    );
    expect(
      within(conflictBanner).getByText(/Tab 1 Saved Title/),
    ).toBeInTheDocument();

    // User clicks "把我的改动应用到最新版本" -> saves Tab 2's draft against edit_version=2
    await user.click(
      within(conflictBanner).getByRole("button", {
        name: /把我的改动应用到最新版本/i,
      }),
    );

    await waitFor(() => {
      expect(server.getServerProject().track.title).toBe("Tab 2 Unsaved Draft");
      expect(server.getServerProject().edit_version).toBe(3);
    });
    expect(
      within(tab2.container).queryByTestId("project-conflict-banner"),
    ).not.toBeInTheDocument();
  });

  it("protects PublishingNotes across two tabs with independent notes_version", async () => {
    const user = userEvent.setup();
    const server = createInMemoryVersionedServer();

    const tab1 = render(<App api={server.api} />);
    const tab2 = render(<App api={server.api} />);

    const tab1Notes = await within(tab1.container).findByDisplayValue(
      "Initial notes",
    );
    const tab2Notes = await within(tab2.container).findByDisplayValue(
      "Initial notes",
    );

    await user.clear(tab1Notes);
    await user.type(tab1Notes, "Tab 1 saved notes");
    await user.click(
      within(tab1.container).getByRole("button", { name: /保存灵感笔记/i }),
    );

    await waitFor(() => {
      expect(server.getServerNotes().content).toBe("Tab 1 saved notes");
      expect(server.getServerNotes().notes_version).toBe(2);
    });

    await user.clear(tab2Notes);
    await user.type(tab2Notes, "Tab 2 draft notes");
    await user.click(
      within(tab2.container).getByRole("button", { name: /保存灵感笔记/i }),
    );

    const notesBanner = await within(tab2.container).findByTestId(
      "notes-conflict-banner",
    );
    expect(server.getServerNotes().content).toBe("Tab 1 saved notes");
    expect(tab2Notes).toHaveValue("Tab 2 draft notes");

    await user.click(
      within(notesBanner).getByRole("button", { name: /查看最新版本/i }),
    );
    expect(
      within(notesBanner).getByText(/Tab 1 saved notes/),
    ).toBeInTheDocument();

    await user.click(
      within(notesBanner).getByRole("button", {
        name: /把我的改动应用到最新版本/i,
      }),
    );

    await waitFor(() => {
      expect(server.getServerNotes().content).toBe("Tab 2 draft notes");
      expect(server.getServerNotes().notes_version).toBe(3);
    });
  });

  it("keeps metadata and notes drafts intact while render progress updates arrive", async () => {
    const user = userEvent.setup();
    const server = createInMemoryVersionedServer();
    const jobReply: RenderJobResponse = {
      project_id: "dual-tab-song",
      render_state: {
        job_id: "job-1",
        status: "rendering_frames",
        preset: "1080p60",
        width: 1920,
        height: 1080,
        fps: 60,
        total_frames: 100,
        completed_frames: 45,
        skipped_frames: 0,
        progress_pct: 38.2,
        stage_message: "渲染帧序列 45/100",
        error: null,
        output_relpath: null,
        output_url: null,
        frames_dir_relpath: "render/frames_1080p60",
        resumed: false,
        started_at: "2026-12-25T08:01:00Z",
        finished_at: null,
      },
      steps: {
        upload: "completed",
        analyze: "completed",
        preview: "pending",
        render: "running",
      },
      pipeline_logs: [
        {
          timestamp: "2026-12-25T08:01:05Z",
          step: "render",
          level: "info",
          message: "progress 45",
        },
      ],
    };

    const api: ProjectApiClient = {
      ...server.api,
      startFullRender: vi.fn(async () => jobReply),
      getRenderStatus: vi.fn(async () => jobReply),
    };

    render(<App api={api} />);

    const titleInput = await screen.findByLabelText(/曲目名称/i);
    const notesInput = await screen.findByDisplayValue("Initial notes");

    await user.clear(titleInput);
    await user.type(titleInput, "Draft During Render");
    await user.clear(notesInput);
    await user.type(notesInput, "Unsaved Notes During Render");

    await user.click(screen.getByRole("button", { name: /开始全片渲染 MP4/i }));
    expect(await screen.findByText(/渲染帧序列 45\/100/)).toBeInTheDocument();

    expect(titleInput).toHaveValue("Draft During Render");
    expect(notesInput).toHaveValue("Unsaved Notes During Render");

    await user.click(screen.getByRole("button", { name: /保存曲目信息/i }));
    await waitFor(() => {
      expect(server.getServerProject().track.title).toBe("Draft During Render");
    });
  });

  it("parses HTTP 409 JSON conflict payloads into typed conflict errors", async () => {
    const server = createInMemoryVersionedServer();
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            detail: "工程已在别处修改",
            code: "project_edit_conflict",
            expected_edit_version: 1,
            current_edit_version: 2,
            latest_project: { ...server.getServerProject(), edit_version: 2 },
          }),
          { status: 409, headers: { "Content-Type": "application/json" } },
        ),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            detail: "宣发灵感笔记已在别处修改",
            code: "notes_edit_conflict",
            expected_notes_version: 1,
            current_notes_version: 2,
            latest_notes: { ...server.getServerNotes(), notes_version: 2 },
          }),
          { status: 409, headers: { "Content-Type": "application/json" } },
        ),
      );
    vi.stubGlobal("fetch", fetchMock);
    try {
      const http = createHttpProjectApiClient("");
      await expect(
        http.updateProject("dual-tab-song", {
          name: "Stale",
          expected_edit_version: 1,
        }),
      ).rejects.toBeInstanceOf(ProjectEditConflictError);

      await expect(
        http.saveNotes!("dual-tab-song", "Stale note", 1),
      ).rejects.toBeInstanceOf(NotesEditConflictError);
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("keeps dirty notes base version frozen across metadata saves so stale notes still trigger 409", async () => {
    const user = userEvent.setup();
    const server = createInMemoryVersionedServer();

    const tab1 = render(<App api={server.api} />);
    const tab2 = render(<App api={server.api} />);

    const tab1Notes = await within(tab1.container).findByDisplayValue(
      "Initial notes",
    );
    const tab2Notes = await within(tab2.container).findByDisplayValue(
      "Initial notes",
    );
    const tab2Title = within(tab2.container).getByLabelText(/曲目名称/i);

    // Tab 2 starts editing notes (dirty draft at notes_version=1).
    await user.clear(tab2Notes);
    await user.type(tab2Notes, "Tab 2 dirty notes");

    // Tab 1 saves notes -> server notes_version becomes 2.
    await user.clear(tab1Notes);
    await user.type(tab1Notes, "Tab 1 newer notes");
    await user.click(
      within(tab1.container).getByRole("button", { name: /保存灵感笔记/i }),
    );
    await waitFor(() => {
      expect(server.getServerNotes().notes_version).toBe(2);
    });

    // Tab 2 saves metadata (response carries notes_version=2, edit_version=2).
    await user.clear(tab2Title);
    await user.type(tab2Title, "Tab 2 Title");
    await user.click(
      within(tab2.container).getByRole("button", { name: /保存曲目信息/i }),
    );
    await waitFor(() => {
      expect(server.getServerProject().edit_version).toBe(2);
    });

    // Tab 2's dirty notes draft must STILL submit expected_notes_version=1 and receive 409!
    expect(tab2Notes).toHaveValue("Tab 2 dirty notes");
    await user.click(
      within(tab2.container).getByRole("button", { name: /保存灵感笔记/i }),
    );

    expect(
      await within(tab2.container).findByTestId("notes-conflict-banner"),
    ).toBeInTheDocument();
    expect(server.getServerNotes().content).toBe("Tab 1 newer notes");
  });

  it("preserves field-level edits from Tab 1 when Tab 2 reapplies a different metadata field", async () => {
    const user = userEvent.setup();
    const server = createInMemoryVersionedServer();

    const tab1 = render(<App api={server.api} />);
    const tab2 = render(<App api={server.api} />);

    const tab1Artist = await within(tab1.container).findByLabelText(
      /歌手 \/ 创作者/i,
    );
    const tab2Title = await within(tab2.container).findByLabelText(/曲目名称/i);

    await user.clear(tab1Artist);
    await user.type(tab1Artist, "Tab 1 Artist");
    await user.click(
      within(tab1.container).getByRole("button", { name: /保存曲目信息/i }),
    );
    await waitFor(() => {
      expect(server.getServerProject().track.artist).toBe("Tab 1 Artist");
    });

    await user.clear(tab2Title);
    await user.type(tab2Title, "Tab 2 Only Title");
    await user.click(
      within(tab2.container).getByRole("button", { name: /保存曲目信息/i }),
    );

    const banner = await within(tab2.container).findByTestId(
      "project-conflict-banner",
    );
    await user.click(
      within(banner).getByRole("button", { name: /把我的改动应用到最新版本/i }),
    );

    await waitFor(() => {
      expect(server.getServerProject().track.title).toBe("Tab 2 Only Title");
      expect(server.getServerProject().track.artist).toBe("Tab 1 Artist");
      expect(server.getServerProject().edit_version).toBe(3);
    });
  });

  it("preserves unsaved visual component draft when saving metadata succeeds", async () => {
    const user = userEvent.setup();
    const server = createInMemoryVersionedServer();

    render(<App api={server.api} />);

    const titleInput = await screen.findByLabelText(/曲目名称/i);
    const spectrumSelect = screen.getByLabelText(/频谱形态/i);
    await user.selectOptions(spectrumSelect, "bars");
    expect(spectrumSelect).toHaveValue("bars");

    await user.clear(titleInput);
    await user.type(titleInput, "Updated Title Only");
    await user.click(screen.getByRole("button", { name: /保存曲目信息/i }));

    await waitFor(() => {
      expect(server.getServerProject().track.title).toBe("Updated Title Only");
      expect(server.getServerProject().edit_version).toBe(2);
    });
    expect(spectrumSelect).toHaveValue("bars");
  });
});
