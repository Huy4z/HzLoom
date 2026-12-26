import { describe, expect, it } from "vitest";

import type { PreviewJobResponse, RenderState } from "../api/projects";
import {
  createRenderReconcilerState,
  reconcilePreviewJobState,
  reconcileRenderState,
  shouldApplyPreviewArtifact,
  type PreviewReconcilerState,
} from "./taskReconciler";

function makeRenderState(overrides: Partial<RenderState> = {}): RenderState {
  return {
    job_id: "render-1",
    status: "rendering_frames",
    phase: "rendering_frames",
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
    frames_dir_relpath: "render/frames",
    resumed: false,
    started_at: "2026-12-25T10:00:00Z",
    finished_at: null,
    ...overrides,
  };
}

function makePreviewJob(
  overrides: Partial<PreviewJobResponse> = {},
): PreviewJobResponse {
  return {
    job_id: "pj-1",
    project_id: "proj-a",
    kind: "frame",
    status: "queued",
    queue_position: 2,
    ahead_count: 2,
    cache_key: "key-1",
    cache_hit: false,
    coalesced: false,
    force: false,
    source_edit_version: 2,
    use_custom_scene: false,
    width: 1280,
    height: 720,
    artifact: null,
    error: null,
    created_at: "2026-12-25T10:00:00Z",
    ...overrides,
  };
}

describe("taskReconciler (monotonic progress & stale guard)", () => {
  it("never regresses render phase, frames, or overwrites terminal render state on late/out-of-order polls", () => {
    let tracker = createRenderReconcilerState();

    // Poll #2 arrives first with 50 frames
    const r1 = reconcileRenderState(
      tracker,
      makeRenderState({ completed_frames: 50, progress_pct: 50 }),
      { requestSeq: 2 },
    );
    expect(r1.accepted).toBe(true);
    tracker = r1.nextState;

    // Late Poll #1 arrives with 20 frames -> rejected
    const rLateFrames = reconcileRenderState(
      tracker,
      makeRenderState({ completed_frames: 20, progress_pct: 20 }),
      { requestSeq: 1 },
    );
    expect(rLateFrames.accepted).toBe(false);
    expect(rLateFrames.nextState.renderState?.completed_frames).toBe(50);

    // Even with higher requestSeq, regressing phase (encoding -> rendering_frames) is rejected
    const rEncoding = reconcileRenderState(
      tracker,
      makeRenderState({
        status: "encoding",
        phase: "encoding",
        completed_frames: 100,
        progress_pct: 90,
      }),
      { requestSeq: 3 },
    );
    expect(rEncoding.accepted).toBe(true);
    tracker = rEncoding.nextState;

    const rRegressPhase = reconcileRenderState(
      tracker,
      makeRenderState({
        status: "rendering_frames",
        phase: "rendering_frames",
        completed_frames: 100,
        progress_pct: 85,
      }),
      { requestSeq: 4 },
    );
    expect(rRegressPhase.accepted).toBe(false);

    // Terminal state cannot be overwritten by a late non-terminal update for same job_id
    const rDone = reconcileRenderState(
      tracker,
      makeRenderState({
        status: "completed",
        phase: "completed",
        completed_frames: 100,
        progress_pct: 100,
      }),
      { requestSeq: 5 },
    );
    expect(rDone.accepted).toBe(true);
    tracker = rDone.nextState;

    const rLateAfterDone = reconcileRenderState(
      tracker,
      makeRenderState({
        status: "encoding",
        phase: "encoding",
        completed_frames: 100,
        progress_pct: 95,
      }),
      { requestSeq: 6 },
    );
    expect(rLateAfterDone.accepted).toBe(false);
    expect(rLateAfterDone.nextState.renderState?.phase).toBe("completed");
  });

  it("accepts a new render job_id while rejecting late polls from the superseded job_id", () => {
    let tracker = createRenderReconcilerState();
    tracker = reconcileRenderState(
      tracker,
      makeRenderState({
        job_id: "render-1",
        status: "completed",
        phase: "completed",
      }),
      { requestSeq: 1 },
    ).nextState;

    const rNew = reconcileRenderState(
      tracker,
      makeRenderState({
        job_id: "render-2",
        status: "queued",
        phase: "queued",
        completed_frames: 0,
        progress_pct: 0,
      }),
      { requestSeq: 2 },
    );
    expect(rNew.accepted).toBe(true);
    tracker = rNew.nextState;

    // Late response for superseded render-1 must be ignored
    const rSuperseded = reconcileRenderState(
      tracker,
      makeRenderState({
        job_id: "render-1",
        status: "completed",
        phase: "completed",
      }),
      { requestSeq: 3 },
    );
    expect(rSuperseded.accepted).toBe(false);
    expect(rSuperseded.nextState.renderState?.job_id).toBe("render-2");
  });

  it("enforces monotonic preview job status and rejects stale preview artifacts for older saved versions", () => {
    let state: PreviewReconcilerState = {
      job: null,
      lastSeq: 0,
      retiredJobIds: [],
    };

    const r1 = reconcilePreviewJobState(
      state,
      makePreviewJob({ job_id: "pj-1", status: "running" }),
      { requestSeq: 2 },
    );
    expect(r1.accepted).toBe(true);
    state = r1.nextState;

    // Out-of-order queued poll rejected
    const rLate = reconcilePreviewJobState(
      state,
      makePreviewJob({ job_id: "pj-1", status: "queued" }),
      { requestSeq: 1 },
    );
    expect(rLate.accepted).toBe(false);

    // Completed cannot regress to running
    state = reconcilePreviewJobState(
      state,
      makePreviewJob({ job_id: "pj-1", status: "completed" }),
      { requestSeq: 3 },
    ).nextState;
    const rRegress = reconcilePreviewJobState(
      state,
      makePreviewJob({ job_id: "pj-1", status: "running" }),
      { requestSeq: 4 },
    );
    expect(rRegress.accepted).toBe(false);

    // Stale artifact from source_edit_version=2 must not overwrite current edit_version=3 or newer artifact v3
    expect(
      shouldApplyPreviewArtifact(
        makePreviewJob({ source_edit_version: 2, status: "completed" }),
        3,
        null,
      ),
    ).toBe(false);
    expect(
      shouldApplyPreviewArtifact(
        makePreviewJob({ source_edit_version: 2, status: "completed" }),
        undefined,
        3,
      ),
    ).toBe(false);
    expect(
      shouldApplyPreviewArtifact(
        makePreviewJob({ source_edit_version: 3, status: "completed" }),
        3,
        2,
      ),
    ).toBe(true);
  });
});
