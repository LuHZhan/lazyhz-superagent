import type { Engine } from './codex.js';
import type { Store, Task } from './store.js';

export class Scheduler {
  private active = new Set<string>();
  private stopped = false;
  constructor(private store: Store, private engine: Engine) {}
  tick() {
    if (this.stopped) return;
    const queued = this.store.state.tasks.filter(t => t.status === 'queued').sort((a, b) => Number(b.continuation) - Number(a.continuation));
    for (const task of queued) {
      const limit = task.continuation ? 4 : 3;
      if (this.active.size >= limit) continue;
      this.active.add(task.id);
      task.status = 'running';
      delete task.error;
      this.store.save();
      void this.run(task);
    }
  }
  private async run(task: Task) {
    try {
      const answer = await this.engine.run(task, task.pending ?? task.instruction, () => this.store.save());
      this.store.message(task, 'assistant', answer.text);
      task.status = answer.kind === 'question' ? 'waiting' : 'completed';
      delete task.pending;
    } catch (error) {
      task.status = 'uncertain';
      task.error = error instanceof Error ? error.message : String(error);
    } finally {
      this.active.delete(task.id);
      this.store.save();
      this.tick();
    }
  }
  stop() { this.stopped = true; this.engine.close(); }
}
