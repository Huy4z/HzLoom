export type OperationChannel =
  | "save"
  | "upload"
  | "ai"
  | "preview"
  | "export"
  | "delete";

export interface ProjectBusyState {
  save: boolean;
  upload: boolean;
  ai: boolean;
  preview: boolean;
  export: boolean;
  delete: boolean;
}

export const IDLE_PROJECT_BUSY: ProjectBusyState = {
  save: false,
  upload: false,
  ai: false,
  preview: false,
  export: false,
  delete: false,
};

export type ActivityCountMap = Record<
  string,
  Partial<Record<OperationChannel, number>>
>;

export function incrementProjectActivity(
  prev: ActivityCountMap,
  projectId: string,
  channel: OperationChannel,
): ActivityCountMap {
  const existing = prev[projectId] ?? {};
  return {
    ...prev,
    [projectId]: {
      ...existing,
      [channel]: (existing[channel] ?? 0) + 1,
    },
  };
}

export function decrementProjectActivity(
  prev: ActivityCountMap,
  projectId: string,
  channel: OperationChannel,
): ActivityCountMap {
  const existing = prev[projectId];
  if (!existing) return prev;
  const nextCount = Math.max(0, (existing[channel] ?? 0) - 1);
  const nextProject = { ...existing, [channel]: nextCount };
  return {
    ...prev,
    [projectId]: nextProject,
  };
}

export function getProjectBusyState(
  counts: ActivityCountMap,
  projectId: string | null | undefined,
): ProjectBusyState {
  if (!projectId) return IDLE_PROJECT_BUSY;
  const entry = counts[projectId];
  if (!entry) return IDLE_PROJECT_BUSY;
  return {
    save: (entry.save ?? 0) > 0,
    upload: (entry.upload ?? 0) > 0,
    ai: (entry.ai ?? 0) > 0,
    preview: (entry.preview ?? 0) > 0,
    export: (entry.export ?? 0) > 0,
    delete: (entry.delete ?? 0) > 0,
  };
}
