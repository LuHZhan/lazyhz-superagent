import { createServer, type IncomingMessage } from 'node:http';
import { randomBytes } from 'node:crypto';
import { mkdirSync, openSync, closeSync, unlinkSync, readFileSync, existsSync } from 'node:fs';
import { resolve, join } from 'node:path';
import { Store } from './store.js';
import { CodexEngine, DemoEngine } from './codex.js';
import { CodingSource } from './coding.js';
import { Scheduler } from './scheduler.js';

const mode = process.env.SAC_MODE ?? 'demo';
if (!['demo', 'codex'].includes(mode)) throw new Error('SAC_MODE 仅支持 demo 或 codex');
const port = Number(process.env.SAC_PORT ?? 4310);
function localDirectory(name: string) {
  const current = resolve('.sa', name);
  const legacy = resolve('.sac', name);
  return !existsSync(current) && existsSync(legacy) ? legacy : current;
}
const directory = process.env.SAC_DATA_DIR ? resolve(process.env.SAC_DATA_DIR) : localDirectory(mode);
mkdirSync(directory, { recursive: true });
const lockFile = join(directory, 'server.lock');
try { closeSync(openSync(lockFile, 'wx')); }
catch { throw new Error(`任务目录已加锁。确认旧后台退出后，删除 ${lockFile} 再启动。`); }
process.on('exit', () => { try { unlinkSync(lockFile); } catch {} });
const store = new Store(directory);
const engine = mode === 'demo' ? new DemoEngine() : new CodexEngine(
  process.env.SAC_CODEX_BIN ?? 'codex', localDirectory('codex-home'), localDirectory('worker'));
const scheduler = new Scheduler(store, engine);
const token = randomBytes(32).toString('hex');
const origin = `http://127.0.0.1:${port}`;
let sourceError = '';
let source: CodingSource | undefined;
if (mode === 'codex' && process.env.CODING_PROJECT) {
  source = new CodingSource({ endpoint: process.env.CODING_ENDPOINT ?? 'https://e.coding.net/open-api',
    project: process.env.CODING_PROJECT, author: process.env.CODING_AUTHOR_ID ?? '',
    assignees: (process.env.CODING_ASSIGNEE_IDS ?? '').split(',').filter(Boolean),
    closedStatuses: (process.env.CODING_CLOSED_STATUS_IDS ?? '').split(',').filter(Boolean),
    token: process.env.CODING_TOKEN ?? '', username: process.env.CODING_USERNAME }, store);
}
let polling = false;
let failures = 0;
let nextPoll = 0;
async function poll() {
  if (!source || polling || Date.now() < nextPoll) return;
  polling = true;
  try { await source.poll(); sourceError = ''; failures = 0; scheduler.tick(); }
  catch (error) { sourceError = error instanceof Error ? error.message : String(error); failures++; }
  finally { polling = false; nextPoll = Date.now() + Math.min(600_000, 60_000 * 2 ** Math.min(failures, 4)); }
}
async function body(request: IncomingMessage): Promise<Record<string, unknown>> {
  let text = '';
  for await (const chunk of request) {
    text += String(chunk);
    if (Buffer.byteLength(text) > 32_768) throw new Error('请求内容过长');
  }
  return JSON.parse(text) as Record<string, unknown>;
}
function required(value: unknown, max = 12000): string {
  if (typeof value !== 'string' || !value.trim() || value.length > max) throw new Error('请输入有效文本');
  return value.trim();
}
const server = createServer(async (request, response) => {
  response.setHeader('Cache-Control', 'no-store');
  response.setHeader('X-Content-Type-Options', 'nosniff');
  response.setHeader('Content-Security-Policy', "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; frame-ancestors 'none'");
  try {
    if (request.headers.host !== `127.0.0.1:${port}`) { response.writeHead(403).end(); return; }
    const path = new URL(request.url ?? '/', origin).pathname;
    const assets: Record<string, [string, string]> = {
      '/': ['index.html', 'text/html; charset=utf-8'],
      '/architecture': ['architecture.html', 'text/html; charset=utf-8'],
      '/architecture.png': ['architecture.png', 'image/png'],
      '/app.js': ['app.js', 'text/javascript'],
      '/style.css': ['style.css', 'text/css'],
    };
    if (request.method === 'GET' && assets[path]) {
      const [file, type] = assets[path];
      response.setHeader('Content-Type', type);
      response.end(readFileSync(new URL(`../public/${file}`, import.meta.url))); return;
    }
    if (request.headers.authorization !== `Bearer ${token}` || (request.headers.origin && request.headers.origin !== origin)) {
      response.writeHead(403).end(); return;
    }
    response.setHeader('Content-Type', 'application/json; charset=utf-8');
    if (path === '/api/state' && request.method === 'GET') {
      response.end(JSON.stringify({ mode, source: source ? 'CODING' : '未配置', sourceError,
        lastScan: store.state.lastScan, tasks: store.state.tasks })); return;
    }
    if (path === '/api/demo' && request.method === 'POST' && mode === 'demo') {
      const input = await body(request);
      store.ingest('demo', required(input.issue, 80), required(input.title, 200), required(input.instruction), required(input.eventId, 100));
      scheduler.tick(); response.end('{}'); return;
    }
    const match = /^\/api\/tasks\/([^/]+)\/reply$/.exec(path);
    if (match && request.method === 'POST') {
      const input = await body(request);
      store.reply(match[1], required(input.text)); scheduler.tick(); response.end('{}'); return;
    }
    response.writeHead(404).end('{}');
  } catch (error) { response.writeHead(400).end(JSON.stringify({ error: error instanceof Error ? error.message : '请求失败' })); }
});
const timer = setInterval(() => { void poll(); }, 1000);
server.on('error', error => { console.error(error.message); shutdown(); process.exitCode = 1; });
server.listen(port, '127.0.0.1', () => {
  console.log(`SAC ${mode} · ${origin}/#${token}`);
  scheduler.tick(); void poll();
});
function shutdown() { clearInterval(timer); scheduler.stop(); server.close(); }
process.on('SIGINT', shutdown);
process.on('SIGTERM', shutdown);
