import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import {
  createHttpProjectApiClient,
  NotesEditConflictError,
  ProjectEditConflictError,
  type AiKickstartApplyInput,
  type AiKickstartApplyResponse,
  type AiKickstartProposalResponse,
  type AiTuneApplyInput,
  type AiTuneProposalResponse,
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
import {
  ProjectWorkspace,
  type WorkspaceDraftHandle,
} from "./components/ProjectWorkspace";
import {
  UnsavedSwitchDialog,
  type PendingSwitchTarget,
} from "./components/UnsavedSwitchDialog";
import {
  decrementProjectActivity,
  getProjectBusyState,
  incrementProjectActivity,
  type ActivityCountMap,
  type OperationChannel,
} from "./workbench/activityTracker";
import {
  acquireTabSlot,
  clearProjectDraft,
  clearTrackedProjectJobs,
  listDraftProjectIds,
  loadActiveProjectId,
  loadTrackedProjectJobs,
  releaseTabSlot,
  retainTabSlot,
  saveActiveProjectId,
  saveTrackedProjectJobs,
} from "./workbench/draftStore";
import {
  createRenderReconcilerState,
  isRenderStateActive,
  reconcileRenderState,
  type RenderReconcilerState,
} from "./workbench/taskReconciler";
import {
  isTransientNetworkError,
  usePreviewJobs,
} from "./workbench/usePreviewJobs";
import { startVisibilityPoller } from "./workbench/visibilityPoller";
import { ProjectWriteQueue } from "./workbench/writeQueue";
import { displayProjectLabel } from "./utils/format";

const PAGE_SIZE = 50;

interface AppProps {
  api?: ProjectApiClient;
  tabId?: string;
  storage?: Storage | null;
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

export function App({ api, tabId: explicitTabId, storage }: AppProps) {
  const client = useMemo(() => api ?? createHttpProjectApiClient(), [api]);

  const tabIdRef = useRef<string | null>(null);
  if (tabIdRef.current === null) {
    tabIdRef.current = acquireTabSlot(explicitTabId);
  }
  const tabId = tabIdRef.current;

  useEffect(() => {
    retainTabSlot(tabId);
    return () => {
      releaseTabSlot(tabId);
    };
  }, [tabId]);

  const [projects, setProjects] = useState<SongProject[]>([]);
  const [templates, setTemplates] = useState<TemplateSummary[]>([]);
  const [totalProjects, setTotalProjects] = useState<number>(0);
  const [activeProject, setActiveProject] = useState<SongProject | null>(null);
  const [isCreating, setIsCreating] = useState<boolean>(true);
  const [loadingList, setLoadingList] = useState<boolean>(true);
  const [loadingMore, setLoadingMore] = useState<boolean>(false);
  const [creatingBusy, setCreatingBusy] = useState<boolean>(false);
  const [llmBusy, setLlmBusy] = useState<boolean>(false);
  const [activityCounts, setActivityCounts] = useState<ActivityCountMap>({});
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
  const [draftProjectIds, setDraftProjectIds] = useState<string[]>(() =>
    listDraftProjectIds(tabId, storage),
  );
  const [pendingSwitchTarget, setPendingSwitchTarget] =
    useState<PendingSwitchTarget | null>(null);
  const [renderPollRetryingByProject, setRenderPollRetryingByProject] =
    useState<Record<string, boolean>>({});

  const selectSeqRef = useRef(0);
  const activeProjectIdRef = useRef<string | null>(null);
  const notesProjectIdRef = useRef<string | null>(null);
  activeProjectIdRef.current = isCreating
    ? null
    : (activeProject?.project_id ?? null);

  const workspaceHandleRef = useRef<WorkspaceDraftHandle | null>(null);
  const writeQueueRef = useRef(new ProjectWriteQueue());
  const selfVersionBumpsRef = useRef<Map<string, Map<number, number>>>(
    new Map(),
  );
  const renderReconcilersRef = useRef<Map<string, RenderReconcilerState>>(
    new Map(),
  );
  const renderSeqRef = useRef<Map<string, number>>(new Map());
  const inFlightRenderStartRef = useRef<Set<string>>(new Set());
  const recoveredOnMountRef = useRef<Set<string>>(new Set());
  const preExistingRenderJobIdsRef = useRef<Set<string> | null>(null);
  if (preExistingRenderJobIdsRef.current === null) {
    preExistingRenderJobIdsRef.current = new Set<string>();
    const activePid = loadActiveProjectId(tabId, storage);
    if (
      activePid &&
      loadTrackedProjectJobs(tabId, activePid, storage).renderJobId
    ) {
      preExistingRenderJobIdsRef.current.add(activePid);
    }
  }

  const beginOp = useCallback(
    (projectId: string, channel: OperationChannel) => {
      setActivityCounts((prev) =>
        incrementProjectActivity(prev, projectId, channel),
      );
    },
    [],
  );

  const endOp = useCallback((projectId: string, channel: OperationChannel) => {
    setActivityCounts((prev) =>
      decrementProjectActivity(prev, projectId, channel),
    );
  }, []);

  const nextRenderSeq = useCallback((projectId: string): number => {
    const next = (renderSeqRef.current.get(projectId) ?? 0) + 1;
    renderSeqRef.current.set(projectId, next);
    return next;
  }, []);

  const persistRenderJobId = useCallback(
    (projectId: string, jobId: string | null) => {
      const existing = loadTrackedProjectJobs(tabId, projectId, storage);
      if (existing.renderJobId === jobId) return;
      saveTrackedProjectJobs(
        tabId,
        projectId,
        { ...existing, renderJobId: jobId },
        storage,
      );
    },
    [storage, tabId],
  );

  const applyRenderJob = useCallback(
    (job: RenderJobResponse, requestSeq?: number): boolean => {
      const pid = job.project_id;
      const currentTracker =
        renderReconcilersRef.current.get(pid) ?? createRenderReconcilerState();
      const { accepted, nextState } = reconcileRenderState(
        currentTracker,
        job.render_state,
        { requestSeq },
      );
      if (!accepted) {
        return false;
      }
      renderReconcilersRef.current.set(pid, nextState);
      persistRenderJobId(
        pid,
        isRenderStateActive(job.render_state) ? job.render_state.job_id : null,
      );

      setProjects((prev) =>
        prev.map((item) =>
          item.project_id === pid
            ? {
                ...item,
                status:
                  job.render_state.status === "completed"
                    ? "rendered"
                    : item.status,
                render_state: job.render_state,
                steps: job.steps,
                pipeline_logs: job.pipeline_logs,
              }
            : item,
        ),
      );

      setActiveProject((prev) => {
        if (!prev || prev.project_id !== pid) return prev;
        return {
          ...prev,
          status:
            job.render_state.status === "completed" ? "rendered" : prev.status,
          render_state: job.render_state,
          steps: job.steps,
          pipeline_logs: job.pipeline_logs,
        };
      });
      return true;
    },
    [persistRenderJobId],
  );

  const mergeLoadedProjectRenderState = useCallback(
    (loaded: SongProject): SongProject => {
      if (!loaded.render_state) return loaded;
      const pid = loaded.project_id;
      const currentTracker = renderReconcilersRef.current.get(pid);
      if (!currentTracker) {
        renderReconcilersRef.current.set(
          pid,
          createRenderReconcilerState(loaded.render_state),
        );
        if (isRenderStateActive(loaded.render_state)) {
          persistRenderJobId(pid, loaded.render_state.job_id);
        }
        return loaded;
      }
      const { accepted, nextState } = reconcileRenderState(
        currentTracker,
        loaded.render_state,
      );
      if (accepted) {
        renderReconcilersRef.current.set(pid, nextState);
        if (isRenderStateActive(loaded.render_state)) {
          persistRenderJobId(pid, loaded.render_state.job_id);
        }
        return loaded;
      }
      return {
        ...loaded,
        render_state: currentTracker.renderState ?? loaded.render_state,
      };
    },
    [persistRenderJobId],
  );

  const refreshProjects = useCallback(
    async (limit = Math.max(PAGE_SIZE, projects.length)) => {
      const res = await client.listProjects({ limit, offset: 0 });
      setProjects(res.items);
      setTotalProjects(res.total);
      return res.items;
    },
    [client, projects.length],
  );

  const handleDraftDirtyChange = useCallback(
    (projectId: string, dirty: boolean) => {
      setDraftProjectIds((prev) => {
        const has = prev.includes(projectId);
        if (dirty && !has) return [...prev, projectId];
        if (!dirty && has) return prev.filter((id) => id !== projectId);
        return prev;
      });
    },
    [],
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
          const rememberedId = loadActiveProjectId(tabId, storage);
          const initial =
            (rememberedId
              ? res.items.find((item) => item.project_id === rememberedId)
              : null) ?? res.items[0];
          const reconciled = mergeLoadedProjectRenderState(initial);
          setActiveProject(reconciled);
          setIsCreating(false);
          saveActiveProjectId(tabId, reconciled.project_id, storage);
        } else {
          setActiveProject(null);
          setIsCreating(true);
          saveActiveProjectId(tabId, null, storage);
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
  }, [client, mergeLoadedProjectRenderState, storage, tabId]);

  useEffect(() => {
    let cancelled = false;
    const pid = activeProject?.project_id;
    if (!pid || !client.getNotes) {
      notesProjectIdRef.current = null;
      setActiveNotes("");
      setActiveNotesVersion(undefined);
      return;
    }
    if (notesProjectIdRef.current !== pid) {
      notesProjectIdRef.current = pid;
      setActiveNotes("");
      setActiveNotesVersion(undefined);
    }
    void client
      .getNotes(pid)
      .then((res) => {
        if (!cancelled && activeProjectIdRef.current === pid) {
          setActiveNotes(res.content);
          setActiveNotesVersion(res.notes_version);
        }
      })
      .catch(() => {
        if (!cancelled && activeProjectIdRef.current === pid) {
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
        if (!cancelled && activeProjectIdRef.current === pid) {
          setEscapeHatchStatus(res);
        }
      })
      .catch(() => {
        if (!cancelled && activeProjectIdRef.current === pid) {
          setEscapeHatchStatus(null);
        }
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
        if (!cancelled && activeProjectIdRef.current === pid) {
          setCacheSummary(res);
        }
      })
      .catch(() => {
        if (!cancelled && activeProjectIdRef.current === pid) {
          setCacheSummary(null);
        }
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

  // Recover persisted render job status on page refresh or when tracked job differs from loaded project snapshot
  useEffect(() => {
    const pid = activeProject?.project_id;
    if (!pid || !client.getRenderStatus) return;
    const hadPreExisting =
      preExistingRenderJobIdsRef.current?.has(pid) ?? false;
    const tracked = loadTrackedProjectJobs(tabId, pid, storage);
    const loadedJobId = activeProject?.render_state?.job_id ?? null;
    const needsRecovery =
      (hadPreExisting && !recoveredOnMountRef.current.has(pid)) ||
      (Boolean(tracked.renderJobId) && tracked.renderJobId !== loadedJobId);
    if (!needsRecovery) return;
    recoveredOnMountRef.current.add(pid);

    let cancelled = false;
    const seq = nextRenderSeq(pid);
    void client
      .getRenderStatus(pid)
      .then((job) => {
        if (!cancelled) {
          applyRenderJob(job, seq);
        }
      })
      .catch(() => {
        // Transient network error on recovery; visibility poller will retry
      });
    return () => {
      cancelled = true;
    };
  }, [
    activeProject?.project_id,
    activeProject?.render_state?.job_id,
    applyRenderJob,
    client,
    nextRenderSeq,
    storage,
    tabId,
  ]);

  // Visibility-aware polling for active full-render job of the active project
  const activeRenderActive = isRenderStateActive(activeProject?.render_state);
  useEffect(() => {
    const pid = activeProject?.project_id;
    if (!pid || !activeRenderActive || !client.getRenderStatus) {
      if (pid) {
        setRenderPollRetryingByProject((prev) =>
          prev[pid] ? { ...prev, [pid]: false } : prev,
        );
      }
      return;
    }

    let disposed = false;
    const stop = startVisibilityPoller({
      visibleIntervalMs: 1000,
      hiddenIntervalMs: 5000,
      onTick: async () => {
        const seq = nextRenderSeq(pid);
        const job = await client.getRenderStatus!(pid);
        if (!disposed) {
          applyRenderJob(job, seq);
        }
      },
      onError: () => {
        if (!disposed) {
          setRenderPollRetryingByProject((prev) => ({ ...prev, [pid]: true }));
        }
      },
      onSuccess: () => {
        if (!disposed) {
          setRenderPollRetryingByProject((prev) =>
            prev[pid] ? { ...prev, [pid]: false } : prev,
          );
        }
      },
    });
    return () => {
      disposed = true;
      stop();
    };
  }, [
    activeProject?.project_id,
    activeRenderActive,
    applyRenderJob,
    client,
    nextRenderSeq,
  ]);

  const handleCleanupCache = useCallback(
    async (
      projectId: string,
      input: ProjectCacheCleanupInput,
    ): Promise<void> => {
      if (!client.cleanupProjectCache) return;
      beginOp(projectId, "export");
      if (activeProjectIdRef.current === projectId) setError(null);
      try {
        const res = await client.cleanupProjectCache(projectId, input);
        if (activeProjectIdRef.current === projectId) {
          setCacheNotice(res.warning ?? res.message);
        }
        if (client.getProjectCacheSummary) {
          const nextSummary = await client.getProjectCacheSummary(projectId);
          if (activeProjectIdRef.current === projectId) {
            setCacheSummary(nextSummary);
          }
        }
      } catch (err) {
        if (activeProjectIdRef.current === projectId) {
          setError(errorMessage(err));
        }
      } finally {
        endOp(projectId, "export");
      }
    },
    [beginOp, client, endOp],
  );

  const handleRefreshEscapeHatch = useCallback(
    async (projectId: string): Promise<void> => {
      if (!client.getEscapeHatchStatus) return;
      beginOp(projectId, "export");
      if (activeProjectIdRef.current === projectId) setError(null);
      try {
        const res = await client.getEscapeHatchStatus(projectId);
        if (activeProjectIdRef.current === projectId) {
          setEscapeHatchStatus(res);
          setEscapeHatchNotice(res.message);
        }
      } catch (err) {
        if (activeProjectIdRef.current === projectId) {
          setError(errorMessage(err));
        }
      } finally {
        endOp(projectId, "export");
      }
    },
    [beginOp, client, endOp],
  );

  const handleExportEscapeHatch = useCallback(
    async (projectId: string): Promise<void> => {
      if (!client.exportEscapeHatchScene) return;
      beginOp(projectId, "export");
      if (activeProjectIdRef.current === projectId) setError(null);
      try {
        const res = await client.exportEscapeHatchScene(projectId);
        if (activeProjectIdRef.current === projectId) {
          setEscapeHatchStatus(res);
          setEscapeHatchNotice(res.message);
        }
      } catch (err) {
        if (activeProjectIdRef.current === projectId) {
          setError(errorMessage(err));
        }
      } finally {
        endOp(projectId, "export");
      }
    },
    [beginOp, client, endOp],
  );

  const handleOpenEscapeHatch = useCallback(
    async (projectId: string): Promise<void> => {
      if (!client.openEscapeHatchScene) return;
      beginOp(projectId, "export");
      if (activeProjectIdRef.current === projectId) setError(null);
      try {
        const res = await client.openEscapeHatchScene(projectId);
        if (activeProjectIdRef.current === projectId) {
          setEscapeHatchNotice(res.message);
        }
      } catch (err) {
        if (activeProjectIdRef.current === projectId) {
          setError(errorMessage(err));
        }
      } finally {
        endOp(projectId, "export");
      }
    },
    [beginOp, client, endOp],
  );

  const handleReassembleEscapeHatch = useCallback(
    async (projectId: string): Promise<void> => {
      if (!client.reassembleEscapeHatchScene) return;
      beginOp(projectId, "export");
      if (activeProjectIdRef.current === projectId) setError(null);
      try {
        const res = await client.reassembleEscapeHatchScene(projectId, true);
        if (activeProjectIdRef.current === projectId) {
          setEscapeHatchStatus(res);
          setEscapeHatchNotice(res.message);
        }
      } catch (err) {
        if (activeProjectIdRef.current === projectId) {
          setError(errorMessage(err));
        }
      } finally {
        endOp(projectId, "export");
      }
    },
    [beginOp, client, endOp],
  );

  const runScopedProjectMutation = useCallback(
    async (
      projectId: string,
      channel: OperationChannel,
      task: () => Promise<SongProject>,
    ): Promise<boolean> => {
      beginOp(projectId, channel);
      if (activeProjectIdRef.current === projectId) setError(null);
      try {
        const updated = mergeLoadedProjectRenderState(await task());
        if (activeProjectIdRef.current === projectId) {
          setActiveProject(updated);
        }
        setProjects((prev) =>
          prev.map((item) =>
            item.project_id === updated.project_id ? updated : item,
          ),
        );
        await refreshProjects().catch(() => undefined);
        return true;
      } catch (err) {
        if (activeProjectIdRef.current === projectId) {
          setError(errorMessage(err));
        }
        return false;
      } finally {
        endOp(projectId, channel);
      }
    },
    [beginOp, endOp, mergeLoadedProjectRenderState, refreshProjects],
  );

  const executeSelectProject = useCallback(
    async (projectId: string) => {
      const seq = ++selectSeqRef.current;
      setError(null);
      try {
        const loaded = mergeLoadedProjectRenderState(
          await client.getProject(projectId),
        );
        if (seq !== selectSeqRef.current) return;
        setActiveNotes("");
        setActiveNotesVersion(undefined);
        setActiveProject(loaded);
        setProjectConflict(null);
        setNotesConflict(null);
        setIsCreating(false);
        saveActiveProjectId(tabId, loaded.project_id, storage);
        setProjects((prev) =>
          prev.map((item) =>
            item.project_id === loaded.project_id ? loaded : item,
          ),
        );
        const trackedOnSwitch = loadTrackedProjectJobs(
          tabId,
          loaded.project_id,
          storage,
        );
        if (
          client.getRenderStatus &&
          (trackedOnSwitch.renderJobId ||
            isRenderStateActive(loaded.render_state))
        ) {
          const rSeq = nextRenderSeq(loaded.project_id);
          void client
            .getRenderStatus(loaded.project_id)
            .then((job) => {
              applyRenderJob(job, rSeq);
            })
            .catch(() => undefined);
        }
      } catch (err) {
        if (seq === selectSeqRef.current) {
          setError(errorMessage(err));
        }
      }
    },
    [client, mergeLoadedProjectRenderState, storage, tabId],
  );

  const executeSelectNew = useCallback(() => {
    selectSeqRef.current += 1;
    setError(null);
    setProjectConflict(null);
    setNotesConflict(null);
    setActiveNotes("");
    setActiveNotesVersion(undefined);
    setIsCreating(true);
    saveActiveProjectId(tabId, null, storage);
  }, [storage, tabId]);

  const requestSelectProject = useCallback(
    (projectId: string) => {
      if (!isCreating && activeProject?.project_id === projectId) {
        return;
      }
      if (
        !isCreating &&
        activeProject &&
        workspaceHandleRef.current?.isDirty()
      ) {
        const targetProj = projects.find((p) => p.project_id === projectId);
        setPendingSwitchTarget({
          type: "project",
          projectId,
          label: targetProj ? displayProjectLabel(targetProj) : projectId,
        });
        return;
      }
      setPendingSwitchTarget(null);
      void executeSelectProject(projectId);
    },
    [activeProject, executeSelectProject, isCreating, projects],
  );

  const requestSelectNew = useCallback(() => {
    if (isCreating) return;
    if (activeProject && workspaceHandleRef.current?.isDirty()) {
      setPendingSwitchTarget({
        type: "new",
        label: "新建曲目工程",
      });
      return;
    }
    setPendingSwitchTarget(null);
    executeSelectNew();
  }, [activeProject, executeSelectNew, isCreating]);

  const handleSaveAndSwitch = useCallback(async () => {
    const target = pendingSwitchTarget;
    if (!target) return;
    const handle = workspaceHandleRef.current;
    const ok = handle ? await handle.saveAllDirty() : true;
    setPendingSwitchTarget(null);
    if (!ok) {
      // Save failed or hit 409 conflict: stay on current project with draft intact
      return;
    }
    if (target.type === "project") {
      await executeSelectProject(target.projectId);
    } else {
      executeSelectNew();
    }
  }, [executeSelectNew, executeSelectProject, pendingSwitchTarget]);

  const handleStashAndSwitch = useCallback(() => {
    const target = pendingSwitchTarget;
    if (!target) return;
    workspaceHandleRef.current?.flushDraft();
    setPendingSwitchTarget(null);
    if (target.type === "project") {
      void executeSelectProject(target.projectId);
    } else {
      executeSelectNew();
    }
  }, [executeSelectNew, executeSelectProject, pendingSwitchTarget]);

  const handleLoadMore = useCallback(async () => {
    setLoadingMore(true);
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
      setLoadingMore(false);
    }
  }, [client, projects.length]);

  const handleCreateAndUpload = useCallback(
    async (input: {
      name?: string;
      audio: File;
      cover?: File | null;
      background?: File | null;
    }) => {
      const opSeq = selectSeqRef.current;
      setCreatingBusy(true);
      setError(null);
      let created: SongProject | null = null;
      try {
        created = await client.createProject({ name: input.name });
        const analyzed = mergeLoadedProjectRenderState(
          await client.uploadAssets(created.project_id, {
            audio: input.audio,
            cover: input.cover,
            background: input.background,
            autoAnalyze: true,
          }),
        );
        if (selectSeqRef.current !== opSeq) {
          await refreshProjects().catch(() => undefined);
          return;
        }
        setActiveNotes("");
        setActiveNotesVersion(undefined);
        setActiveProject(analyzed);
        setIsCreating(false);
        saveActiveProjectId(tabId, analyzed.project_id, storage);
        await refreshProjects();
      } catch (err) {
        if (selectSeqRef.current === opSeq) {
          setError(errorMessage(err));
        }
        if (created) {
          try {
            const latest = mergeLoadedProjectRenderState(
              await client.getProject(created.project_id),
            );
            if (selectSeqRef.current !== opSeq) {
              if (!latest.assets.audio_relpath) {
                await client
                  .deleteProject(created.project_id)
                  .catch(() => undefined);
              }
              await refreshProjects().catch(() => undefined);
              return;
            }
            if (latest.assets.audio_relpath) {
              setActiveNotes("");
              setActiveNotesVersion(undefined);
              setActiveProject(latest);
              setIsCreating(false);
              saveActiveProjectId(tabId, latest.project_id, storage);
            } else {
              await client.deleteProject(created.project_id);
            }
            await refreshProjects();
          } catch {
            // keep original upload/analysis error visible
          }
        }
      } finally {
        setCreatingBusy(false);
      }
    },
    [client, mergeLoadedProjectRenderState, refreshProjects, storage, tabId],
  );

  const handleUploadAssets = useCallback(
    (projectId: string, input: UploadAssetsInput) =>
      runScopedProjectMutation(projectId, "upload", () =>
        client.uploadAssets(projectId, input),
      ),
    [client, runScopedProjectMutation],
  );

  const handleUpdateProject = useCallback(
    (
      projectId: string,
      patch: UpdateProjectPatch,
    ): Promise<SongProject | null> =>
      writeQueueRef.current.enqueue(projectId, async () => {
        beginOp(projectId, "save");
        if (activeProjectIdRef.current === projectId) setError(null);
        try {
          let resolvedExpected = patch.expected_edit_version;
          const bumpMap = selfVersionBumpsRef.current.get(projectId);
          while (
            resolvedExpected !== undefined &&
            bumpMap?.has(resolvedExpected)
          ) {
            resolvedExpected = bumpMap.get(resolvedExpected);
          }
          const versionedPatch: UpdateProjectPatch =
            resolvedExpected !== undefined
              ? { ...patch, expected_edit_version: resolvedExpected }
              : patch;
          const updated = mergeLoadedProjectRenderState(
            await client.updateProject(projectId, versionedPatch),
          );
          if (
            resolvedExpected !== undefined &&
            updated.edit_version !== undefined &&
            updated.edit_version !== resolvedExpected
          ) {
            let map = selfVersionBumpsRef.current.get(projectId);
            if (!map) {
              map = new Map();
              selfVersionBumpsRef.current.set(projectId, map);
            }
            map.set(resolvedExpected, updated.edit_version);
          }
          if (activeProjectIdRef.current === projectId) {
            setProjectConflict(null);
            setActiveProject(updated);
          }
          setProjects((prev) =>
            prev.map((item) =>
              item.project_id === updated.project_id ? updated : item,
            ),
          );
          await refreshProjects().catch(() => undefined);
          return updated;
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
            return null;
          }
          if (activeProjectIdRef.current === projectId) {
            setError(errorMessage(err));
          }
          return null;
        } finally {
          endOp(projectId, "save");
        }
      }),
    [beginOp, client, endOp, mergeLoadedProjectRenderState, refreshProjects],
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
      runScopedProjectMutation(projectId, "upload", () =>
        client.analyzeProject(projectId),
      ),
    [client, runScopedProjectMutation],
  );

  const handleRenderFramePreview = useCallback(
    async (
      projectId: string,
      input: FramePreviewInput,
    ): Promise<PreviewArtifactResponse | null> => {
      if (!client.renderFramePreview) return null;
      beginOp(projectId, "preview");
      if (activeProjectIdRef.current === projectId) setError(null);
      try {
        return await client.renderFramePreview(projectId, input);
      } catch (err) {
        if (activeProjectIdRef.current === projectId) {
          setError(errorMessage(err));
        }
        return null;
      } finally {
        endOp(projectId, "preview");
      }
    },
    [beginOp, client, endOp],
  );

  const handleRenderClipPreview = useCallback(
    async (
      projectId: string,
      input: ClipPreviewInput,
    ): Promise<PreviewArtifactResponse | null> => {
      if (!client.renderClipPreview) return null;
      beginOp(projectId, "preview");
      if (activeProjectIdRef.current === projectId) setError(null);
      try {
        return await client.renderClipPreview(projectId, input);
      } catch (err) {
        if (activeProjectIdRef.current === projectId) {
          setError(errorMessage(err));
        }
        return null;
      } finally {
        endOp(projectId, "preview");
      }
    },
    [beginOp, client, endOp],
  );

  const handleSubmitFramePreviewJob = useCallback(
    async (
      projectId: string,
      input: FramePreviewInput,
    ): Promise<PreviewJobResponse | null> => {
      if (!client.submitFramePreviewJob) return null;
      beginOp(projectId, "preview");
      if (activeProjectIdRef.current === projectId) setError(null);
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
        if (isTransientNetworkError(err) && client.listPreviewJobs) {
          try {
            const existing = await client.listPreviewJobs(projectId, true);
            const activeFrame = existing.items.find((j) => j.kind === "frame");
            if (activeFrame) return activeFrame;
          } catch {
            // Still offline; fall through to scoped error message
          }
        }
        if (activeProjectIdRef.current === projectId) {
          setError(errorMessage(err));
        }
        return null;
      } finally {
        endOp(projectId, "preview");
      }
    },
    [beginOp, client, endOp],
  );

  const handleSubmitClipPreviewJob = useCallback(
    async (
      projectId: string,
      input: ClipPreviewInput,
    ): Promise<PreviewJobResponse | null> => {
      if (!client.submitClipPreviewJob) return null;
      beginOp(projectId, "preview");
      if (activeProjectIdRef.current === projectId) setError(null);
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
        if (isTransientNetworkError(err) && client.listPreviewJobs) {
          try {
            const existing = await client.listPreviewJobs(projectId, true);
            const activeClip = existing.items.find((j) => j.kind === "clip");
            if (activeClip) return activeClip;
          } catch {
            // Still offline; fall through to scoped error message
          }
        }
        if (activeProjectIdRef.current === projectId) {
          setError(errorMessage(err));
        }
        return null;
      } finally {
        endOp(projectId, "preview");
      }
    },
    [beginOp, client, endOp],
  );

  const handleGetPreviewJob = useCallback(
    async (
      projectId: string,
      jobId: string,
    ): Promise<PreviewJobResponse | null> => {
      if (!client.getPreviewJob) return null;
      return client.getPreviewJob(projectId, jobId);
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
      beginOp(projectId, "preview");
      if (activeProjectIdRef.current === projectId) setError(null);
      try {
        return await client.cancelPreviewJob(projectId, jobId);
      } catch (err) {
        if (activeProjectIdRef.current === projectId) {
          setError(errorMessage(err));
        }
        return null;
      } finally {
        endOp(projectId, "preview");
      }
    },
    [beginOp, client, endOp],
  );

  const previewController = usePreviewJobs({
    tabId,
    storage,
    projectId: activeProject?.project_id ?? "",
    currentEditVersion: activeProject?.edit_version,
    onRenderFramePreview: handleRenderFramePreview,
    onRenderClipPreview: handleRenderClipPreview,
    onSubmitFramePreviewJob: client.submitFramePreviewJob
      ? handleSubmitFramePreviewJob
      : undefined,
    onSubmitClipPreviewJob: client.submitClipPreviewJob
      ? handleSubmitClipPreviewJob
      : undefined,
    onGetPreviewJob: client.getPreviewJob ? handleGetPreviewJob : undefined,
    onListPreviewJobs: client.listPreviewJobs
      ? handleListPreviewJobs
      : undefined,
    onCancelPreviewJob: client.cancelPreviewJob
      ? handleCancelPreviewJob
      : undefined,
  });

  const handleKickstart = useCallback(
    async (projectId: string): Promise<boolean> => {
      if (!client.kickstartProject) return false;
      const ok = await runScopedProjectMutation(projectId, "ai", () =>
        client.kickstartProject!(projectId),
      );
      if (ok && client.getNotes) {
        try {
          const notes = await client.getNotes(projectId);
          if (activeProjectIdRef.current === projectId) {
            setActiveNotes(notes.content);
            setActiveNotesVersion(notes.notes_version);
            setNotesConflict(null);
          }
        } catch {
          // notes are optional
        }
      }
      return ok;
    },
    [client, runScopedProjectMutation],
  );

  const handleProposeKickstart = useCallback(
    async (projectId: string): Promise<AiKickstartProposalResponse | null> => {
      if (!client.proposeAiKickstart) return null;
      beginOp(projectId, "ai");
      if (activeProjectIdRef.current === projectId) setError(null);
      try {
        const res = await client.proposeAiKickstart(projectId);
        if (res.project_id !== projectId) {
          return null;
        }
        return activeProjectIdRef.current === projectId ? res : null;
      } catch (err) {
        if (activeProjectIdRef.current === projectId) {
          setError(errorMessage(err));
        }
        return null;
      } finally {
        endOp(projectId, "ai");
      }
    },
    [beginOp, client, endOp],
  );

  const handleApplyKickstart = useCallback(
    (
      projectId: string,
      input: AiKickstartApplyInput,
    ): Promise<AiKickstartApplyResponse | null> =>
      writeQueueRef.current.enqueue(projectId, async () => {
        if (!client.applyAiKickstart) return null;
        beginOp(projectId, "ai");
        if (activeProjectIdRef.current === projectId) setError(null);
        try {
          const res = await client.applyAiKickstart(projectId, input);
          if (res.project.project_id !== projectId) {
            return null;
          }
          const mergedProject = mergeLoadedProjectRenderState(res.project);
          if (activeProjectIdRef.current === projectId) {
            setActiveProject(mergedProject);
            if (res.notes) {
              setActiveNotes(res.notes.content);
              setActiveNotesVersion(res.notes.notes_version);
              setNotesConflict(null);
            }
          }
          setProjects((prev) =>
            prev.map((item) =>
              item.project_id === mergedProject.project_id
                ? mergedProject
                : item,
            ),
          );
          await refreshProjects().catch(() => undefined);
          return activeProjectIdRef.current === projectId ? res : null;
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
            return null;
          }
          if (activeProjectIdRef.current === projectId) {
            setError(errorMessage(err));
          }
          return null;
        } finally {
          endOp(projectId, "ai");
        }
      }),
    [beginOp, client, endOp, mergeLoadedProjectRenderState, refreshProjects],
  );

  const handleProposeTuneProject = useCallback(
    async (
      projectId: string,
      instruction: string,
    ): Promise<AiTuneProposalResponse | null> => {
      if (!client.proposeAiTune) return null;
      beginOp(projectId, "ai");
      if (activeProjectIdRef.current === projectId) setError(null);
      try {
        const res = await client.proposeAiTune(projectId, instruction);
        if (res.project_id !== projectId) {
          return null;
        }
        return activeProjectIdRef.current === projectId ? res : null;
      } catch (err) {
        if (activeProjectIdRef.current === projectId) {
          setError(errorMessage(err));
        }
        return null;
      } finally {
        endOp(projectId, "ai");
      }
    },
    [beginOp, client, endOp],
  );

  const handleApplyTuneProject = useCallback(
    (
      projectId: string,
      input: AiTuneApplyInput,
    ): Promise<AiTuneResponse | null> =>
      writeQueueRef.current.enqueue(projectId, async () => {
        if (!client.applyAiTune) return null;
        beginOp(projectId, "ai");
        if (activeProjectIdRef.current === projectId) setError(null);
        try {
          const res = await client.applyAiTune(projectId, input);
          if (res.project.project_id !== projectId) {
            return null;
          }
          if (res.applied) {
            const mergedProject = mergeLoadedProjectRenderState(res.project);
            if (activeProjectIdRef.current === projectId) {
              setActiveProject(mergedProject);
            }
            setProjects((prev) =>
              prev.map((item) =>
                item.project_id === mergedProject.project_id
                  ? mergedProject
                  : item,
              ),
            );
            await refreshProjects().catch(() => undefined);
          }
          return activeProjectIdRef.current === projectId ? res : null;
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
          if (activeProjectIdRef.current === projectId) {
            setError(errorMessage(err));
          }
          return null;
        } finally {
          endOp(projectId, "ai");
        }
      }),
    [beginOp, client, endOp, mergeLoadedProjectRenderState, refreshProjects],
  );

  const handleTuneProject = useCallback(
    (projectId: string, instruction: string): Promise<AiTuneResponse | null> =>
      writeQueueRef.current.enqueue(projectId, async () => {
        if (!client.tuneProject) return null;
        beginOp(projectId, "ai");
        if (activeProjectIdRef.current === projectId) setError(null);
        try {
          const res = await client.tuneProject(projectId, instruction);
          if (res.project.project_id !== projectId) {
            return null;
          }
          if (res.applied) {
            const mergedProject = mergeLoadedProjectRenderState(res.project);
            if (activeProjectIdRef.current === projectId) {
              setActiveProject(mergedProject);
            }
            setProjects((prev) =>
              prev.map((item) =>
                item.project_id === mergedProject.project_id
                  ? mergedProject
                  : item,
              ),
            );
            await refreshProjects().catch(() => undefined);
          }
          return activeProjectIdRef.current === projectId ? res : null;
        } catch (err) {
          if (activeProjectIdRef.current === projectId) {
            setError(errorMessage(err));
          }
          return null;
        } finally {
          endOp(projectId, "ai");
        }
      }),
    [beginOp, client, endOp, mergeLoadedProjectRenderState, refreshProjects],
  );

  const handleUndoAiTune = useCallback(
    (projectId: string): Promise<AiTuneUndoResponse | null> =>
      writeQueueRef.current.enqueue(projectId, async () => {
        if (!client.undoAiTune) return null;
        beginOp(projectId, "ai");
        if (activeProjectIdRef.current === projectId) setError(null);
        try {
          const res = await client.undoAiTune(projectId);
          if (res.project.project_id !== projectId) {
            return null;
          }
          const shouldSyncProject =
            res.reverted || res.status === "nothing_to_undo";
          if (shouldSyncProject) {
            const mergedProject = mergeLoadedProjectRenderState(res.project);
            if (activeProjectIdRef.current === projectId) {
              setActiveProject(mergedProject);
            }
            setProjects((prev) =>
              prev.map((item) =>
                item.project_id === mergedProject.project_id
                  ? mergedProject
                  : item,
              ),
            );
            if (res.reverted) {
              await refreshProjects().catch(() => undefined);
            }
          }
          return activeProjectIdRef.current === projectId ? res : null;
        } catch (err) {
          if (activeProjectIdRef.current === projectId) {
            setError(errorMessage(err));
          }
          return null;
        } finally {
          endOp(projectId, "ai");
        }
      }),
    [beginOp, client, endOp, mergeLoadedProjectRenderState, refreshProjects],
  );

  const handleSaveNotes = useCallback(
    (
      projectId: string,
      content: string,
      expectedNotesVersionOverride?: number,
    ): Promise<boolean> =>
      writeQueueRef.current.enqueue(projectId, async () => {
        if (!client.saveNotes) return false;
        const expectedVersion =
          expectedNotesVersionOverride ?? activeNotesVersion;
        beginOp(projectId, "save");
        if (activeProjectIdRef.current === projectId) setError(null);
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
          endOp(projectId, "save");
        }
      }),
    [activeNotesVersion, beginOp, client, endOp],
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
      setLlmBusy(true);
      setError(null);
      try {
        const updated = await client.updateLlmConfig(patch);
        setLlmConfig(updated);
        return updated;
      } catch (err) {
        setError(errorMessage(err));
        return null;
      } finally {
        setLlmBusy(false);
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

  const handleStartFullRender = useCallback(
    async (projectId: string, input: FullRenderInput): Promise<void> => {
      if (!client.startFullRender) return;
      if (inFlightRenderStartRef.current.has(projectId)) return;
      inFlightRenderStartRef.current.add(projectId);
      beginOp(projectId, "export");
      if (activeProjectIdRef.current === projectId) setError(null);
      const seq = nextRenderSeq(projectId);
      try {
        const job = await client.startFullRender(projectId, input);
        applyRenderJob(job, seq);
      } catch (err) {
        if (isTransientNetworkError(err) && client.getRenderStatus) {
          try {
            const recovered = await client.getRenderStatus(projectId);
            if (isRenderStateActive(recovered.render_state)) {
              applyRenderJob(recovered, seq);
              return;
            }
          } catch {
            // Still unreachable; surface transient error
          }
        }
        if (activeProjectIdRef.current === projectId) {
          setError(errorMessage(err));
        }
      } finally {
        inFlightRenderStartRef.current.delete(projectId);
        endOp(projectId, "export");
      }
    },
    [applyRenderJob, beginOp, client, endOp, nextRenderSeq],
  );

  const handleCancelFullRender = useCallback(
    async (projectId: string, jobId?: string | null): Promise<void> => {
      if (!client.cancelFullRender) return;
      beginOp(projectId, "export");
      if (activeProjectIdRef.current === projectId) setError(null);
      const seq = nextRenderSeq(projectId);
      try {
        const job =
          jobId !== undefined && jobId !== null
            ? await client.cancelFullRender(projectId, jobId)
            : await client.cancelFullRender(projectId);
        applyRenderJob(job, seq);
      } catch (err) {
        if (activeProjectIdRef.current === projectId) {
          setError(errorMessage(err));
        }
      } finally {
        endOp(projectId, "export");
      }
    },
    [applyRenderJob, beginOp, client, endOp, nextRenderSeq],
  );

  const handleRerunStep = useCallback(
    async (
      projectId: string,
      step: RerunStepName,
      input?: StepRerunInput,
    ): Promise<void> => {
      if (!client.rerunStep) return;
      const channel: OperationChannel =
        step === "analyze"
          ? "upload"
          : step === "ai_kickstart"
            ? "ai"
            : step === "preview"
              ? "preview"
              : "export";
      beginOp(projectId, channel);
      if (activeProjectIdRef.current === projectId) setError(null);
      const seq = nextRenderSeq(projectId);
      try {
        const res = await client.rerunStep(projectId, step, input);
        if (res.project && activeProjectIdRef.current === projectId) {
          setActiveProject(mergeLoadedProjectRenderState(res.project));
        }
        if (res.render_job) {
          applyRenderJob(res.render_job, seq);
        }
      } catch (err) {
        if (activeProjectIdRef.current === projectId) {
          setError(errorMessage(err));
        }
      } finally {
        endOp(projectId, channel);
      }
    },
    [
      applyRenderJob,
      beginOp,
      client,
      endOp,
      mergeLoadedProjectRenderState,
      nextRenderSeq,
    ],
  );

  const handleDeleteProject = useCallback(
    async (projectId: string): Promise<boolean> => {
      const opSeq = selectSeqRef.current;
      const wasActive = activeProjectIdRef.current === projectId;
      beginOp(projectId, "delete");
      if (activeProjectIdRef.current === projectId) setError(null);
      try {
        await client.deleteProject(projectId);
        clearProjectDraft(tabId, projectId, storage);
        clearTrackedProjectJobs(tabId, projectId, storage);
        handleDraftDirtyChange(projectId, false);
        const remaining = await refreshProjects();
        if (
          opSeq === selectSeqRef.current &&
          wasActive &&
          activeProjectIdRef.current === projectId
        ) {
          setActiveNotes("");
          setActiveNotesVersion(undefined);
          if (remaining.length > 0) {
            setActiveProject(remaining[0]);
            setIsCreating(false);
            saveActiveProjectId(tabId, remaining[0].project_id, storage);
          } else {
            setActiveProject(null);
            setIsCreating(true);
            saveActiveProjectId(tabId, null, storage);
          }
        }
        return true;
      } catch (err) {
        if (activeProjectIdRef.current === projectId) {
          setError(errorMessage(err));
        }
        return false;
      } finally {
        endOp(projectId, "delete");
      }
    },
    [
      beginOp,
      client,
      endOp,
      handleDraftDirtyChange,
      refreshProjects,
      storage,
      tabId,
    ],
  );

  const activeBusy = getProjectBusyState(
    activityCounts,
    activeProject?.project_id,
  );

  return (
    <div className="workbench-shell">
      <ProjectSidebar
        projects={projects}
        totalCount={totalProjects}
        activeProjectId={activeProject?.project_id ?? null}
        draftProjectIds={draftProjectIds}
        isCreating={isCreating}
        loadingList={loadingList}
        loadingMore={loadingMore}
        onSelectNew={requestSelectNew}
        onSelectProject={requestSelectProject}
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
            busy={llmBusy}
            onSave={handleSaveLlmConfig}
            onTest={handleTestLlmConnection}
            onClose={() => setShowLlmSettings(false)}
          />
        )}

        {pendingSwitchTarget && activeProject && (
          <UnsavedSwitchDialog
            currentProjectLabel={displayProjectLabel(activeProject)}
            target={pendingSwitchTarget}
            saving={activeBusy.save}
            onSaveAndSwitch={() => void handleSaveAndSwitch()}
            onStashAndSwitch={handleStashAndSwitch}
            onStay={() => setPendingSwitchTarget(null)}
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
            busy={creatingBusy}
            onCreateAndUpload={handleCreateAndUpload}
          />
        ) : (
          <ProjectWorkspace
            key={activeProject.project_id}
            tabId={tabId}
            storage={storage}
            project={activeProject}
            templates={templates}
            projectBusy={activeBusy}
            previewView={previewController.view}
            renderPollRetrying={Boolean(
              renderPollRetryingByProject[activeProject.project_id],
            )}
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
            workspaceHandleRef={workspaceHandleRef}
            onDraftDirtyChange={handleDraftDirtyChange}
            onDetectedStaleDraft={(conflict) => {
              if (activeProjectIdRef.current === conflict.projectId) {
                setProjectConflict(conflict);
              }
            }}
            onDetectedStaleNotes={(conflict) => {
              if (activeProjectIdRef.current === conflict.projectId) {
                setNotesConflict(conflict);
              }
            }}
            onDiscardDraft={(pid) => {
              if (projectConflict?.projectId === pid) setProjectConflict(null);
              if (notesConflict?.projectId === pid) setNotesConflict(null);
            }}
            onUploadAssets={handleUploadAssets}
            onUpdateProject={handleUpdateProject}
            onAdoptLatestProject={handleAdoptLatestProject}
            onReanalyze={handleReanalyze}
            onKickstart={client.kickstartProject ? handleKickstart : undefined}
            onProposeKickstart={
              client.proposeAiKickstart ? handleProposeKickstart : undefined
            }
            onApplyKickstart={
              client.applyAiKickstart ? handleApplyKickstart : undefined
            }
            onTuneProject={client.tuneProject ? handleTuneProject : undefined}
            onProposeTune={
              client.proposeAiTune ? handleProposeTuneProject : undefined
            }
            onApplyTune={
              client.applyAiTune ? handleApplyTuneProject : undefined
            }
            onUndoAiTune={client.undoAiTune ? handleUndoAiTune : undefined}
            onOpenLlmSettings={
              client.updateLlmConfig
                ? () => setShowLlmSettings(true)
                : undefined
            }
            onSaveNotes={client.saveNotes ? handleSaveNotes : undefined}
            onAdoptLatestNotes={handleAdoptLatestNotes}
            onDeleteProject={handleDeleteProject}
            onSubmitFramePreview={previewController.submitFrame}
            onSubmitClipPreview={previewController.submitClip}
            onCancelPreviewJob={
              client.cancelPreviewJob ? previewController.cancelJob : undefined
            }
            canForceRefreshPreview={Boolean(
              client.submitFramePreviewJob || client.submitClipPreviewJob,
            )}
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
