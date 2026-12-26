import { beforeEach, describe, expect, it } from "vitest";

import { DEFAULT_VISUAL_COMPONENTS } from "../api/projects";
import {
  acquireTabSlot,
  clearProjectDraft,
  clearTrackedProjectJobs,
  listDraftProjectIds,
  loadActiveProjectId,
  loadProjectDraft,
  loadTrackedProjectJobs,
  releaseTabSlot,
  saveActiveProjectId,
  saveProjectDraft,
  saveTrackedProjectJobs,
  type ProjectDraftRecord,
} from "./draftStore";

function createMemoryStorage(): Storage {
  const map = new Map<string, string>();
  return {
    get length() {
      return map.size;
    },
    clear() {
      map.clear();
    },
    getItem(key: string) {
      return map.get(key) ?? null;
    },
    key(index: number) {
      return Array.from(map.keys())[index] ?? null;
    },
    removeItem(key: string) {
      map.delete(key);
    },
    setItem(key: string, value: string) {
      map.set(key, value);
    },
  };
}

function makeDraft(
  overrides: Partial<ProjectDraftRecord> = {},
): ProjectDraftRecord {
  return {
    projectId: "proj-a",
    baseEditVersion: 2,
    baseMetadata: {
      title: "Orig A",
      artist: "Artist A",
      genre: "Electronic",
    },
    metadata: {
      title: "Draft A",
      artist: "Artist A",
      genre: "Synthwave",
    },
    metadataDirty: true,
    templateId: "cyber-hud",
    components: DEFAULT_VISUAL_COMPONENTS,
    componentsDirty: false,
    notes: "Draft notes A",
    notesDirty: true,
    baseNotesVersion: 1,
    updatedAt: "2026-12-25T10:00:00Z",
    ...overrides,
  };
}

describe("draftStore (per-tab, per-project persistence)", () => {
  let storage: Storage;

  beforeEach(() => {
    storage = createMemoryStorage();
  });

  it("persists and reloads drafts per (tabId, projectId) without cross-tab leakage", () => {
    saveProjectDraft("tab-1", "proj-a", makeDraft(), storage);
    saveProjectDraft(
      "tab-2",
      "proj-a",
      makeDraft({
        metadata: { title: "Tab 2 Title", artist: "B", genre: "Rock" },
      }),
      storage,
    );

    expect(loadProjectDraft("tab-1", "proj-a", storage)?.metadata.title).toBe(
      "Draft A",
    );
    expect(loadProjectDraft("tab-2", "proj-a", storage)?.metadata.title).toBe(
      "Tab 2 Title",
    );
    expect(listDraftProjectIds("tab-1", storage)).toEqual(["proj-a"]);

    clearProjectDraft("tab-1", "proj-a", storage);
    expect(loadProjectDraft("tab-1", "proj-a", storage)).toBeNull();
    expect(loadProjectDraft("tab-2", "proj-a", storage)?.metadata.title).toBe(
      "Tab 2 Title",
    );
  });

  it("allocates distinct tab slots for concurrent mounts and reuses slot after unmount (refresh)", () => {
    const first = acquireTabSlot();
    const second = acquireTabSlot();
    expect(first).not.toBe(second);

    releaseTabSlot(first);
    const reloaded = acquireTabSlot();
    expect(reloaded).toBe(first);

    releaseTabSlot(second);
    releaseTabSlot(reloaded);
  });

  it("persists active project id and tracked active job ids per tab, and ignores corrupt JSON", () => {
    saveActiveProjectId("tab-1", "proj-b", storage);
    expect(loadActiveProjectId("tab-1", storage)).toBe("proj-b");
    expect(loadActiveProjectId("tab-2", storage)).toBeNull();

    saveTrackedProjectJobs(
      "tab-1",
      "proj-b",
      {
        renderJobId: "render-1",
        frameJobId: "pj_f1",
        clipJobId: "pj_c1",
      },
      storage,
    );
    expect(loadTrackedProjectJobs("tab-1", "proj-b", storage)).toEqual({
      renderJobId: "render-1",
      frameJobId: "pj_f1",
      clipJobId: "pj_c1",
    });

    clearTrackedProjectJobs("tab-1", "proj-b", storage);
    expect(loadTrackedProjectJobs("tab-1", "proj-b", storage)).toEqual({
      renderJobId: null,
      frameJobId: null,
      clipJobId: null,
    });

    // Corrupt storage never throws
    storage.setItem("hzloom:workbench:v1:tab-1:draft:proj-bad", "{not-json");
    expect(loadProjectDraft("tab-1", "proj-bad", storage)).toBeNull();
  });
});
