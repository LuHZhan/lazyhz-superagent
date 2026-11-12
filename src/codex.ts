import { spawn, type ChildProcessWithoutNullStreams } from 'node:child_process';
import { createInterface } from 'node:readline';
import { mkdirSync } from 'node:fs';
import type { Task } from './store.js';

type ObjectValue = Record<string, unknown>;
export interface Answer { kind: 'question' | 'result'; text: string }
export interface Engine {
  run(task: Task, text: string, save: () => void): Promise<Answer>;
  close(): void;
}
export class DemoEngine implements Engine {
  async run(task: Task): Promise<Answer> {
    await new Promise(resolve => setTimeout(resolve, 400));
    task.stage = 'worker';
    task.threadId ??= `demo-${task.id}`;
    return task.continuation
      ? { kind: 'result', text: '演示续办完成。已在原任务中收到你的答复，问答与恢复链路已接通。' }
      : { kind: 'question', text: '请补充这张 BUG 的复现步骤，以便继续排查。（演示问题）' };
  }
  close() {}
}

export class CodexEngine implements Engine {
  private child: ChildProcessWithoutNullStreams;
  private sequence = 0;
  private pending = new Map<number, { resolve: (v: ObjectValue) => void; reject: (e: Error) => void }>();
  private turns = new Map<string, { resolve: (v: string) => void; reject: (e: Error) => void; output: string }>();
  private ready: Promise<void>;
  private dead = false;
  constructor(binary: string, home: string, private workspace: string) {
    mkdirSync(home, { recursive: true });
    mkdirSync(workspace, { recursive: true });
    const env: NodeJS.ProcessEnv = { CODEX_HOME: home };
    for (const key of ['PATH', 'SystemRoot', 'WINDIR', 'TEMP', 'TMP', 'USERPROFILE', 'APPDATA', 'LOCALAPPDATA', 'HOME']) {
      if (process.env[key]) env[key] = process.env[key];
    }
    this.child = spawn(binary, ['app-server', '-c', 'features.shell_tool=false'], { env, cwd: workspace, stdio: 'pipe', windowsHide: true });
    this.child.stderr.on('data', () => {});
    this.child.on('error', error => this.fail(error));
    this.child.on('exit', () => this.fail(new Error('Codex App Server 已退出，请重启 SAC 后核对任务')));
    createInterface({ input: this.child.stdout }).on('line', line => {
      try { this.receive(JSON.parse(line) as ObjectValue); }
      catch { this.fail(new Error('Codex 协议响应无法解析')); }
    });
    this.ready = this.initialize();
    void this.ready.catch(() => {});
  }
  private fail(error: Error) {
    this.dead = true;
    for (const p of this.pending.values()) p.reject(error);
    for (const t of this.turns.values()) t.reject(error);
    this.pending.clear(); this.turns.clear();
  }
  private receive(message: ObjectValue) {
    if (typeof message.id === 'number' && !message.method) {
      const request = this.pending.get(message.id);
      if (!request) return;
      this.pending.delete(message.id);
      if (message.error) request.reject(new Error(JSON.stringify(message.error)));
      else request.resolve(message.result as ObjectValue);
      return;
    }
    if (message.id !== undefined && message.method) {
      this.child.stdin.write(JSON.stringify({ id: message.id, error: { code: -32601, message: '首轮信道版本未开放工具与审批' } }) + '\n');
      return;
    }
    const params = message.params as ObjectValue | undefined;
    if (!params) return;
    const turn = this.turns.get(String(params.threadId));
    if (!turn) return;
    if (message.method === 'item/completed') {
      const item = params.item as ObjectValue;
      if (item.type === 'agentMessage') turn.output = String(item.text);
    }
    if (message.method === 'turn/completed') {
      const result = params.turn as ObjectValue;
      this.turns.delete(String(params.threadId));
      if (result.status === 'completed') turn.resolve(turn.output);
      else turn.reject(new Error(`Codex turn ${String(result.status)}：${JSON.stringify(result.error ?? '')}`));
    }
  }
  private rpc(method: string, params: ObjectValue): Promise<ObjectValue> {
    if (this.dead) return Promise.reject(new Error('Codex App Server 不可用'));
    const id = ++this.sequence;
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => { this.pending.delete(id); reject(new Error(`${method} 请求超时，执行结果待核对`)); }, 30_000);
      this.pending.set(id, { resolve: v => { clearTimeout(timer); resolve(v); }, reject: e => { clearTimeout(timer); reject(e); } });
      this.child.stdin.write(JSON.stringify({ id, method, params }) + '\n');
    });
  }
  private async initialize() {
    await this.rpc('initialize', { clientInfo: { name: 'sac', version: '0.1.0' } });
    this.child.stdin.write(JSON.stringify({ method: 'initialized' }) + '\n');
    const auth = await this.rpc('account/read', { refreshToken: false });
    if (!auth.account) throw new Error('SAC 专用 Codex 目录尚未登录，请按 README 完成登录');
    if ((auth.account as ObjectValue).type === 'apiKey') throw new Error('本项目要求 ChatGPT 订阅登录，当前目录使用 API Key');
  }
  private async thread(id: string | undefined, instructions: string): Promise<string> {
    const result = await this.rpc(id ? 'thread/resume' : 'thread/start', {
      ...(id ? { threadId: id } : {}), cwd: this.workspace, sandbox: 'read-only', approvalPolicy: 'never',
      developerInstructions: instructions, config: { 'features.shell_tool': false },
    });
    return String((result.thread as ObjectValue).id);
  }
  private async turn(threadId: string, text: string): Promise<string> {
    const completion = new Promise<string>((resolve, reject) => this.turns.set(threadId, { resolve, reject, output: '' }));
    void completion.catch(() => {});
    const timer = setTimeout(() => {
      this.turns.get(threadId)?.reject(new Error('执行超过 5 分钟，状态待核对'));
      this.turns.delete(threadId);
      this.close();
    }, 300_000);
    try {
      await this.rpc('turn/start', { threadId, input: [{ type: 'text', text, text_elements: [] }],
        outputSchema: { type: 'object', properties: { kind: { type: 'string', enum: ['question', 'result'] }, text: { type: 'string' } }, required: ['kind', 'text'], additionalProperties: false } });
      return await completion;
    } finally { clearTimeout(timer); this.turns.delete(threadId); }
  }
  async run(task: Task, text: string, save: () => void): Promise<Answer> {
    await this.ready;
    if (task.stage === 'router') {
      task.routerThreadId = await this.thread(task.routerThreadId, '你是 SAC Router。将 BUG 指令整理为给 Worker 的简短任务描述，kind=result。只分析输入，不调用工具。');
      save();
      const routed = JSON.parse(await this.turn(task.routerThreadId, `BUG ${task.issue} ${task.title}\n${task.instruction}`)) as Answer;
      text = routed.text;
      task.pending = text;
      task.stage = 'worker'; save();
    }
    task.threadId = await this.thread(task.threadId, '你是 SAC Worker。首版验证 BUG 问答信道。只根据提供的信息分析。缺少关键材料时问一个明确问题，kind=question；材料足够时给出排查建议，kind=result。回答后继续同一事项。禁止执行命令、修改文件或访问外部系统。');
    save();
    const result = JSON.parse(await this.turn(task.threadId, text)) as Answer;
    if (!['question', 'result'].includes(result.kind) || typeof result.text !== 'string' || !result.text.trim()) throw new Error('Codex 返回格式不符合问答协议');
    return result;
  }
  close() { this.child.kill(); }
}
