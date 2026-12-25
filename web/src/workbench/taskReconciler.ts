import type {
  PreviewJobResponse,
  PreviewJobStatus,
  RenderJobPhase,
  RenderState,
} from "../api/projects";

const RENDER_ACTIVE_PHASES = new Set<RenderJobPhase>([
  "queued",
  "preparing",
  "rendering_frames",
  "encoding",
  "verifying",
  "cancelling",
]);

const RENDER_TERMINAL_PHASES = new Set<RenderJobPhase>([
  "completed",
  "cancelled",
  "failed",
  "interrupted",
  "needs_resubmit",
]);

const RENDER_PHASE_RANK: Record<RenderJobPhase, number> = {
  idle: 0,
  queued: 1,
  preparing: 2,
  rendering_frames: 3,
  encoding: 4,
  verifying: 5,
  cancelling: 6,
  completed: 7,
  cancelled: 7,
  failed: 7,
  interrupted: 7,
  needs_resubmit: 7,
};

const PREVIEW_ACTIVE_STATUSES = new Set<PreviewJobStatus>([
  "queued",
  "running",
  "cancelling",
]);

const PREVIEW_STATUS_RANK: Record<PreviewJobStatus, number> = {
  queued: 1,
  running: 2,
  cancelling: 3,
  completed: 4,
  failed: 4,
  cancelled: 4,
};

export interface RenderReconcilerState {
  renderState: RenderState | null;
  lastSeq: number;
  retiredJobIds: string[];
}

export interface PreviewReconcilerState {
  job: PreviewJobResponse | null;
  lastSeq: number;
  retiredJobIds: string[];
}

export interface ReconcileMeta {
  requestSeq?: number;
}

export function resolveRenderPhase(
  renderState: RenderState | null | undefined,
): RenderJobPhase {
  if (!renderState) return "idle";
  return renderState.phase ?? renderState.status;
}

export function isRenderPhaseActive(phase: RenderJobPhase): boolean {
  return RENDER_ACTIVE_PHASES.has(phase);
}

export function isRenderStateActive(
  renderState: RenderState | null | undefined,
): boolean {
  return isRenderPhaseActive(resolveRenderPhase(renderState));
}

export function isRenderPhaseTerminal(phase: RenderJobPhase): boolean {
  return RENDER_TERMINAL_PHASES.has(phase);
}

export function isPreviewJobActive(
  job: PreviewJobResponse | null | undefined,
): boolean {
  return Boolean(job && PREVIEW_ACTIVE_STATUSES.has(job.status));
}

export function createRenderReconcilerState(
  initial: RenderState | null = null,
): RenderReconcilerState {
  return {
    renderState: initial,
    lastSeq: 0,
    retiredJobIds: [],
  };
}

export function createPreviewReconcilerState(
  initial: PreviewJobResponse | null = null,
): PreviewReconcilerState {
  return {
    job: initial,
    lastSeq: 0,
    retiredJobIds: [],
  };
}

function appendRetired(retired: string[], jobId: string | null): string[] {
  if (!jobId || retired.includes(jobId)) return retired;
  return [...retired, jobId].slice(-20);
}

export function reconcileRenderState(
  state: RenderReconcilerState,
  incoming: RenderState,
  meta: ReconcileMeta = {},
): { accepted: boolean; nextState: RenderReconcilerState } {
  const incomingSeq = meta.requestSeq ?? state.lastSeq + 1;
  const current = state.renderState;

  if (incoming.job_id && state.retiredJobIds.includes(incoming.job_id)) {
    return { accepted: false, nextState: state };
  }

  if (!current) {
    return {
      accepted: true,
      nextState: {
        renderState: incoming,
        lastSeq: Math.max(state.lastSeq, incomingSeq),
        retiredJobIds: state.retiredJobIds,
      },
    };
  }

  const sameJob =
    incoming.job_id !== null &&
    current.job_id !== null &&
    incoming.job_id === current.job_id;

  if (!sameJob) {
    // Reject out-of-order response from an older request sequence when switching jobs
    if (meta.requestSeq !== undefined && incomingSeq < state.lastSeq) {
      return { accepted: false, nextState: state };
    }
    // Reject switching from an active or newer job back to an idle/empty job snapshot
    if (!incoming.job_id && current.job_id) {
      return { accepted: false, nextState: state };
    }
    return {
      accepted: true,
      nextState: {
        renderState: incoming,
        lastSeq: Math.max(state.lastSeq, incomingSeq),
        retiredJobIds: appendRetired(state.retiredJobIds, current.job_id),
      },
    };
  }

  if (meta.requestSeq !== undefined && incomingSeq < state.lastSeq) {
    return { accepted: false, nextState: state };
  }

  const currentPhase = resolveRenderPhase(current);
  const incomingPhase = resolveRenderPhase(incoming);
  const currentRank = RENDER_PHASE_RANK[currentPhase];
  const incomingRank = RENDER_PHASE_RANK[incomingPhase];

  if (
    isRenderPhaseTerminal(currentPhase) &&
    !isRenderPhaseTerminal(incomingPhase)
  ) {
    return { accepted: false, nextState: state };
  }
  if (incomingRank < currentRank) {
    return { accepted: false, nextState: state };
  }
  if (incomingRank === currentRank) {
    if (
      incomingPhase === "rendering_frames" &&
      (incoming.completed_frames < current.completed_frames ||
        incoming.progress_pct < current.progress_pct)
    ) {
      return { accepted: false, nextState: state };
    }
    if (
      incomingPhase === "queued" &&
      (incoming.queue_wait_sec ?? 0) < (current.queue_wait_sec ?? 0)
    ) {
      return { accepted: false, nextState: state };
    }
  }

  return {
    accepted: true,
    nextState: {
      renderState: incoming,
      lastSeq: Math.max(state.lastSeq, incomingSeq),
      retiredJobIds: state.retiredJobIds,
    },
  };
}

export function reconcilePreviewJobState(
  state: PreviewReconcilerState,
  incoming: PreviewJobResponse,
  meta: ReconcileMeta = {},
): { accepted: boolean; nextState: PreviewReconcilerState } {
  const incomingSeq = meta.requestSeq ?? state.lastSeq + 1;
  const current = state.job;

  if (state.retiredJobIds.includes(incoming.job_id)) {
    return { accepted: false, nextState: state };
  }

  if (!current) {
    return {
      accepted: true,
      nextState: {
        job: incoming,
        lastSeq: Math.max(state.lastSeq, incomingSeq),
        retiredJobIds: state.retiredJobIds,
      },
    };
  }

  const sameJob = current.job_id === incoming.job_id;
  if (!sameJob) {
    if (meta.requestSeq !== undefined && incomingSeq < state.lastSeq) {
      return { accepted: false, nextState: state };
    }
    // Never let an older job_id replace a newer job based on source_edit_version
    if (incoming.source_edit_version < current.source_edit_version) {
      return { accepted: false, nextState: state };
    }
    return {
      accepted: true,
      nextState: {
        job: incoming,
        lastSeq: Math.max(state.lastSeq, incomingSeq),
        retiredJobIds: appendRetired(state.retiredJobIds, current.job_id),
      },
    };
  }

  if (meta.requestSeq !== undefined && incomingSeq < state.lastSeq) {
    return { accepted: false, nextState: state };
  }

  const currentRank = PREVIEW_STATUS_RANK[current.status];
  const incomingRank = PREVIEW_STATUS_RANK[incoming.status];
  if (incomingRank < currentRank) {
    return { accepted: false, nextState: state };
  }

  return {
    accepted: true,
    nextState: {
      job: incoming,
      lastSeq: Math.max(state.lastSeq, incomingSeq),
      retiredJobIds: state.retiredJobIds,
    },
  };
}

export function shouldApplyPreviewArtifact(
  job: PreviewJobResponse,
  currentSavedEditVersion: number | undefined,
  currentArtifactEditVersion: number | null,
): boolean {
  if (job.status !== "completed") return false;
  if (
    currentSavedEditVersion !== undefined &&
    job.source_edit_version < currentSavedEditVersion
  ) {
    return false;
  }
  if (
    currentArtifactEditVersion !== null &&
    job.source_edit_version < currentArtifactEditVersion
  ) {
    return false;
  }
  return true;
}
