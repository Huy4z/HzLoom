import type { NormalizedRect } from "../api/projects";

export interface SnapGuides {
  x?: number;
  y?: number;
}

export interface SnapResult {
  rect: NormalizedRect;
  guides: SnapGuides;
}

const MIN_SIZE = 0.06;
const SNAP_X_EDGES = [0.03, 0.97];
const SNAP_Y_EDGES = [0.04, 0.96];

function round4(value: number): number {
  return Math.round(value * 10000) / 10000;
}

function clamp(value: number, min: number, max: number): number {
  return Math.min(max, Math.max(min, value));
}

export function dragRectWithSnap(
  origin: NormalizedRect,
  dxNorm: number,
  dyNorm: number,
  threshold = 0.015,
): SnapResult {
  let x = clamp(origin.x + dxNorm, 0, Math.max(0, 1 - origin.w));
  let y = clamp(origin.y + dyNorm, 0, Math.max(0, 1 - origin.h));
  const guides: SnapGuides = {};

  // Horizontal snap: center, left safe margin, right safe margin
  const centerX = x + origin.w / 2;
  if (Math.abs(centerX - 0.5) <= threshold) {
    x = clamp(0.5 - origin.w / 2, 0, 1 - origin.w);
    guides.x = 0.5;
  } else if (Math.abs(x - SNAP_X_EDGES[0]) <= threshold) {
    x = SNAP_X_EDGES[0];
    guides.x = SNAP_X_EDGES[0];
  } else if (Math.abs(x + origin.w - SNAP_X_EDGES[1]) <= threshold) {
    x = clamp(SNAP_X_EDGES[1] - origin.w, 0, 1 - origin.w);
    guides.x = SNAP_X_EDGES[1];
  }

  // Vertical snap: center, top safe margin, bottom safe margin
  const centerY = y + origin.h / 2;
  if (Math.abs(centerY - 0.5) <= threshold) {
    y = clamp(0.5 - origin.h / 2, 0, 1 - origin.h);
    guides.y = 0.5;
  } else if (Math.abs(y - SNAP_Y_EDGES[0]) <= threshold) {
    y = SNAP_Y_EDGES[0];
    guides.y = SNAP_Y_EDGES[0];
  } else if (Math.abs(y + origin.h - SNAP_Y_EDGES[1]) <= threshold) {
    y = clamp(SNAP_Y_EDGES[1] - origin.h, 0, 1 - origin.h);
    guides.y = SNAP_Y_EDGES[1];
  }

  return {
    rect: {
      x: round4(x),
      y: round4(y),
      w: round4(origin.w),
      h: round4(origin.h),
    },
    guides,
  };
}

export function resizeRectWithSnap(
  origin: NormalizedRect,
  dwNorm: number,
  dhNorm: number,
  threshold = 0.015,
): SnapResult {
  let w = clamp(origin.w + dwNorm, MIN_SIZE, 1 - origin.x);
  let h = clamp(origin.h + dhNorm, MIN_SIZE, 1 - origin.y);
  const guides: SnapGuides = {};

  if (Math.abs(origin.x + w - SNAP_X_EDGES[1]) <= threshold) {
    w = clamp(SNAP_X_EDGES[1] - origin.x, MIN_SIZE, 1 - origin.x);
    guides.x = SNAP_X_EDGES[1];
  }
  if (Math.abs(origin.y + h - SNAP_Y_EDGES[1]) <= threshold) {
    h = clamp(SNAP_Y_EDGES[1] - origin.y, MIN_SIZE, 1 - origin.y);
    guides.y = SNAP_Y_EDGES[1];
  }

  return {
    rect: {
      x: round4(origin.x),
      y: round4(origin.y),
      w: round4(w),
      h: round4(h),
    },
    guides,
  };
}
