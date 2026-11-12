import { existsSync, mkdirSync, readFileSync, renameSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { randomUUID } from 'node:crypto';

export type Status = 'queued' | 'running' | 'waiting' | 'completed' | 'paused' | 'uncertain' | 'failed';
export interface Message { role: 'user' | 'assistant' | 'system'; text: string; at: string }
export interface Task {
  id: string; source: 'demo' | 'coding'; issue: string; title: string; instruction: string;
  status: Status; messages: Message[]; threadId?: string; routerThreadId?: string;
  stage: 'router' | 'worker'; pending?: string; continuation: boolean; error?: string;
}
interface State { version: 1; listeningSince?: number; seen: string[]; tasks: Task[]; lastScan?: string }
export class Store {
  state: State;
  private file: string;
  constructor(directory: string) {
    mkdirSync(directory, { recursive: true });
    this.file = join(directory, 'state.json');
    this.state = existsSync(this.file) ? JSON.parse(readFileSync(this.file, 'utf8')) as State
      : { version: 1, seen: [], tasks: [] };
    if (this.state.version !== 1 || !Array.isArray(this.state.tasks)) throw new Error('不支持的任务数据库格式');
    for (const task of this.state.tasks) {
      if (task.status === 'running') {
        task.status = 'uncertain';
        task.error = '上次执行中断，请核对 Codex 会话后重试。';
      }
    }
    this.save();
  }
  save() {
    writeFileSync(this.file + '.tmp', JSON.stringify(this.state, null, 2), { mode: 0o600 });
    renameSync(this.file + '.tmp', this.file);
  }
  ingest(source: Task['source'], issue: string, title: string, instruction: string, eventId: string): Task | undefined {
    const key = `${source}:${issue}:${eventId}`;
    if (this.state.seen.includes(key)) return;
    const existing = this.state.tasks.find(t => t.source === source && t.issue === issue);
    if (existing) {
      this.message(existing, 'system', `收到新的指令，待人工核对：${instruction}`);
      this.state.seen.push(key);
      this.save();
      return existing;
    }
    const task: Task = { id: randomUUID(), source, issue, title, instruction,
      status: 'queued', stage: 'router', messages: [], continuation: false, pending: instruction };
    this.message(task, 'user', instruction);
    this.state.tasks.push(task);
    this.state.seen.push(key);
    this.save();
    return task;
  }
  message(task: Task, role: Message['role'], text: string) {
    task.messages.push({ role, text, at: new Date().toISOString() });
  }
  reply(id: string, text: string) {
    const task = this.state.tasks.find(t => t.id === id);
    if (!task || task.status !== 'waiting') throw new Error('该任务当前没有待答问题');
    this.message(task, 'user', text);
    task.pending = text;
    task.continuation = true;
    task.status = 'queued';
    this.save();
  }
}
