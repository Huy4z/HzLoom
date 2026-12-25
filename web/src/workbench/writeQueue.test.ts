import { describe, expect, it } from "vitest";

import { ProjectWriteQueue } from "./writeQueue";

function createDeferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

describe("ProjectWriteQueue (per-project serialized mutations)", () => {
  it("serializes overlapping writes for the same project in FIFO order", async () => {
    const queue = new ProjectWriteQueue();
    const events: string[] = [];
    const first = createDeferred<string>();
    const second = createDeferred<string>();

    const p1 = queue.enqueue("proj-a", async () => {
      events.push("start-1");
      const val = await first.promise;
      events.push("end-1");
      return val;
    });
    const p2 = queue.enqueue("proj-a", async () => {
      events.push("start-2");
      const val = await second.promise;
      events.push("end-2");
      return val;
    });

    await Promise.resolve();
    expect(events).toEqual(["start-1"]);

    first.resolve("r1");
    expect(await p1).toBe("r1");
    await Promise.resolve();
    expect(events).toEqual(["start-1", "end-1", "start-2"]);

    second.resolve("r2");
    expect(await p2).toBe("r2");
    expect(events).toEqual(["start-1", "end-1", "start-2", "end-2"]);
  });

  it("allows writes to different projects concurrently and recovers after errors", async () => {
    const queue = new ProjectWriteQueue();
    const events: string[] = [];
    const projA = createDeferred<void>();

    const pA = queue
      .enqueue("proj-a", async () => {
        events.push("a-start");
        await projA.promise;
        throw new Error("boom");
      })
      .catch((err: Error) => err.message);

    const pB = queue.enqueue("proj-b", async () => {
      events.push("b-run");
      return "ok-b";
    });

    expect(await pB).toBe("ok-b");
    expect(events).toEqual(["a-start", "b-run"]);

    projA.resolve();
    expect(await pA).toBe("boom");

    const pA2 = queue.enqueue("proj-a", async () => {
      events.push("a-recovered");
      return "ok-a2";
    });
    expect(await pA2).toBe("ok-a2");
    expect(events).toEqual(["a-start", "b-run", "a-recovered"]);
  });
});
