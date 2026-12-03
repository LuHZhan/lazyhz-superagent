import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import test from 'node:test';
import { runInNewContext } from 'node:vm';
import { collectActivities, healthDescription, mergeTraceEvents, normalizeEvent, readTracePage, tokenSummary, traceAvailable } from '../src/sa_trace/assets/trace.js';

const base = { taskId: 'task-a', runId: 'run-a', sessionId: 'session-a', component: 'worker', source: 'codex_app_server', at: '2026-12-03T10:00:00Z' };

test('source Thread IDs never inflate native session counts', () => {
  const events = [
    { ...base, id: 1, sessionId: null, kind: 'task.accepted', data: { threadId: 'coding-issue-4624', text: '@SA 排查' } },
    { ...base, id: 2, kind: 'worker.session', turnId: 'turn-1', data: {} },
    { ...base, id: 3, sessionId: null, kind: 'task.reply', data: { threadId: 'localhost-task-a', text: '已补充复现步骤' } },
    { ...base, id: 4, kind: 'worker.session', turnId: 'turn-2', data: {} },
    { ...base, id: 5, sessionId: null, kind: 'protocol.receive', data: { method: 'turn/started', params: { threadId: 'session-a', turn: { id: 'turn-2' } } } },
  ];
  const sessions = collectActivities(events).sessions;
  assert.equal(sessions.length, 1);
  assert.equal(sessions[0].sessionId, 'session-a');
  assert.equal(sessions[0].turns.size, 2);
  assert.equal(normalizeEvent(events[1]).title, 'Worker 会话已关联');
});

test('worker completion and user reply summaries prefer the actual text', () => {
  const completed = normalizeEvent({ ...base, kind: 'worker.completed', data: { output: { kind: 'question', text: '请补充复现步骤' }, summary: 'generic summary' } });
  assert.equal(completed.body, '请补充复现步骤');
  assert.equal(completed.sub, '请补充复现步骤');
  const replied = normalizeEvent({ ...base, kind: 'task.reply', data: { text: '打开旧存档后退出', message: 'generic message' } });
  assert.equal(replied.body, '打开旧存档后退出');
});

test('a repeated usage snapshot replaces a session total and missing values remain unknown', () => {
  const usage = (id, sessionId, totalTokens) => ({ ...base, id, sessionId, kind: 'protocol.receive', data: { method: 'thread/tokenUsage/updated', params: { tokenUsage: { total: { totalTokens, inputTokens: totalTokens - 10, outputTokens: 10 } } } } });
  const result = tokenSummary([usage(1, 'session-a', 100), usage(2, 'session-a', 150), usage(3, 'session-b', 80)]);
  assert.equal(result.total, 230);
  assert.equal(result.sessions, 2);
  assert.equal(result.cached, null);
  assert.equal(tokenSummary([]).total, null);
  assert.equal(tokenSummary([{ ...usage(1, 'session-a', 100), sessionId: '' }]).total, null);
});

test('business and protocol observations of a tool remain one call and retain arguments', () => {
  const events = [
    { ...base, id: 1, kind: 'protocol.receive', data: { method: 'item/tool/call', params: { tool: 'workspace_exec', callId: 'call-1', arguments: { repository_id: 'web', argv: ['python3', '-m', 'unittest'] } } } },
    { ...base, id: 2, source: 'sa', component: 'workspace', sessionId: null, itemId: 'call-1', kind: 'workspace.tool.started', data: { name: 'workspace_exec', callId: 'call-1', arguments: { repository_id: 'web', argv: ['python3', '-m', 'unittest'] } } },
    { ...base, id: 3, source: 'sa', component: 'workspace', sessionId: null, itemId: 'call-1', kind: 'workspace.tool.completed', data: { name: 'workspace_exec', callId: 'call-1', arguments: { repository_id: 'web', argv: ['python3', '-m', 'unittest'] }, result: { exit_code: 0, stdout: 'OK' }, durationMs: 16 } },
    { ...base, id: 4, kind: 'tool.result', data: { tool: 'workspace_exec', callId: 'call-1', result: { success: true } } },
  ];
  const result = collectActivities(events);
  assert.equal(result.calls.length, 1);
  assert.equal(result.commands.length, 1);
  assert.equal(result.commands[0].command, 'python3 -m unittest');
  assert.equal(result.commands[0].repository, 'web');
  assert.equal(result.commands[0].result.exit_code, 0);
});

test('session identity keeps permission interpretation separate from task execution', () => {
  const result = collectActivities([
    { ...base, id: 1, kind: 'worker.started', turnId: 'turn-a', data: {} },
    { ...base, id: 2, kind: 'permission.started', component: 'permission_interpreter', sessionId: 'permission-a', turnId: 'turn-b', data: {} },
    { ...base, id: 3, kind: 'worker.completed', turnId: 'turn-a', data: {} },
  ]);
  assert.equal(result.sessions.length, 2);
  assert.equal(result.sessions[0].turns.size, 1);
  assert.equal(result.permissions.length, 1);
});

test('file reads do not become writes and diagnostic bodies stay literal data', () => {
  const payload = '<script>alert(1)</script>';
  const events = [{ ...base, id: 1, component: 'workspace', source: 'sa', kind: 'workspace.tool.started', data: { name: 'workspace_read', callId: 'read-1', arguments: { repository_id: 'web', path: 'test_app.py' } } }];
  const file = collectActivities(events).files[0];
  assert.equal(file.tool, 'workspace_read');
  assert.equal(file.path, 'test_app.py');
  const diagnostic = normalizeEvent({ ...base, id: 2, source: 'codex_rollout', kind: 'model.request', data: { request: { input: payload } } });
  assert.equal(diagnostic.category, 'model');
  assert.equal(diagnostic.data.request.input, payload);
  assert.equal(diagnostic.sourceLabel, 'Codex Rollout Trace');
});

test('failed tool and turn events expose error state without creating successful results', () => {
  const tool = normalizeEvent({ ...base, id: 1, kind: 'workspace.tool.completed', data: { name: 'workspace_exec', result: { exit_code: 127 } } });
  assert.equal(tool.category, 'error');
  const turn = normalizeEvent({ ...base, id: 2, kind: 'protocol.receive', data: { method: 'turn/completed', params: { turn: { id: 't', status: 'failed' } } } });
  assert.equal(turn.failed, true);
  const killed = normalizeEvent({ ...base, id: 3, kind: 'workspace.tool.completed', data: { name: 'workspace_exec', result: { exit_code: -1 } } });
  assert.equal(killed.failed, true);
});

const workspaceCommand = (id, exitCode) => ({
  ...base, id, source: 'sa', component: 'workspace', kind: 'workspace.tool.completed',
  data: {
    name: 'workspace_exec', callId: `call-${id}`, arguments: { repository_id: 'web', argv: ['python3', '-m', 'unittest'] },
    result: { operationId: `operation-${id}`, status: exitCode === 0 ? 'completed' : 'failed',
      result: { status: exitCode === 0 ? 'completed' : 'failed', exitCode, stdout: 'test output', stderr: exitCode ? 'test failure' : '' } },
  },
});

test('workspace operation envelopes expose failed commands and successful exit zero', () => {
  for (const exitCode of [1, 127, 0]) {
    const event = normalizeEvent(workspaceCommand(1, exitCode));
    assert.equal(event.exitCode, exitCode);
    assert.equal(event.failed, exitCode !== 0);
    assert.equal(event.category, exitCode === 0 ? 'tool' : 'error');
    assert.equal(event.status, exitCode === 0 ? 'completed' : 'failed');
  }
  const withoutExit = workspaceCommand(2, 1);
  delete withoutExit.data.result.result.exitCode;
  assert.equal(normalizeEvent(withoutExit).failed, true);
});

test('transport success cannot replace the workspace execution outcome or exit code', () => {
  const execution = workspaceCommand(1, 127);
  const delivered = { ...base, id: 2, kind: 'tool.result', data: { tool: 'workspace_exec', callId: 'call-1', result: { success: true, status: 'completed' } } };
  const completed = { ...base, id: 3, kind: 'protocol.receive', data: { method: 'item/completed', params: {
    item: { type: 'dynamicToolCall', id: 'call-1', tool: 'workspace_exec', status: 'completed', result: { success: true } },
  } } };
  for (const events of [[execution, delivered, completed], [delivered, execution, completed]]) {
    const { calls, commands } = collectActivities(events);
    assert.equal(calls.length, 1);
    assert.equal(commands.length, 1);
    assert.equal(commands[0].failed, true);
    assert.equal(commands[0].status, 'failed');
    assert.equal(commands[0].exitCode, 127);
    assert.equal(commands[0].result.status, 'failed');
    assert.equal(commands[0].result.result.exitCode, 127);
    assert.equal(commands[0].title, '执行容器命令 · 失败');
    assert.equal(commands[0].id, execution.id);
  }
});

test('command activity rows show nested exit codes including zero', async () => {
  const page = await tracePage([workspaceCommand(1, 1), workspaceCommand(2, 127), workspaceCommand(3, 0)]);
  page.get('tab-commands').click();
  const content = page.get('activity-content').textContent;
  assert.ok(content.includes('exit 1'));
  assert.ok(content.includes('exit 127'));
  assert.ok(content.includes('exit 0'));
  assert.ok(page.get('stat-errors').textContent.startsWith('2 条错误观察'));
  assert.equal(page.get('connection-error').hidden, true);
});

test('canonical task page preserves alias history and deduplicates pagination overlap', async () => {
  const aliasEvent = { ...base, id: 11, taskId: 'draft-task', kind: 'router.completed', data: {} };
  const canonicalEvent = { ...base, id: 12, taskId: 'target-task', kind: 'worker.started', data: {} };
  const paths = [];
  const api = async path => {
    paths.push(path);
    return { taskId: 'target-task', events: [aliasEvent, canonicalEvent], cursor: 12, hasMore: false };
  };
  const page = await readTracePage(api, 'draft-task', 0, { enabled: true, state: 'ready' });
  const merged = mergeTraceEvents([aliasEvent], page.events);
  assert.deepEqual(paths, ['/api/tasks/draft-task/trace?after=0&limit=200']);
  assert.equal(page.taskId, 'target-task');
  assert.deepEqual(merged.map(event => [event.id, event.taskId]), [[11, 'draft-task'], [12, 'target-task']]);
});

test('disabled and unavailable refreshes do not query events or erase already loaded records', async () => {
  const events = [{ ...base, id: 1, kind: 'worker.started', data: {} }];
  const api = async () => { throw new Error('Event endpoint must not be called'); };
  for (const health of [{ enabled: false, state: 'disabled' }, { enabled: false, state: 'unavailable' }, { enabled: true, state: 'unavailable' }, { enabled: true, state: 'closed' }]) {
    assert.equal(traceAvailable(health), false);
    const page = await readTracePage(api, 'task-a', 1, health);
    assert.equal(page, null);
    assert.equal(events.length, 1);
  }
  assert.equal(traceAvailable({ enabled: true, state: 'ready' }), true);
});

test('health description uses capture identity rather than a model session identity', () => {
  const message = healthDescription({ enabled: true, state: 'ready', captureId: 'capture-2', sessionId: 'must-not-use', dropped: 3 });
  assert.ok(message.includes('采集进程：capture-2'));
  assert.ok(message.includes('丢弃：3'));
  assert.ok(!message.includes('must-not-use'));
  assert.ok(healthDescription({ enabled: false, state: 'unavailable' }).includes('状态：不可用'));
});

test('thread usage last is not mistaken for total and permissions remain separate', () => {
  const usage = (sessionId, total, last) => ({ ...base, sessionId, kind: 'protocol.receive', data: { method: 'thread/tokenUsage/updated', params: { tokenUsage: { total: { totalTokens: total }, last: { totalTokens: last } } } } });
  assert.equal(tokenSummary([usage('worker', 1000, 80), usage('worker', 1200, 200), usage('permission', 400, 60)]).total, 1600);
});

test('workspace name fields alone project file operations without protocol observations', () => {
  const readArgs = { repository_id: 'web', path: 'test_app.py' };
  const patchArgs = { repository_id: 'web', path: 'app.py', old_text: 'return value', new_text: 'return value.strip()' };
  const scope = { ...base, component: 'workspace', source: 'sa', sessionId: null };
  const result = collectActivities([
    { ...scope, id: 1, itemId: 'read-1', kind: 'workspace.tool.started', data: { name: 'workspace_read', arguments: readArgs, callId: 'read-1' } },
    { ...scope, id: 2, itemId: 'read-1', kind: 'workspace.tool.completed', data: { name: 'workspace_read', arguments: readArgs, callId: 'read-1', result: { text: 'existing tests' }, durationMs: 7 } },
    { ...scope, id: 3, itemId: 'patch-1', kind: 'workspace.tool.started', data: { name: 'workspace_apply_patch', arguments: patchArgs, callId: 'patch-1' } },
    { ...scope, id: 4, itemId: 'patch-1', kind: 'workspace.tool.completed', data: { name: 'workspace_apply_patch', arguments: patchArgs, callId: 'patch-1', result: { status: 'applied' }, durationMs: 9 } },
  ]);
  assert.equal(result.calls.length, 2);
  assert.deepEqual(result.files.map(event => [event.tool, event.path, event.repository]), [
    ['workspace_read', 'test_app.py', 'web'], ['workspace_apply_patch', 'app.py', 'web'],
  ]);
  assert.equal(result.files[0].title, '读取仓库文件 · 返回结果');
  assert.equal(result.files[1].args.new_text, 'return value.strip()');
});

test('permission session binding and deferred workspace requests retain their meaning', () => {
  const session = normalizeEvent({ ...base, kind: 'permission.session', component: 'permission_interpreter', sessionId: 'permission-1', data: { batchId: 'batch-1' } });
  assert.equal(session.title, '权限会话已关联');
  assert.equal(session.category, 'permission');
  const request = normalizeEvent({ ...base, component: 'workspace', source: 'sa', kind: 'workspace.tool.completed', data: {
    name: 'workspace_request', callId: 'request-1', arguments: { repository_id: 'api', access: 'write', reason: 'repair' },
    status: 'waiting', output: { kind: 'repository', text: '需要写权限' }, durationMs: 2,
  } });
  assert.equal(request.tool, 'workspace_request');
  assert.equal(request.category, 'permission');
  assert.equal(request.status, 'waiting');
  assert.equal(request.failed, false);
});

test('page polling preserves detail tabs and selection, and following moves only with new events', async () => {
  const observed = [
    { ...base, id: 1, kind: 'worker.started', data: {} },
    { ...base, id: 2, kind: 'worker.completed', data: { output: { text: '首次结果' } } },
  ];
  const page = await tracePage(observed);
  const io = page.get('detail-tab-io');
  io.click();
  assert.equal(io.getAttribute('aria-selected'), 'true');
  assert.equal(page.get('detail-id').textContent, '#2');
  const detailRenders = page.get('detail-content').replacements;
  const timelineRenders = page.get('timeline').replacements;
  await page.tick();
  await page.tick();
  assert.equal(io.getAttribute('aria-selected'), 'true');
  assert.equal(page.get('detail-content').getAttribute('aria-labelledby'), 'detail-tab-io');
  assert.equal(page.get('detail-content').replacements, detailRenders);
  assert.equal(page.get('timeline').replacements, timelineRenders);

  page.get('timeline').querySelectorAll('[data-event]').find(button => button.dataset.event === '1').click();
  observed.push({ ...base, id: 3, kind: 'worker.completed', data: { output: { text: '后续结果' } } });
  await page.tick();
  assert.equal(page.get('detail-id').textContent, '#1');
  assert.equal(io.getAttribute('aria-selected'), 'true');
  page.get('follow').click();
  assert.equal(page.get('detail-id').textContent, '#3');
  assert.equal(io.getAttribute('aria-selected'), 'true');
  observed.push({ ...base, id: 4, kind: 'task.reply', data: { text: '继续核对' } });
  await page.tick();
  assert.equal(page.get('detail-id').textContent, '#4');
  assert.equal(io.getAttribute('aria-selected'), 'true');
  assert.equal(page.get('connection-error').hidden, true);
});

test('bare Trace URL reads state and events without an Authorization header or stored key', async () => {
  const page = await tracePage([]);
  assert.ok(page.requests.some(request => request.path === '/api/state'));
  assert.ok(page.requests.some(request => request.path.startsWith('/api/tasks/task-a/trace?')));
  for (const request of page.requests) {
    assert.ok(!Object.keys(request.options.headers || {}).some(name => name.toLowerCase() === 'authorization'));
  }
  assert.deepEqual(page.removedStorage, ['sac-token']);
  assert.equal(page.get('connection-error').hidden, true);
});

test('obsolete key fragments are removed while ordinary Trace anchors are preserved', async () => {
  const legacy = await tracePage([], { hash: '#' + 'a'.repeat(64) });
  assert.deepEqual(legacy.replacedUrls, ['/trace?task=task-a']);
  const anchor = await tracePage([], { hash: '#activities' });
  assert.deepEqual(anchor.replacedUrls, []);
  assert.equal(anchor.get('connection-error').hidden, true);
});

test('forbidden Trace requests explain the rejected origin instead of asking for an access key', async () => {
  const page = await tracePage([], { responseStatus: 403 });
  const message = page.get('connection-error').textContent;
  assert.equal(page.get('connection-error').hidden, false);
  assert.ok(message.includes('请求来源被拒绝'));
  assert.ok(!/密钥|完整.*链接|token/i.test(message));
});

// Run the actual page script against a small DOM surface and deterministic local HTTP data.
// This exercises its event handlers and polling, instead of duplicating their state transitions.
async function tracePage(observed, { hash = '', responseStatus = 200 } = {}) {
  const [html, script] = await Promise.all([
    readFile(new URL('../src/sa_trace/assets/trace.html', import.meta.url), 'utf8'),
    readFile(new URL('../src/sa_trace/assets/trace.js', import.meta.url), 'utf8'),
  ]);
  const matches = (element, selector) => selector.startsWith('[data-')
    ? selector.slice(6, -1).replace(/-([a-z])/g, (_, letter) => letter.toUpperCase()) in element.dataset
    : selector.startsWith('.') && element.className.split(' ').includes(selector.slice(1));
  class Element {
    constructor(tag = 'div') {
      Object.assign(this, { tag, children: [], dataset: {}, attributes: {}, handlers: {}, style: {}, value: '', className: '', scrollTop: 0, scrollHeight: 100, replacements: 0, hidden: false, content: '' });
      this.classList = { toggle() {} };
    }
    set textContent(value) { this.content = String(value); this.children = []; }
    get textContent() { return this.content + this.children.map(child => child.textContent).join(''); }
    setAttribute(name, value) {
      this.attributes[name] = String(value);
      if (name === 'id') this.id = value;
      if (name === 'class') this.className = value;
      if (name.startsWith('data-')) this.dataset[name.slice(5).replace(/-([a-z])/g, (_, letter) => letter.toUpperCase())] = value;
    }
    getAttribute(name) { return this.attributes[name] ?? null; }
    addEventListener(name, callback) { (this.handlers[name] ??= []).push(callback); }
    click() { for (const callback of this.handlers.click || []) callback({ target: this }); }
    focus() {}
    scrollIntoView() {}
    append(...children) { this.children.push(...children.flatMap(child => child.tag === 'fragment' ? child.children : [child])); }
    replaceChildren(...children) { this.children = []; this.content = ''; this.replacements++; this.append(...children); }
    querySelectorAll(selector) { return this.children.flatMap(child => [...(matches(child, selector) ? [child] : []), ...child.querySelectorAll(selector)]); }
  }
  const elements = [...html.matchAll(/<([a-z][a-z0-9]*)\b([^>]*)>/g)].map(([, tag, attributes]) => {
    const element = new Element(tag);
    for (const [, name, value] of attributes.matchAll(/([\w-]+)="([^"]*)"/g)) element.setAttribute(name, value);
    return element;
  });
  const get = id => elements.find(element => element.id === id);
  const document = {
    getElementById: get,
    createElement: tag => new Element(tag),
    createDocumentFragment: () => new Element('fragment'),
    querySelector: selector => elements.find(element => matches(element, selector)),
    querySelectorAll: selector => elements.flatMap(element => [...(matches(element, selector) ? [element] : []), ...element.querySelectorAll(selector)]),
    addEventListener() {}, hidden: false,
  };
  const health = { enabled: true, state: 'ready' };
  const callbacks = [];
  const requests = [], removedStorage = [], replacedUrls = [];
  const flush = async () => { for (let i = 0; i < 8; i++) await new Promise(resolve => setImmediate(resolve)); };
  runInNewContext(script.replace(/^export /gm, ''), {
    document, URL, URLSearchParams, AbortController, Intl, Date,
    location: { pathname: '/trace', search: '?task=task-a', hash, href: 'http://localhost/trace?task=task-a' + hash },
    history: { replaceState(_state, _unused, url) { replacedUrls.push(url); } },
    sessionStorage: {
      getItem() { throw new Error('Trace must not read stored access credentials'); },
      setItem() { throw new Error('Trace must not save access credentials'); },
      removeItem(key) { removedStorage.push(key); },
    },
    setTimeout() { return 1; }, clearTimeout() {}, setInterval(callback) { callbacks.push(callback); },
    fetch: async (path, options) => {
      requests.push({ path, options });
      return { ok: responseStatus === 200, status: responseStatus, json: async () => {
      if (path === '/api/state') return { tasks: [{ id: 'task-a', title: '测试任务', status: 'completed' }], mode: 'demo', trace: health };
      const after = Number(new URL(path, 'http://localhost').searchParams.get('after'));
      return { taskId: 'task-a', events: observed.filter(event => event.id > after), cursor: observed.at(-1)?.id ?? after, hasMore: false, health };
      } };
    },
  });
  await flush();
  return { get, requests, removedStorage, replacedUrls, async tick() { for (const callback of callbacks) callback(); await flush(); } };
}
