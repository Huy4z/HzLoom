export interface VisibilityPollerOptions {
  visibleIntervalMs?: number;
  hiddenIntervalMs?: number;
  immediate?: boolean;
  onTick: () => Promise<void>;
  onError?: (err: unknown) => void;
  onSuccess?: () => void;
}

export const DEFAULT_VISIBLE_POLL_MS = 1000;
export const DEFAULT_HIDDEN_POLL_MS = 5000;

function isDocumentHidden(): boolean {
  if (typeof document === "undefined") return false;
  return document.visibilityState === "hidden" || Boolean(document.hidden);
}

/**
 * Visibility-aware and online-aware serialized poller.
 *
 * - Polls at `visibleIntervalMs` (~1s) while tab is visible.
 * - Throttles to `hiddenIntervalMs` (~5s) while tab is hidden.
 * - Triggers an immediate catch-up poll on returning visible or regaining network.
 * - Never overlaps concurrent ticks; stops cleanly on dispose.
 */
export function startVisibilityPoller({
  visibleIntervalMs = DEFAULT_VISIBLE_POLL_MS,
  hiddenIntervalMs = DEFAULT_HIDDEN_POLL_MS,
  immediate = false,
  onTick,
  onError,
  onSuccess,
}: VisibilityPollerOptions): () => void {
  let disposed = false;
  let inFlight = false;
  let pendingImmediate = false;
  let timerId: ReturnType<typeof setTimeout> | null = null;

  const clearTimer = () => {
    if (timerId !== null) {
      clearTimeout(timerId);
      timerId = null;
    }
  };

  const currentInterval = () =>
    isDocumentHidden() ? hiddenIntervalMs : visibleIntervalMs;

  const scheduleNext = () => {
    if (disposed || inFlight) return;
    clearTimer();
    timerId = setTimeout(() => {
      timerId = null;
      void runTick();
    }, currentInterval());
  };

  const runTick = async () => {
    if (disposed) return;
    if (inFlight) {
      pendingImmediate = true;
      return;
    }
    clearTimer();
    inFlight = true;
    try {
      await onTick();
      if (!disposed) {
        onSuccess?.();
      }
    } catch (err) {
      if (!disposed) {
        onError?.(err);
      }
    } finally {
      inFlight = false;
      if (!disposed) {
        if (pendingImmediate) {
          pendingImmediate = false;
          void runTick();
        } else {
          scheduleNext();
        }
      }
    }
  };

  const handleVisibilityChange = () => {
    if (disposed) return;
    if (isDocumentHidden()) {
      if (!inFlight) {
        scheduleNext();
      }
    } else {
      void runTick();
    }
  };

  const handleOnline = () => {
    if (disposed) return;
    void runTick();
  };

  if (typeof document !== "undefined") {
    document.addEventListener("visibilitychange", handleVisibilityChange);
  }
  if (typeof window !== "undefined") {
    window.addEventListener("online", handleOnline);
  }

  if (immediate) {
    void runTick();
  } else {
    scheduleNext();
  }

  return () => {
    disposed = true;
    clearTimer();
    if (typeof document !== "undefined") {
      document.removeEventListener("visibilitychange", handleVisibilityChange);
    }
    if (typeof window !== "undefined") {
      window.removeEventListener("online", handleOnline);
    }
  };
}
