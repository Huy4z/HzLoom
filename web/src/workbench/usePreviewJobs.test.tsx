import { act, renderHook, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import {
  ApiHttpError,
  type ClipPreviewInput,
  type PreviewArtifactResponse,
  type PreviewJobListResponse,
  type PreviewJobResponse,
} from "../api/projects";
import { loadTrackedProjectJobs, saveTrackedProjectJobs } from "./draftStore";
import { usePreviewJobs } from "./usePreviewJobs";

function makeJob(
  overrides: Partial<PreviewJobResponse> = {},
): PreviewJobResponse {
  return {
    job_id: "pj_clip_1",
    project_id: "proj-a",
    kind: "clip",
    status: "queued",
    queue_position: 1,
    ahead_count: 1,
    cache_key: "clip_key_1",
    cache_hit: false,
    coalesced: false,
    force: false,
    source_edit_version: 2,
    use_custom_scene: false,
    width: 1280,
    height: 720,
    artifact: null,
    error: null,
    created_at: "2026-12-25T09:10:00Z",
    ...overrides,
  };
}

function makeArtifact(
  projectId: string,
  kind: "frame" | "clip",
): PreviewArtifactResponse {
  return {
    kind,
    cache_key: `${kind}_key`,
    cache_hit: false,
    filename: `${kind}_v2.${kind === "frame" ? "png" : "mp4"}`,
    url: `/api/projects/${projectId}/previews/${kind}_v2.${kind === "frame" ? "png" : "mp4"}`,
    width: 1280,
    height: 720,
    elapsed_sec: 0.4,
    created_at: "2026-12-25T09:10:00Z",
  };
}

describe("usePreviewJobs resilience", () => {
  it("blocks a second submit while a queued/running job is already active", async () => {
    const queuedJob = makeJob();
    const submitClipPreviewJob = vi.fn(
      async (): Promise<PreviewJobResponse> => queuedJob,
    );
    const getPreviewJob = vi.fn(
      async (): Promise<PreviewJobResponse> => ({
        ...queuedJob,
        status: "running",
        queue_position: null,
        ahead_count: 0,
      }),
    );

    const { result } = renderHook(() =>
      usePreviewJobs({
        tabId: "tab-hook-active",
        storage: window.sessionStorage,
        projectId: "proj-a",
        currentEditVersion: 2,
        onRenderFramePreview: vi.fn(),
        onRenderClipPreview: vi.fn(),
        onSubmitClipPreviewJob: submitClipPreviewJob,
        onListPreviewJobs: vi.fn(async () => ({ items: [] })),
        onGetPreviewJob: getPreviewJob,
        onCancelPreviewJob: vi.fn(),
        visiblePollIntervalMs: 60000,
        hiddenPollIntervalMs: 60000,
      }),
    );
    const payload: ClipPreviewInput = {
      start_sec: 30,
      duration_sec: 5,
      expected_edit_version: 2,
    };

    act(() => {
      void result.current.submitClip("proj-a", payload);
    });
    await waitFor(() => {
      expect(result.current.view.clipJob?.job_id).toBe("pj_clip_1");
    });
    expect(submitClipPreviewJob).toHaveBeenCalledTimes(1);

    act(() => {
      void result.current.submitClip("proj-a", payload);
    });
    expect(submitClipPreviewJob).toHaveBeenCalledTimes(1);
  });

  it("treats HTTP 404 on a vanished preview job as terminal, stops retrying, and allows resubmission", async () => {
    const queuedJob = makeJob();
    const replacementJob = makeJob({
      job_id: "pj_clip_2",
      status: "running",
      queue_position: null,
      ahead_count: 0,
    });
    let submitCount = 0;
    const submitClipPreviewJob = vi.fn(
      async (): Promise<PreviewJobResponse> => {
        submitCount += 1;
        return submitCount === 1 ? queuedJob : replacementJob;
      },
    );
    let getCount = 0;
    const getPreviewJob = vi.fn(async (): Promise<PreviewJobResponse> => {
      getCount += 1;
      if (getCount === 1) {
        throw new ApiHttpError(404, "请求失败 (404)");
      }
      return replacementJob;
    });

    const { result } = renderHook(() =>
      usePreviewJobs({
        tabId: "tab-hook-404",
        storage: window.sessionStorage,
        projectId: "proj-a",
        currentEditVersion: 2,
        onRenderFramePreview: vi.fn(),
        onRenderClipPreview: vi.fn(),
        onSubmitClipPreviewJob: submitClipPreviewJob,
        onListPreviewJobs: vi.fn(async () => ({ items: [] })),
        onGetPreviewJob: getPreviewJob,
        onCancelPreviewJob: vi.fn(),
        visiblePollIntervalMs: 10,
        hiddenPollIntervalMs: 10,
      }),
    );
    const payload: ClipPreviewInput = {
      start_sec: 30,
      duration_sec: 5,
      expected_edit_version: 2,
    };

    act(() => {
      void result.current.submitClip("proj-a", payload);
    });
    await waitFor(
      () => {
        expect(result.current.view.clipJob?.status).toBe("failed");
      },
      { timeout: 1000 },
    );
    expect(result.current.view.clipJob?.error).toContain("预览任务已不存在");
    expect(
      loadTrackedProjectJobs("tab-hook-404", "proj-a", window.sessionStorage)
        .clipJobId,
    ).toBeNull();

    const callsWhenGone = getPreviewJob.mock.calls.length;
    await new Promise((resolve) => setTimeout(resolve, 60));
    expect(getPreviewJob.mock.calls.length).toBe(callsWhenGone);

    act(() => {
      void result.current.submitClip("proj-a", payload);
    });
    await waitFor(
      () => {
        expect(result.current.view.clipJob?.job_id).toBe("pj_clip_2");
      },
      { timeout: 1000 },
    );
    expect(submitClipPreviewJob).toHaveBeenCalledTimes(2);
  });

  it("recovers tracked preview jobs on online event after switch/offline failures", async () => {
    const artifact = makeArtifact("proj-b", "clip");
    saveTrackedProjectJobs(
      "tab-hook-online",
      "proj-b",
      {
        renderJobId: null,
        frameJobId: null,
        clipJobId: "pj_clip_tracked",
      },
      window.sessionStorage,
    );
    let online = false;
    const listPreviewJobs = vi.fn(
      async (
        _pid: string,
        _activeOnly?: boolean,
      ): Promise<PreviewJobListResponse> => {
        if (!online) throw new TypeError("Failed to fetch");
        return { items: [] };
      },
    );
    const getPreviewJob = vi.fn(
      async (pid: string, jobId: string): Promise<PreviewJobResponse> => {
        if (!online) throw new TypeError("Failed to fetch");
        return makeJob({
          project_id: pid,
          job_id: jobId,
          kind: "clip",
          status: "completed",
          queue_position: null,
          ahead_count: 0,
          artifact,
        });
      },
    );

    const { result, rerender } = renderHook(
      ({ projectId }: { projectId: string }) =>
        usePreviewJobs({
          tabId: "tab-hook-online",
          storage: window.sessionStorage,
          projectId,
          currentEditVersion: 2,
          onRenderFramePreview: vi.fn(),
          onRenderClipPreview: vi.fn(),
          onListPreviewJobs: listPreviewJobs,
          onGetPreviewJob: getPreviewJob,
          visiblePollIntervalMs: 60000,
          hiddenPollIntervalMs: 60000,
        }),
      { initialProps: { projectId: "proj-a" } },
    );

    rerender({ projectId: "proj-b" });
    await waitFor(() => {
      expect(getPreviewJob).toHaveBeenCalledWith("proj-b", "pj_clip_tracked");
    });
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(result.current.view.clipJob).toBeNull();

    online = true;
    act(() => {
      window.dispatchEvent(new Event("online"));
    });
    await waitFor(
      () => {
        expect(result.current.view.clipJob?.job_id).toBe("pj_clip_tracked");
      },
      { timeout: 1000 },
    );
    expect(result.current.view.clipArtifact?.url).toBe(artifact.url);
    expect(result.current.view.clipArtifactVersion).toBe(2);
    expect(
      loadTrackedProjectJobs("tab-hook-online", "proj-b", window.sessionStorage)
        .clipJobId,
    ).toBeNull();
  });
});
