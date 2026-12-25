import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import {
  createHttpProjectApiClient,
  NotesEditConflictError,
  ProjectEditConflictError,
  type AiTuneResponse,
  type AiTuneUndoResponse,
  type ClipPreviewInput,
  type EscapeHatchStatusResponse,
  type FramePreviewInput,
  type FullRenderInput,
  type LlmConfigPublicView,
  type LlmTestInput,
  type LlmTestResult,
  type PreviewArtifactResponse,
  type PreviewJobListResponse,
  type PreviewJobResponse,
  type ProjectApiClient,
  type ProjectCacheCleanupInput,
  type ProjectCacheSummaryResponse,
  type PublishingNotesResponse,
  type RenderJobResponse,
  type RerunStepName,
  type SongProject,
  type StepRerunInput,
  type TemplateSummary,
  type UpdateLlmConfigInput,
  type UpdateProjectPatch,
  type UploadAssetsInput,
} from "./api/projects";
import { CreateProjectForm } from "./components/CreateProjectForm";
import { LlmSettingsPanel } from "./components/LlmSettingsPanel";
import { ProjectSidebar } from "./components/ProjectSidebar";
import { ProjectWorkspace } from "./components/ProjectWorkspace";

const PAGE_SIZE = 50;

interface AppProps {
  api?: ProjectApiClient;
}

export interface ProjectConflictState {
  projectId: string;
  message: string;
  expectedEditVersion: number;
  currentEditVersion: number;
  latestProject: SongProject;
}

export interface NotesConflictState {
  projectId: string;
  message: string;
  expectedNotesVersion: number;
  currentNotesVersion: number;
  latestNotes: PublishingNotesResponse;
}

function errorMessage(err: unknown): string {
  if (err instanceof Error && err.message) {
    return err.message;
  }
  return "操作失败，请稍后重试。";
}

export function App({ api }: AppProps) {
  const client = useMemo(() => api ?? createHttpProjectApiClient(), [api]);

  const [projects, setProjects] = useState<SongProject[]>([]);
  const [templates, setTemplates] = useState<TemplateSummary[]>([]);
  const [totalProjects, setTotalProjects] = useState<number>(0);
  const [activeProject, setActiveProject] = useState<SongProject | null>(null);
  const [isCreating, setIsCreating] = useState<boolean>(true);
  const [loadingList, setLoadingList] = useState<boolean>(true);
  const [busy, setBusy] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);
  const [llmConfig, setLlmConfig] = useState<LlmConfigPublicView | null>(null);
  const [showLlmSettings, setShowLlmSettings] = useState<boolean>(false);
  const [activeNotes, setActiveNotes] = useState<string>("");
  const [activeNotesVersion, setActiveNotesVersion] = useState<
    number | undefined
  >(undefined);
  const [projectConflict, setProjectConflict] =
    useState<ProjectConflictState | null>(null);
  const [notesConflict, setNotesConflict] = useState<NotesConflictState | null>(
    null,
  );
  const [escapeHatchStatus, setEscapeHatchStatus] =
    useState<EscapeHatchStatusResponse | null>(null);
  const [escapeHatchNotice, setEscapeHatchNotice] = useState<string | null>(
    null,
  );
  const [cacheSummary, setCacheSummary] =
    useState<ProjectCacheSummaryResponse | null>(null);
  const [cacheNotice, setCacheNotice] = useState<string | null>(null);

  const selectSeqRef = useRef(0);
  const activeProjectIdRef = useRef<string | null>(null);
  activeProjectIdRef.current = isCreating
    ? null
    : (activeProject?.project_id ?? null);

  const refreshProjects = useCallback(
    async (limit = Math.max(PAGE_SIZE, projects.length)) => {
      const res = await client.listProjects({ limit, offset: 0 });
      setProjects(res.items);
      setTotalProjects(res.total);
      return res.items;
    },
    [client, projects.length],
  );

  useEffect(() => {
    let cancelled = false;
    async function init() {
      setLoadingList(true);
      setError(null);
      try {
        const [res, tplRes] = await Promise.all([
          client.listProjects({ limit: PAGE_SIZE, offset: 0 }),
          client.listTemplates
            ? client.listTemplates().catch(() => ({ items: [] }))
            : Promise.resolve({ items: [] }),
        ]);
        if (cancelled) return;
        setTemplates(tplRes.items);
        setProjects(res.items);
        setTotalProjects(res.total);
        if (res.items.length > 0) {
          setActiveProject(res.items[0]);
          setIsCreating(false);
        } else {
          setActiveProject(null);
          setIsCreating(true);
        }
      } catch (err) {
        if (!cancelled) {
          setError(errorMessage(err));
        }
      } finally {
        if (!cancelled) {
          setLoadingList(false);
        }
      }
    }
    void init();
    if (client.getLlmConfig) {
      void client
        .getLlmConfig()
        .then((cfg) => {
          if (!cancelled) setLlmConfig(cfg);
        })
        .catch(() => {
          // LLM config is optional; pure manual mode remains unaffected
        });
    }
    return () => {
      cancelled = true;
    };
  }, [client]);

  useEffect(() => {
    let cancelled = false;
    const pid = activeProject?.project_id;
    if (!pid || !client.getNotes) {
      setActiveNotes("");
      setActiveNotesVersion(undefined);
      return;
    }
    void client
      .getNotes(pid)
      .then((res) => {
        if (!cancelled) {
          setActiveNotes(res.content);
          setActiveNotesVersion(res.notes_version);
        }
      })
      .catch(() => {
        if (!cancelled) {
          setActiveNotes("");
          setActiveNotesVersion(undefined);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [client, activeProject?.project_id, activeProject?.notes_version]);

  useEffect(() => {
    let cancelled = false;
    const pid = activeProject?.project_id;
    if (!pid || !client.getEscapeHatchStatus) {
      setEscapeHatchStatus(null);
      setEscapeHatchNotice(null);
      return;
    }
    void client
      .getEscapeHatchStatus(pid)
      .then((res) => {
        if (!cancelled) setEscapeHatchStatus(res);
      })
      .catch(() => {
        if (!cancelled) setEscapeHatchStatus(null);
      });
    return () => {
      cancelled = true;
    };
  }, [client, activeProject?.project_id, activeProject?.version]);

  useEffect(() => {
    let cancelled = false;
    const pid = activeProject?.project_id;
    if (!pid || !client.getProjectCacheSummary) {
      setCacheSummary(null);
      setCacheNotice(null);
      return;
    }
    void client
      .getProjectCacheSummary(pid)
      .then((res) => {
        if (!cancelled) setCacheSummary(res);
      })
      .catch(() => {
        if (!cancelled) setCacheSummary(null);
      });
    return () => {
      cancelled = true;
    };
  }, [
    client,
    activeProject?.project_id,
    activeProject?.version,
    activeProject?.render_state?.status,
  ]);

  const handleCleanupCache = useCallback(
    async (
      projectId: string,
      input: ProjectCacheCleanupInput,
    ): Promise<void> => {
      if (!client.cleanupProjectCache) return;
      setBusy(true);
      setError(null);
      try {
        const res = await client.cleanupProjectCache(projectId, input);
        setCacheNotice(res.warning ?? res.message);
        if (client.getProjectCacheSummary) {
          const nextSummary = await client.getProjectCacheSummary(projectId);
          setCacheSummary(nextSummary);
        }
      } catch (err) {
        setError(errorMessage(err));
      } finally {
        setBusy(false);
      }
    },
    [client],
  );

  const handleRefreshEscapeHatch = useCallback(
    async (projectId: string): Promise<void> => {
      if (!client.getEscapeHatchStatus) return;
      setBusy(true);
      setError(null);
      try {
        const res = await client.getEscapeHatchStatus(projectId);
        setEscapeHatchStatus(res);
        setEscapeHatchNotice(res.message);
      } catch (err) {
        setError(errorMessage(err));
      } finally {
        setBusy(false);
      }
    },
    [client],
  );

  const handleExportEscapeHatch = useCallback(
    async (projectId: string): Promise<void> => {
      if (!client.exportEscapeHatchScene) return;
      setBusy(true);
      setError(null);
      try {
        const res = await client.exportEscapeHatchScene(projectId);
        setEscapeHatchStatus(res);
        setEscapeHatchNotice(res.message);
      } catch (err) {
        setError(errorMessage(err));
      } finally {
        setBusy(false);
      }
    },
    [client],
  );

  const handleOpenEscapeHatch = useCallback(
    async (projectId: string): Promise<void> => {
      if (!client.openEscapeHatchScene) return;
      setBusy(true);
      setError(null);
      try {
        const res = await client.openEscapeHatchScene(projectId);
        setEscapeHatchNotice(res.message);
      } catch (err) {
        setError(errorMessage(err));
      } finally {
        setBusy(false);
      }
    },
    [client],
  );

  const handleReassembleEscapeHatch = useCallback(
    async (projectId: string): Promise<void> => {
      if (!client.reassembleEscapeHatchScene) return;
      setBusy(true);
      setError(null);
      try {
        const res = await client.reassembleEscapeHatchScene(projectId, true);
        setEscapeHatchStatus(res);
        setEscapeHatchNotice(res.message);
      } catch (err) {
        setError(errorMessage(err));
      } finally {
        setBusy(false);
      }
    },
    [client],
  );

  const runProjectMutation = useCallback(
    async (task: () => Promise<SongProject>): Promise<boolean> => {
      setBusy(true);
      setError(null);
      try {
        const updated = await task();
        setActiveProject(updated);
        await refreshProjects();
        return true;
      } catch (err) {
        setError(errorMessage(err));
        return false;
      } finally {
        setBusy(false);
      }
    },
    [refreshProjects],
  );

  const handleSelectProject = useCallback(
    async (projectId: string) => {
      const seq = ++selectSeqRef.current;
      setBusy(true);
      setError(null);
      try {
        const loaded = await client.getProject(projectId);
        if (seq !== selectSeqRef.current) return;
        setActiveProject(loaded);
        setProjectConflict(null);
        setNotesConflict(null);
        setIsCreating(false);
        setProjects((prev) =>
          prev.map((item) =>
            item.project_id === loaded.project_id ? loaded : item,
          ),
        );
      } catch (err) {
        if (seq === selectSeqRef.current) {
          setError(errorMessage(err));
        }
      } finally {
        if (seq === selectSeqRef.current) {
          setBusy(false);
        }
      }
    },
    [client],
  );

  const handleLoadMore = useCallback(async () => {
    setBusy(true);
    setError(null);
    try {
      const res = await client.listProjects({
        limit: PAGE_SIZE,
        offset: projects.length,
      });
      setTotalProjects(res.total);
      setProjects((prev) => {
        const seen = new Set(prev.map((p) => p.project_id));
        const extra = res.items.filter((p) => !seen.has(p.project_id));
        return [...prev, ...extra];
      });
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  }, [client, projects.length]);

  const handleCreateAndUpload = useCallback(
    async (input: {
      name?: string;
      audio: File;
      cover?: File | null;
      background?: File | null;
    }) => {
      setBusy(true);
      setError(null);
      let created: SongProject | null = null;
      try {
        created = await client.createProject({ name: input.name });
        const analyzed = await client.uploadAssets(created.project_id, {
          audio: input.audio,
          cover: input.cover,
          background: input.background,
          autoAnalyze: true,
        });
        setActiveProject(analyzed);
        setIsCreating(false);
        await refreshProjects();
      } catch (err) {
        setError(errorMessage(err));
        if (created) {
          try {
            const latest = await client.getProject(created.project_id);
            if (latest.assets.audio_relpath) {
              setActiveProject(latest);
              setIsCreating(false);
            } else {
              await client.deleteProject(created.project_id);
            }
            await refreshProjects();
          } catch {
            // keep original upload/analysis error visible
          }
        }
      } finally {
        setBusy(false);
      }
    },
    [client, refreshProjects],
  );

  const handleUploadAssets = useCallback(
    (projectId: string, input: UploadAssetsInput) =>
      runProjectMutation(() => client.uploadAssets(projectId, input)),
    [client, runProjectMutation],
  );

  const handleUpdateProject = useCallback(
    async (projectId: string, patch: UpdateProjectPatch): Promise<boolean> => {
      const expectedEditVersion =
        patch.expected_edit_version ?? activeProject?.edit_version;
      const versionedPatch: UpdateProjectPatch =
        expectedEditVersion !== undefined
          ? { ...patch, expected_edit_version: expectedEditVersion }
          : patch;
      setBusy(true);
      setError(null);
      try {
        const updated = await client.updateProject(projectId, versionedPatch);
        if (activeProjectIdRef.current === projectId) {
          setProjectConflict(null);
          setActiveProject(updated);
        }
        await refreshProjects();
        return true;
      } catch (err) {
        if (err instanceof ProjectEditConflictError) {
          if (activeProjectIdRef.current === projectId) {
            setProjectConflict({
              projectId,
              message: err.message,
              expectedEditVersion: err.expectedEditVersion,
              currentEditVersion: err.currentEditVersion,
              latestProject: err.latestProject,
            });
          }
          setProjects((prev) =>
            prev.map((item) =>
              item.project_id === err.latestProject.project_id
                ? err.latestProject
                : item,
            ),
          );
          return false;
        }
        if (activeProjectIdRef.current === projectId) {
          setError(errorMessage(err));
        }
        return false;
      } finally {
        setBusy(false);
      }
    },
    [activeProject?.edit_version, client, refreshProjects],
  );

  const handleAdoptLatestProject = useCallback(() => {
    if (!projectConflict) return;
    if (activeProjectIdRef.current === projectConflict.projectId) {
      setActiveProject(projectConflict.latestProject);
    }
    setProjectConflict(null);
  }, [projectConflict]);

  const handleReanalyze = useCallback(
    (projectId: string) =>
      runProjectMutation(() => client.analyzeProject(projectId)),
    [client, runProjectMutation],
  );

  const handleRenderFramePreview = useCallback(
    async (
      projectId: string,
      input: FramePreviewInput,
    ): Promise<PreviewArtifactResponse | null> => {
      if (!client.renderFramePreview) return null;
      setBusy(true);
      setError(null);
      try {
        return await client.renderFramePreview(projectId, input);
      } catch (err) {
        setError(errorMessage(err));
        return null;
      } finally {
        setBusy(false);
      }
    },
    [client],
  );

  const handleRenderClipPreview = useCallback(
    async (
      projectId: string,
      input: ClipPreviewInput,
    ): Promise<PreviewArtifactResponse | null> => {
      if (!client.renderClipPreview) return null;
      setBusy(true);
      setError(null);
      try {
        return await client.renderClipPreview(projectId, input);
      } catch (err) {
        setError(errorMessage(err));
        return null;
      } finally {
        setBusy(false);
      }
    },
    [client],
  );

  const handleSubmitFramePreviewJob = useCallback(
    async (
      projectId: string,
      input: FramePreviewInput,
    ): Promise<PreviewJobResponse | null> => {
      if (!client.submitFramePreviewJob) return null;
      setError(null);
      try {
        return await client.submitFramePreviewJob(projectId, input);
      } catch (err) {
        if (err instanceof ProjectEditConflictError) {
          if (activeProjectIdRef.current === projectId) {
            setProjectConflict({
              projectId,
              message: err.message,
              expectedEditVersion: err.expectedEditVersion,
              currentEditVersion: err.currentEditVersion,
              latestProject: err.latestProject,
            });
          }
          return null;
        }
        setError(errorMessage(err));
        return null;
      }
    },
    [client],
  );

  const handleSubmitClipPreviewJob = useCallback(
    async (
      projectId: string,
      input: ClipPreviewInput,
    ): Promise<PreviewJobResponse | null> => {
      if (!client.submitClipPreviewJob) return null;
      setError(null);
      try {
        return await client.submitClipPreviewJob(projectId, input);
      } catch (err) {
        if (err instanceof ProjectEditConflictError) {
          if (activeProjectIdRef.current === projectId) {
            setProjectConflict({
              projectId,
              message: err.message,
              expectedEditVersion: err.expectedEditVersion,
              currentEditVersion: err.currentEditVersion,
              latestProject: err.latestProject,
            });
          }
          return null;
        }
        setError(errorMessage(err));
        return null;
      }
    },
    [client],
  );

  const handleGetPreviewJob = useCallback(
    async (
      projectId: string,
      jobId: string,
    ): Promise<PreviewJobResponse | null> => {
      if (!client.getPreviewJob) return null;
      try {
        return await client.getPreviewJob(projectId, jobId);
      } catch {
        return null;
      }
    },
    [client],
  );

  const handleListPreviewJobs = useCallback(
    async (
      projectId: string,
      activeOnly = false,
    ): Promise<PreviewJobListResponse | null> => {
      if (!client.listPreviewJobs) return null;
      try {
        return await client.listPreviewJobs(projectId, activeOnly);
      } catch {
        return null;
      }
    },
    [client],
  );

  const handleCancelPreviewJob = useCallback(
    async (
      projectId: string,
      jobId: string,
    ): Promise<PreviewJobResponse | null> => {
      if (!client.cancelPreviewJob) return null;
      setError(null);
      try {
        return await client.cancelPreviewJob(projectId, jobId);
      } catch (err) {
        setError(errorMessage(err));
        return null;
      }
    },
    [client],
  );

  const handleKickstart = useCallback(
    async (projectId: string): Promise<boolean> => {
      if (!client.kickstartProject) return false;
      const ok = await runProjectMutation(() =>
        client.kickstartProject!(projectId),
      );
      if (ok && client.getNotes) {
        try {
          const notes = await client.getNotes(projectId);
          setActiveNotes(notes.content);
          setActiveNotesVersion(notes.notes_version);
          setNotesConflict(null);
        } catch {
          // notes are optional
        }
      }
      return ok;
    },
    [client, runProjectMutation],
  );

  const handleTuneProject = useCallback(
    async (
      projectId: string,
      instruction: string,
    ): Promise<AiTuneResponse | null> => {
      if (!client.tuneProject) return null;
      setBusy(true);
      setError(null);
      try {
        const res = await client.tuneProject(projectId, instruction);
        if (res.applied) {
          setActiveProject(res.project);
          await refreshProjects();
        }
        return res;
      } catch (err) {
        setError(errorMessage(err));
        return null;
      } finally {
        setBusy(false);
      }
    },
    [client, refreshProjects],
  );

  const handleUndoAiTune = useCallback(
    async (projectId: string): Promise<AiTuneUndoResponse | null> => {
      if (!client.undoAiTune) return null;
      setBusy(true);
      setError(null);
      try {
        const res = await client.undoAiTune(projectId);
        if (res.reverted) {
          setActiveProject(res.project);
          await refreshProjects();
        }
        return res;
      } catch (err) {
        setError(errorMessage(err));
        return null;
      } finally {
        setBusy(false);
      }
    },
    [client, refreshProjects],
  );

  const handleSaveNotes = useCallback(
    async (
      projectId: string,
      content: string,
      expectedNotesVersionOverride?: number,
    ): Promise<boolean> => {
      if (!client.saveNotes) return false;
      const expectedVersion =
        expectedNotesVersionOverride ?? activeNotesVersion;
      setBusy(true);
      setError(null);
      try {
        const saved =
          expectedVersion !== undefined
            ? await client.saveNotes(projectId, content, expectedVersion)
            : await client.saveNotes(projectId, content);
        if (activeProjectIdRef.current === projectId) {
          setActiveNotes(saved.content);
          setActiveNotesVersion(saved.notes_version);
          setNotesConflict(null);
        }
        return true;
      } catch (err) {
        if (err instanceof NotesEditConflictError) {
          if (activeProjectIdRef.current === projectId) {
            setNotesConflict({
              projectId,
              message: err.message,
              expectedNotesVersion: err.expectedNotesVersion,
              currentNotesVersion: err.currentNotesVersion,
              latestNotes: err.latestNotes,
            });
          }
          return false;
        }
        if (activeProjectIdRef.current === projectId) {
          setError(errorMessage(err));
        }
        return false;
      } finally {
        setBusy(false);
      }
    },
    [activeNotesVersion, client],
  );

  const handleAdoptLatestNotes = useCallback(() => {
    if (!notesConflict) return;
    if (activeProjectIdRef.current === notesConflict.projectId) {
      setActiveNotes(notesConflict.latestNotes.content);
      setActiveNotesVersion(notesConflict.latestNotes.notes_version);
    }
    setNotesConflict(null);
  }, [notesConflict]);

  const handleSaveLlmConfig = useCallback(
    async (
      patch: UpdateLlmConfigInput,
    ): Promise<LlmConfigPublicView | null> => {
      if (!client.updateLlmConfig) return null;
      setBusy(true);
      setError(null);
      try {
        const updated = await client.updateLlmConfig(patch);
        setLlmConfig(updated);
        return updated;
      } catch (err) {
        setError(errorMessage(err));
        return null;
      } finally {
        setBusy(false);
      }
    },
    [client],
  );

  const handleTestLlmConnection = useCallback(
    async (input: LlmTestInput): Promise<LlmTestResult | null> => {
      if (!client.testLlmConnection) return null;
      setError(null);
      try {
        return await client.testLlmConnection(input);
      } catch (err) {
        setError(errorMessage(err));
        return null;
      }
    },
    [client],
  );

  const applyRenderJob = useCallback((job: RenderJobResponse) => {
    setActiveProject((prev) => {
      if (!prev || prev.project_id !== job.project_id) return prev;
      return {
        ...prev,
        status:
          job.render_state.status === "completed" ? "rendered" : prev.status,
        render_state: job.render_state,
        steps: job.steps,
        pipeline_logs: job.pipeline_logs,
      };
    });
  }, []);

  const activeRenderPhase =
    activeProject?.render_state?.phase ?? activeProject?.render_state?.status;
  useEffect(() => {
    const pid = activeProject?.project_id;
    const isRunning =
      activeRenderPhase === "queued" ||
      activeRenderPhase === "preparing" ||
      activeRenderPhase === "rendering_frames" ||
      activeRenderPhase === "encoding" ||
      activeRenderPhase === "verifying" ||
      activeRenderPhase === "cancelling";
    if (!pid || !isRunning || !client.getRenderStatus) {
      return;
    }
    let cancelled = false;
    const timer = window.setInterval(() => {
      void client.getRenderStatus!(pid)
        .then((job) => {
          if (!cancelled) applyRenderJob(job);
        })
        .catch(() => {
          // transient poll failure; retry on next tick
        });
    }, 1200);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [client, activeProject?.project_id, activeRenderPhase, applyRenderJob]);

  const handleStartFullRender = useCallback(
    async (projectId: string, input: FullRenderInput): Promise<void> => {
      if (!client.startFullRender) return;
      setError(null);
      try {
        const job = await client.startFullRender(projectId, input);
        applyRenderJob(job);
      } catch (err) {
        setError(errorMessage(err));
      }
    },
    [client, applyRenderJob],
  );

  const handleCancelFullRender = useCallback(
    async (projectId: string, jobId?: string | null): Promise<void> => {
      if (!client.cancelFullRender) return;
      setError(null);
      try {
        const job =
          jobId !== undefined && jobId !== null
            ? await client.cancelFullRender(projectId, jobId)
            : await client.cancelFullRender(projectId);
        applyRenderJob(job);
      } catch (err) {
        setError(errorMessage(err));
      }
    },
    [client, applyRenderJob],
  );

  const handleRerunStep = useCallback(
    async (
      projectId: string,
      step: RerunStepName,
      input?: StepRerunInput,
    ): Promise<void> => {
      if (!client.rerunStep) return;
      setBusy(true);
      setError(null);
      try {
        const res = await client.rerunStep(projectId, step, input);
        if (res.project) {
          setActiveProject(res.project);
        }
        if (res.render_job) {
          applyRenderJob(res.render_job);
        }
      } catch (err) {
        setError(errorMessage(err));
      } finally {
        setBusy(false);
      }
    },
    [client, applyRenderJob],
  );

  const handleDeleteProject = useCallback(
    async (projectId: string): Promise<boolean> => {
      setBusy(true);
      setError(null);
      try {
        await client.deleteProject(projectId);
        const remaining = await refreshProjects();
        if (remaining.length > 0) {
          setActiveProject(remaining[0]);
          setIsCreating(false);
        } else {
          setActiveProject(null);
          setIsCreating(true);
        }
        return true;
      } catch (err) {
        setError(errorMessage(err));
        return false;
      } finally {
        setBusy(false);
      }
    },
    [client, refreshProjects],
  );

  return (
    <div className="workbench-shell">
      <ProjectSidebar
        projects={projects}
        totalCount={totalProjects}
        activeProjectId={activeProject?.project_id ?? null}
        isCreating={isCreating}
        loadingList={loadingList}
        busy={busy}
        onSelectNew={() => {
          selectSeqRef.current += 1;
          setError(null);
          setProjectConflict(null);
          setNotesConflict(null);
          setIsCreating(true);
        }}
        onSelectProject={(id) => {
          void handleSelectProject(id);
        }}
        onLoadMore={() => {
          void handleLoadMore();
        }}
      />

      <main className="workspace">
        <div
          className="actions-row"
          style={{ justifyContent: "space-between", marginBottom: "12px" }}
        >
          <span className={`pill ${llmConfig?.configured ? "pill--ok" : ""}`}>
            {llmConfig?.configured
              ? `AI 模型已连接：${llmConfig.model}`
              : "AI 未配置（纯手动模式 100% 可用）"}
          </span>
          {client.updateLlmConfig && (
            <button
              type="button"
              className="btn btn--ghost"
              onClick={() => setShowLlmSettings((prev) => !prev)}
            >
              {showLlmSettings ? "隐藏 AI 设置" : "AI 模型设置"}
            </button>
          )}
        </div>

        {showLlmSettings && client.updateLlmConfig && (
          <LlmSettingsPanel
            config={llmConfig}
            busy={busy}
            onSave={handleSaveLlmConfig}
            onTest={handleTestLlmConnection}
            onClose={() => setShowLlmSettings(false)}
          />
        )}

        {error && (
          <div className="alert alert--error" role="alert">
            <span>{error}</span>
            <button
              type="button"
              className="btn btn--ghost"
              onClick={() => setError(null)}
            >
              关闭
            </button>
          </div>
        )}

        {isCreating || !activeProject ? (
          <CreateProjectForm
            busy={busy}
            onCreateAndUpload={handleCreateAndUpload}
          />
        ) : (
          <ProjectWorkspace
            project={activeProject}
            templates={templates}
            busy={busy}
            notesContent={activeNotes}
            notesVersion={activeNotesVersion}
            projectConflict={
              projectConflict?.projectId === activeProject.project_id
                ? projectConflict
                : null
            }
            notesConflict={
              notesConflict?.projectId === activeProject.project_id
                ? notesConflict
                : null
            }
            llmConfigured={Boolean(llmConfig?.configured)}
            onUploadAssets={handleUploadAssets}
            onUpdateProject={handleUpdateProject}
            onAdoptLatestProject={handleAdoptLatestProject}
            onReanalyze={handleReanalyze}
            onKickstart={client.kickstartProject ? handleKickstart : undefined}
            onTuneProject={client.tuneProject ? handleTuneProject : undefined}
            onUndoAiTune={client.undoAiTune ? handleUndoAiTune : undefined}
            onOpenLlmSettings={
              client.updateLlmConfig
                ? () => setShowLlmSettings(true)
                : undefined
            }
            onSaveNotes={client.saveNotes ? handleSaveNotes : undefined}
            onAdoptLatestNotes={handleAdoptLatestNotes}
            onDeleteProject={handleDeleteProject}
            onRenderFramePreview={handleRenderFramePreview}
            onRenderClipPreview={handleRenderClipPreview}
            onSubmitFramePreviewJob={
              client.submitFramePreviewJob
                ? handleSubmitFramePreviewJob
                : undefined
            }
            onSubmitClipPreviewJob={
              client.submitClipPreviewJob
                ? handleSubmitClipPreviewJob
                : undefined
            }
            onGetPreviewJob={
              client.getPreviewJob ? handleGetPreviewJob : undefined
            }
            onListPreviewJobs={
              client.listPreviewJobs ? handleListPreviewJobs : undefined
            }
            onCancelPreviewJob={
              client.cancelPreviewJob ? handleCancelPreviewJob : undefined
            }
            onStartFullRender={
              client.startFullRender ? handleStartFullRender : undefined
            }
            onCancelFullRender={
              client.cancelFullRender ? handleCancelFullRender : undefined
            }
            onRerunStep={client.rerunStep ? handleRerunStep : undefined}
            cacheSummary={cacheSummary}
            cacheNotice={cacheNotice}
            onCleanupCache={
              client.cleanupProjectCache ? handleCleanupCache : undefined
            }
            escapeHatchStatus={escapeHatchStatus}
            escapeHatchNotice={escapeHatchNotice}
            onRefreshEscapeHatch={
              client.getEscapeHatchStatus ? handleRefreshEscapeHatch : undefined
            }
            onExportEscapeHatch={
              client.exportEscapeHatchScene
                ? handleExportEscapeHatch
                : undefined
            }
            onOpenEscapeHatch={
              client.openEscapeHatchScene ? handleOpenEscapeHatch : undefined
            }
            onReassembleEscapeHatch={
              client.reassembleEscapeHatchScene
                ? handleReassembleEscapeHatch
                : undefined
            }
          />
        )}
      </main>
    </div>
  );
}
