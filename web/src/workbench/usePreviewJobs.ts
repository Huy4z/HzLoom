import { useCallback, useEffect, useRef, useState } from "react";

import {
  isHttpNotFoundError,
  type ClipPreviewInput,
  type FramePreviewInput,
  type PreviewArtifactResponse,
  type PreviewJobListResponse,
  type PreviewJobResponse,
} from "../api/projects";
import { loadTrackedProjectJobs, saveTrackedProjectJobs } from "./draftStore";
import {
  createPreviewReconcilerState,
  isPreviewJobActive,
  reconcilePreviewJobState,
  shouldApplyPreviewArtifact,
  type PreviewReconcilerState,
} from "./taskReconciler";
import { startVisibilityPoller } from "./visibilityPoller";

export interface ProjectPreviewView {
  frameJob: PreviewJobResponse | null;
  clipJob: PreviewJobResponse | null;
  frameArtifact: PreviewArtifactResponse | null;
  clipArtifact: PreviewArtifactResponse | null;
  frameArtifactVersion: number | null;
  clipArtifactVersion: number | null;
  staleNotice: string | null;
  renderingKind: "frame" | "clip" | null;
  retryingPoll: boolean;
}

const EMPTY_PREVIEW_VIEW: ProjectPreviewView = {
  frameJob: null,
  clipJob: null,
  frameArtifact: null,
  clipArtifact: null,
  frameArtifactVersion: null,
  clipArtifactVersion: null,
  staleNotice: null,
  renderingKind: null,
  retryingPoll: false,
};

interface UsePreviewJobsOptions {
  tabId: string;
  storage?: Storage | null;
  projectId: string;
  currentEditVersion?: number;
  onRenderFramePreview: (
    projectId: string,
    input: FramePreviewInput,
  ) => Promise<PreviewArtifactResponse | null>;
  onRenderClipPreview: (
    projectId: string,
    input: ClipPreviewInput,
  ) => Promise<PreviewArtifactResponse | null>;
  onSubmitFramePreviewJob?: (
    projectId: string,
    input: FramePreviewInput,
  ) => Promise<PreviewJobResponse | null>;
  onSubmitClipPreviewJob?: (
    projectId: string,
    input: ClipPreviewInput,
  ) => Promise<PreviewJobResponse | null>;
  onGetPreviewJob?: (
    projectId: string,
    jobId: string,
  ) => Promise<PreviewJobResponse | null>;
  onListPreviewJobs?: (
    projectId: string,
    activeOnly?: boolean,
  ) => Promise<PreviewJobListResponse | null>;
  onCancelPreviewJob?: (
    projectId: string,
    jobId: string,
  ) => Promise<PreviewJobResponse | null>;
  visiblePollIntervalMs?: number;
  hiddenPollIntervalMs?: number;
}

export function isTransientNetworkError(err: unknown): boolean {
  if (err instanceof TypeError) return true;
  if (err instanceof Error) {
    const msg = err.message.toLowerCase();
    return (
      msg.includes("failed to fetch") ||
      msg.includes("network") ||
      msg.includes("offline") ||
      msg.includes("timeout") ||
      msg.includes("aborted")
    );
  }
  return false;
}

export function usePreviewJobs({
  tabId,
  storage,
  projectId,
  currentEditVersion,
  onRenderFramePreview,
  onRenderClipPreview,
  onSubmitFramePreviewJob,
  onSubmitClipPreviewJob,
  onGetPreviewJob,
  onListPreviewJobs,
  onCancelPreviewJob,
  visiblePollIntervalMs = 900,
  hiddenPollIntervalMs = 5000,
}: UsePreviewJobsOptions) {
  const [byProject, setByProject] = useState<
    Record<string, ProjectPreviewView>
  >({});
  const [onlineRecoveryTick, setOnlineRecoveryTick] = useState(0);

  const editVersionsByProjectRef = useRef<Map<string, number | undefined>>(
    new Map(),
  );
  useEffect(() => {
    editVersionsByProjectRef.current.set(projectId, currentEditVersion);
  }, [currentEditVersion, projectId]);

  useEffect(() => {
    if (typeof window === "undefined") return;
    const handleOnline = () => {
      setOnlineRecoveryTick((prev) => prev + 1);
    };
    window.addEventListener("online", handleOnline);
    return () => {
      window.removeEventListener("online", handleOnline);
    };
  }, []);

  const reconcilersRef = useRef<
    Map<string, { frame: PreviewReconcilerState; clip: PreviewReconcilerState }>
  >(new Map());
  const seqRef = useRef<Map<string, number>>(new Map());
  const inFlightSubmitRef = useRef<Set<string>>(new Set());

  const nextSeq = useCallback((pid: string, kind: "frame" | "clip"): number => {
    const key = `${pid}:${kind}`;
    const next = (seqRef.current.get(key) ?? 0) + 1;
    seqRef.current.set(key, next);
    return next;
  }, []);

  const getReconcilerPair = useCallback((pid: string) => {
    let pair = reconcilersRef.current.get(pid);
    if (!pair) {
      pair = {
        frame: createPreviewReconcilerState(),
        clip: createPreviewReconcilerState(),
      };
      reconcilersRef.current.set(pid, pair);
    }
    return pair;
  }, []);

  const persistJobSlot = useCallback(
    (pid: string, kind: "frame" | "clip", jobId: string | null) => {
      const existing = loadTrackedProjectJobs(tabId, pid, storage);
      saveTrackedProjectJobs(
        tabId,
        pid,
        {
          ...existing,
          ...(kind === "frame" ? { frameJobId: jobId } : { clipJobId: jobId }),
        },
        storage,
      );
    },
    [storage, tabId],
  );

  const applyJobUpdate = useCallback(
    (
      job: PreviewJobResponse,
      requestSeq?: number,
      targetEditVersionOverride?: number,
    ) => {
      const pid = job.project_id;
      const pair = getReconcilerPair(pid);
      const currentState = job.kind === "frame" ? pair.frame : pair.clip;
      const { accepted, nextState } = reconcilePreviewJobState(
        currentState,
        job,
        { requestSeq },
      );
      if (!accepted) {
        return;
      }
      if (job.kind === "frame") {
        pair.frame = nextState;
      } else {
        pair.clip = nextState;
      }

      persistJobSlot(
        pid,
        job.kind,
        isPreviewJobActive(job) ? job.job_id : null,
      );

      const savedEditVer =
        targetEditVersionOverride ?? editVersionsByProjectRef.current.get(pid);

      setByProject((prev) => {
        const cur = prev[pid] ?? EMPTY_PREVIEW_VIEW;
        const nextView: ProjectPreviewView = {
          ...cur,
          retryingPoll: false,
          ...(job.kind === "frame" ? { frameJob: job } : { clipJob: job }),
        };

        if (job.status === "completed" && job.artifact) {
          const curArtVer =
            job.kind === "frame"
              ? cur.frameArtifactVersion
              : cur.clipArtifactVersion;
          if (shouldApplyPreviewArtifact(job, savedEditVer, curArtVer)) {
            if (job.kind === "frame") {
              nextView.frameArtifact = job.artifact;
              nextView.frameArtifactVersion = job.source_edit_version;
            } else {
              nextView.clipArtifact = job.artifact;
              nextView.clipArtifactVersion = job.source_edit_version;
            }
            nextView.staleNotice = null;
          } else {
            nextView.staleNotice = `已忽略旧版本（v${job.source_edit_version}）的过期预览结果，当前预览保持不变。`;
          }
        }

        return { ...prev, [pid]: nextView };
      });
    },
    [getReconcilerPair, persistJobSlot],
  );

  const markJobGone = useCallback(
    (
      pid: string,
      kind: "frame" | "clip",
      jobId: string,
      requestSeq?: number,
    ) => {
      const pair = getReconcilerPair(pid);
      const currentJob = kind === "frame" ? pair.frame.job : pair.clip.job;
      if (currentJob && currentJob.job_id !== jobId) {
        // Tracked vanished job was superseded by a newer active job.
        persistJobSlot(pid, kind, null);
        return;
      }
      if (currentJob && !isPreviewJobActive(currentJob)) {
        // Never regress a terminal job view into a failed/gone state.
        persistJobSlot(pid, kind, null);
        return;
      }
      const sourceEditVersion =
        currentJob?.source_edit_version ??
        editVersionsByProjectRef.current.get(pid) ??
        0;
      const base: PreviewJobResponse = currentJob ?? {
        job_id: jobId,
        project_id: pid,
        kind,
        status: "failed",
        queue_position: null,
        ahead_count: 0,
        cache_key: "",
        cache_hit: false,
        coalesced: false,
        force: false,
        source_edit_version: sourceEditVersion,
        use_custom_scene: false,
        width: 0,
        height: 0,
        artifact: null,
        error: null,
        created_at: new Date().toISOString(),
      };
      const goneJob: PreviewJobResponse = {
        ...base,
        job_id: jobId,
        project_id: pid,
        kind,
        status: "failed",
        queue_position: null,
        ahead_count: 0,
        artifact: null,
        error:
          "预览任务已不存在（可能已过期或被清理），已停止轮询，可重新提交预览。",
        finished_at: base.finished_at ?? new Date().toISOString(),
      };
      applyJobUpdate(goneJob, requestSeq);
    },
    [applyJobUpdate, getReconcilerPair, persistJobSlot],
  );

  // Recover active or recently completed persisted preview jobs on mount / switch-back
  useEffect(() => {
    if (!projectId || (!onListPreviewJobs && !onGetPreviewJob)) return;
    let cancelled = false;
    const pid = projectId;
    const tracked = loadTrackedProjectJobs(tabId, pid, storage);

    async function recover() {
      const foundIds = new Set<string>();
      if (onListPreviewJobs) {
        const seqFrame = nextSeq(pid, "frame");
        const seqClip = nextSeq(pid, "clip");
        try {
          const res = await onListPreviewJobs(pid, true);
          if (cancelled) return;
          if (res) {
            const activeFrame =
              res.items.find((j) => j.kind === "frame") ?? null;
            const activeClip = res.items.find((j) => j.kind === "clip") ?? null;
            if (activeFrame) {
              foundIds.add(activeFrame.job_id);
              applyJobUpdate(activeFrame, seqFrame);
            }
            if (activeClip) {
              foundIds.add(activeClip.job_id);
              applyJobUpdate(activeClip, seqClip);
            }
          }
        } catch {
          // Offline/list failure: fall back to tracked job ids and retry on online.
        }
      }
      if (onGetPreviewJob) {
        const missingIds = [
          { kind: "frame" as const, id: tracked.frameJobId },
          { kind: "clip" as const, id: tracked.clipJobId },
        ].filter(
          (entry): entry is { kind: "frame" | "clip"; id: string } =>
            Boolean(entry.id) && !foundIds.has(entry.id!),
        );
        await Promise.all(
          missingIds.map(async ({ kind, id }) => {
            const seq = nextSeq(pid, kind);
            try {
              const recovered = await onGetPreviewJob(pid, id);
              if (cancelled) return;
              if (recovered) {
                applyJobUpdate(recovered, seq);
              } else {
                persistJobSlot(pid, kind, null);
              }
            } catch (err) {
              if (cancelled) return;
              if (isHttpNotFoundError(err)) {
                markJobGone(pid, kind, id, seq);
                return;
              }
              // Transient recovery error: keep tracked job id for next retry
            }
          }),
        );
      }
    }

    void recover();
    return () => {
      cancelled = true;
    };
  }, [
    applyJobUpdate,
    markJobGone,
    nextSeq,
    onGetPreviewJob,
    onListPreviewJobs,
    persistJobSlot,
    projectId,
    storage,
    tabId,
    onlineRecoveryTick,
  ]);

  const currentView = byProject[projectId] ?? EMPTY_PREVIEW_VIEW;
  const activeFrameJobId =
    currentView.frameJob &&
    currentView.frameJob.project_id === projectId &&
    isPreviewJobActive(currentView.frameJob)
      ? currentView.frameJob.job_id
      : null;
  const activeClipJobId =
    currentView.clipJob &&
    currentView.clipJob.project_id === projectId &&
    isPreviewJobActive(currentView.clipJob)
      ? currentView.clipJob.job_id
      : null;

  // Visibility-aware polling for active preview jobs of the active project
  useEffect(() => {
    if (!onGetPreviewJob) return;
    const targets: Array<{ kind: "frame" | "clip"; jobId: string }> = [];
    if (activeFrameJobId) {
      targets.push({ kind: "frame", jobId: activeFrameJobId });
    }
    if (activeClipJobId) {
      targets.push({ kind: "clip", jobId: activeClipJobId });
    }
    if (targets.length === 0) return;

    const pid = projectId;
    let disposed = false;

    const stop = startVisibilityPoller({
      visibleIntervalMs: visiblePollIntervalMs,
      hiddenIntervalMs: hiddenPollIntervalMs,
      onTick: async () => {
        let hadNetworkFailure = false;
        await Promise.all(
          targets.map(async ({ kind, jobId }) => {
            const seq = nextSeq(pid, kind);
            try {
              const updated = await onGetPreviewJob(pid, jobId);
              if (disposed) return;
              if (updated) {
                applyJobUpdate(updated, seq);
              } else {
                markJobGone(pid, kind, jobId, seq);
              }
            } catch (err) {
              if (disposed) return;
              if (isHttpNotFoundError(err)) {
                markJobGone(pid, kind, jobId, seq);
              } else {
                hadNetworkFailure = true;
              }
            }
          }),
        );
        if (hadNetworkFailure) {
          throw new Error("preview_poll_network_retry");
        }
      },
      onError: () => {
        if (disposed) return;
        setByProject((prev) => ({
          ...prev,
          [pid]: {
            ...(prev[pid] ?? EMPTY_PREVIEW_VIEW),
            retryingPoll: true,
          },
        }));
      },
      onSuccess: () => {
        if (disposed) return;
        setByProject((prev) => {
          const cur = prev[pid];
          if (!cur || !cur.retryingPoll) return prev;
          return { ...prev, [pid]: { ...cur, retryingPoll: false } };
        });
      },
    });

    return () => {
      disposed = true;
      stop();
    };
  }, [
    activeClipJobId,
    activeFrameJobId,
    applyJobUpdate,
    hiddenPollIntervalMs,
    markJobGone,
    nextSeq,
    onGetPreviewJob,
    projectId,
    visiblePollIntervalMs,
  ]);

  const submitFrame = useCallback(
    async (pid: string, payload: FramePreviewInput) => {
      const lockKey = `${pid}:frame`;
      if (inFlightSubmitRef.current.has(lockKey)) return;
      const pair = getReconcilerPair(pid);
      if (
        isPreviewJobActive(pair.frame.job) ||
        isPreviewJobActive(pair.clip.job)
      ) {
        return;
      }
      inFlightSubmitRef.current.add(lockKey);
      const seq = nextSeq(pid, "frame");
      try {
        if (onSubmitFramePreviewJob) {
          const job = await onSubmitFramePreviewJob(pid, payload);
          if (job) {
            applyJobUpdate(job, seq, payload.expected_edit_version);
          }
          return;
        }
        setByProject((prev) => ({
          ...prev,
          [pid]: {
            ...(prev[pid] ?? EMPTY_PREVIEW_VIEW),
            renderingKind: "frame",
          },
        }));
        const result = await onRenderFramePreview(pid, payload);
        const latestSeq = seqRef.current.get(lockKey) ?? seq;
        if (result && seq >= latestSeq) {
          const savedVer =
            payload.expected_edit_version ??
            editVersionsByProjectRef.current.get(pid);
          setByProject((prev) => {
            const cur = prev[pid] ?? EMPTY_PREVIEW_VIEW;
            if (
              savedVer !== undefined &&
              cur.frameArtifactVersion !== null &&
              savedVer < cur.frameArtifactVersion
            ) {
              return prev;
            }
            return {
              ...prev,
              [pid]: {
                ...cur,
                frameArtifact: result,
                frameArtifactVersion: savedVer ?? cur.frameArtifactVersion,
                staleNotice: null,
              },
            };
          });
        }
      } finally {
        inFlightSubmitRef.current.delete(lockKey);
        if (!onSubmitFramePreviewJob) {
          setByProject((prev) => {
            const cur = prev[pid];
            if (!cur || cur.renderingKind !== "frame") return prev;
            return { ...prev, [pid]: { ...cur, renderingKind: null } };
          });
        }
      }
    },
    [
      applyJobUpdate,
      getReconcilerPair,
      nextSeq,
      onRenderFramePreview,
      onSubmitFramePreviewJob,
    ],
  );

  const submitClip = useCallback(
    async (pid: string, payload: ClipPreviewInput) => {
      const lockKey = `${pid}:clip`;
      if (inFlightSubmitRef.current.has(lockKey)) return;
      const pair = getReconcilerPair(pid);
      if (
        isPreviewJobActive(pair.frame.job) ||
        isPreviewJobActive(pair.clip.job)
      ) {
        return;
      }
      inFlightSubmitRef.current.add(lockKey);
      const seq = nextSeq(pid, "clip");
      try {
        if (onSubmitClipPreviewJob) {
          const job = await onSubmitClipPreviewJob(pid, payload);
          if (job) {
            applyJobUpdate(job, seq, payload.expected_edit_version);
          }
          return;
        }
        setByProject((prev) => ({
          ...prev,
          [pid]: {
            ...(prev[pid] ?? EMPTY_PREVIEW_VIEW),
            renderingKind: "clip",
          },
        }));
        const result = await onRenderClipPreview(pid, payload);
        const latestSeq = seqRef.current.get(lockKey) ?? seq;
        if (result && seq >= latestSeq) {
          const savedVer =
            payload.expected_edit_version ??
            editVersionsByProjectRef.current.get(pid);
          setByProject((prev) => {
            const cur = prev[pid] ?? EMPTY_PREVIEW_VIEW;
            if (
              savedVer !== undefined &&
              cur.clipArtifactVersion !== null &&
              savedVer < cur.clipArtifactVersion
            ) {
              return prev;
            }
            return {
              ...prev,
              [pid]: {
                ...cur,
                clipArtifact: result,
                clipArtifactVersion: savedVer ?? cur.clipArtifactVersion,
                staleNotice: null,
              },
            };
          });
        }
      } finally {
        inFlightSubmitRef.current.delete(lockKey);
        if (!onSubmitClipPreviewJob) {
          setByProject((prev) => {
            const cur = prev[pid];
            if (!cur || cur.renderingKind !== "clip") return prev;
            return { ...prev, [pid]: { ...cur, renderingKind: null } };
          });
        }
      }
    },
    [
      applyJobUpdate,
      getReconcilerPair,
      nextSeq,
      onRenderClipPreview,
      onSubmitClipPreviewJob,
    ],
  );

  const cancelJob = useCallback(
    async (pid: string, job: PreviewJobResponse) => {
      if (!onCancelPreviewJob) return;
      const seq = nextSeq(pid, job.kind);
      const updated = await onCancelPreviewJob(pid, job.job_id);
      if (updated) {
        applyJobUpdate(updated, seq);
      }
    },
    [applyJobUpdate, nextSeq, onCancelPreviewJob],
  );

  return {
    view: currentView,
    submitFrame,
    submitClip,
    cancelJob,
  };
}
