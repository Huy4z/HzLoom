import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { startVisibilityPoller } from "./visibilityPoller";

function setDocumentVisibility(state: "visible" | "hidden") {
  Object.defineProperty(document, "visibilityState", {
    configurable: true,
    value: state,
  });
  Object.defineProperty(document, "hidden", {
    configurable: true,
    value: state === "hidden",
  });
}

describe("visibilityPoller (visibility-aware & online-aware polling)", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    setDocumentVisibility("visible");
  });

  afterEach(() => {
    vi.useRealTimers();
    setDocumentVisibility("visible");
  });

  it("polls ~1s when visible, throttles when hidden, catches up immediately on visibilitychange, and stops on dispose", async () => {
    const onTick = vi.fn().mockResolvedValue(undefined);
    const stop = startVisibilityPoller({
      visibleIntervalMs: 1000,
      hiddenIntervalMs: 5000,
      onTick,
    });

    await vi.advanceTimersByTimeAsync(1000);
    expect(onTick).toHaveBeenCalledTimes(1);

    await vi.advanceTimersByTimeAsync(1000);
    expect(onTick).toHaveBeenCalledTimes(2);

    // Tab becomes hidden -> throttled to 5000ms
    setDocumentVisibility("hidden");
    document.dispatchEvent(new Event("visibilitychange"));

    await vi.advanceTimersByTimeAsync(3000);
    expect(onTick).toHaveBeenCalledTimes(2);

    await vi.advanceTimersByTimeAsync(2000);
    expect(onTick).toHaveBeenCalledTimes(3);

    // Tab returns visible -> immediate catch-up poll
    setDocumentVisibility("visible");
    document.dispatchEvent(new Event("visibilitychange"));
    await Promise.resolve();
    expect(onTick).toHaveBeenCalledTimes(4);

    // Stop cancels all further polling
    stop();
    await vi.advanceTimersByTimeAsync(10000);
    expect(onTick).toHaveBeenCalledTimes(4);
  });

  it("retries after transient errors and triggers immediate poll on window online event", async () => {
    const onTick = vi
      .fn()
      .mockRejectedValueOnce(new TypeError("Failed to fetch"))
      .mockResolvedValue(undefined);
    const onError = vi.fn();
    const onSuccess = vi.fn();

    const stop = startVisibilityPoller({
      visibleIntervalMs: 1000,
      hiddenIntervalMs: 5000,
      onTick,
      onError,
      onSuccess,
    });

    await vi.advanceTimersByTimeAsync(1000);
    expect(onError).toHaveBeenCalledTimes(1);
    expect(onSuccess).toHaveBeenCalledTimes(0);

    window.dispatchEvent(new Event("online"));
    await Promise.resolve();
    await Promise.resolve();
    expect(onTick).toHaveBeenCalledTimes(2);
    expect(onSuccess).toHaveBeenCalledTimes(1);

    stop();
  });
});
