/**
 * Per-project FIFO async write serializer.
 *
 * Ensures overlapping save/notes mutations for the same project run sequentially
 * without racing, while independent projects execute concurrently.
 */
export class ProjectWriteQueue {
  private readonly tails = new Map<string, Promise<void>>();

  enqueue<T>(projectId: string, task: () => Promise<T>): Promise<T> {
    const previous = this.tails.get(projectId) ?? Promise.resolve();
    const run = previous.then(() => task());
    const nextTail = run.then(
      () => undefined,
      () => undefined,
    );
    this.tails.set(projectId, nextTail);
    void nextTail.then(() => {
      if (this.tails.get(projectId) === nextTail) {
        this.tails.delete(projectId);
      }
    });
    return run;
  }
}
