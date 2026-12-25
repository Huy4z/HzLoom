import type { VisualComponents } from "../api/projects";

const STORAGE_PREFIX = "hzloom:workbench:v1";

export interface TrackMetadataDraft {
  title: string;
  artist: string;
  genre: string;
}

export interface ProjectDraftRecord {
  projectId: string;
  baseEditVersion?: number;
  baseMetadata: TrackMetadataDraft;
  metadata: TrackMetadataDraft;
  metadataDirty: boolean;
  templateId: string;
  components: VisualComponents;
  componentsDirty: boolean;
  notes: string;
  notesDirty: boolean;
  baseNotesVersion?: number;
  updatedAt: string;
}

export interface TrackedProjectJobs {
  renderJobId: string | null;
  frameJobId: string | null;
  clipJobId: string | null;
}

const EMPTY_TRACKED_JOBS: TrackedProjectJobs = {
  renderJobId: null,
  frameJobId: null,
  clipJobId: null,
};

const activeTabSlots = new Set<string>();

export function acquireTabSlot(explicitTabId?: string): string {
  if (explicitTabId && explicitTabId.trim()) {
    activeTabSlots.add(explicitTabId);
    return explicitTabId;
  }
  let idx = 1;
  while (activeTabSlots.has(`tab-${idx}`)) {
    idx += 1;
  }
  const slot = `tab-${idx}`;
  activeTabSlots.add(slot);
  return slot;
}

export function retainTabSlot(tabId: string): void {
  activeTabSlots.add(tabId);
}

export function releaseTabSlot(tabId: string): void {
  activeTabSlots.delete(tabId);
}

function defaultStorage(): Storage | null {
  try {
    if (typeof window !== "undefined" && window.sessionStorage) {
      return window.sessionStorage;
    }
  } catch {
    return null;
  }
  return null;
}

function draftKey(tabId: string, projectId: string): string {
  return `${STORAGE_PREFIX}:${tabId}:draft:${projectId}`;
}

function draftKeyPrefix(tabId: string): string {
  return `${STORAGE_PREFIX}:${tabId}:draft:`;
}

function activeProjectKey(tabId: string): string {
  return `${STORAGE_PREFIX}:${tabId}:active_project`;
}

function trackedJobsKey(tabId: string, projectId: string): string {
  return `${STORAGE_PREFIX}:${tabId}:jobs:${projectId}`;
}

export function isDraftDirty(draft: ProjectDraftRecord | null): boolean {
  if (!draft) return false;
  return Boolean(
    draft.metadataDirty || draft.componentsDirty || draft.notesDirty,
  );
}

export function loadProjectDraft(
  tabId: string,
  projectId: string,
  storage: Storage | null = defaultStorage(),
): ProjectDraftRecord | null {
  if (!storage) return null;
  try {
    const raw = storage.getItem(draftKey(tabId, projectId));
    if (!raw) return null;
    const parsed = JSON.parse(raw) as Partial<ProjectDraftRecord>;
    if (!parsed || parsed.projectId !== projectId || !parsed.metadata) {
      return null;
    }
    return parsed as ProjectDraftRecord;
  } catch {
    return null;
  }
}

export function saveProjectDraft(
  tabId: string,
  projectId: string,
  draft: ProjectDraftRecord,
  storage: Storage | null = defaultStorage(),
): void {
  if (!storage) return;
  try {
    if (!isDraftDirty(draft)) {
      storage.removeItem(draftKey(tabId, projectId));
      return;
    }
    storage.setItem(draftKey(tabId, projectId), JSON.stringify(draft));
  } catch {
    // Ignore storage quota or privacy-mode failures; in-memory draft remains intact
  }
}

export function clearProjectDraft(
  tabId: string,
  projectId: string,
  storage: Storage | null = defaultStorage(),
): void {
  if (!storage) return;
  try {
    storage.removeItem(draftKey(tabId, projectId));
  } catch {
    // Ignore storage errors
  }
}

export function listDraftProjectIds(
  tabId: string,
  storage: Storage | null = defaultStorage(),
): string[] {
  if (!storage) return [];
  const prefix = draftKeyPrefix(tabId);
  const result: string[] = [];
  try {
    for (let i = 0; i < storage.length; i += 1) {
      const key = storage.key(i);
      if (key && key.startsWith(prefix)) {
        const pid = key.slice(prefix.length);
        const draft = loadProjectDraft(tabId, pid, storage);
        if (isDraftDirty(draft)) {
          result.push(pid);
        }
      }
    }
  } catch {
    return [];
  }
  return result;
}

export function loadActiveProjectId(
  tabId: string,
  storage: Storage | null = defaultStorage(),
): string | null {
  if (!storage) return null;
  try {
    const value = storage.getItem(activeProjectKey(tabId));
    return value && value.trim() ? value : null;
  } catch {
    return null;
  }
}

export function saveActiveProjectId(
  tabId: string,
  projectId: string | null,
  storage: Storage | null = defaultStorage(),
): void {
  if (!storage) return;
  try {
    if (!projectId) {
      storage.removeItem(activeProjectKey(tabId));
    } else {
      storage.setItem(activeProjectKey(tabId), projectId);
    }
  } catch {
    // Ignore storage errors
  }
}

export function loadTrackedProjectJobs(
  tabId: string,
  projectId: string,
  storage: Storage | null = defaultStorage(),
): TrackedProjectJobs {
  if (!storage) return { ...EMPTY_TRACKED_JOBS };
  try {
    const raw = storage.getItem(trackedJobsKey(tabId, projectId));
    if (!raw) return { ...EMPTY_TRACKED_JOBS };
    const parsed = JSON.parse(raw) as Partial<TrackedProjectJobs>;
    return {
      renderJobId:
        typeof parsed.renderJobId === "string" ? parsed.renderJobId : null,
      frameJobId:
        typeof parsed.frameJobId === "string" ? parsed.frameJobId : null,
      clipJobId: typeof parsed.clipJobId === "string" ? parsed.clipJobId : null,
    };
  } catch {
    return { ...EMPTY_TRACKED_JOBS };
  }
}

export function saveTrackedProjectJobs(
  tabId: string,
  projectId: string,
  jobs: TrackedProjectJobs,
  storage: Storage | null = defaultStorage(),
): void {
  if (!storage) return;
  try {
    if (!jobs.renderJobId && !jobs.frameJobId && !jobs.clipJobId) {
      storage.removeItem(trackedJobsKey(tabId, projectId));
      return;
    }
    storage.setItem(trackedJobsKey(tabId, projectId), JSON.stringify(jobs));
  } catch {
    // Ignore storage errors
  }
}

export function clearTrackedProjectJobs(
  tabId: string,
  projectId: string,
  storage: Storage | null = defaultStorage(),
): void {
  if (!storage) return;
  try {
    storage.removeItem(trackedJobsKey(tabId, projectId));
  } catch {
    // Ignore storage errors
  }
}
