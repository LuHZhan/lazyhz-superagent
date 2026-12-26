import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import test from 'node:test';
import { runInNewContext } from 'node:vm';
import { cacheUpdates, compareInputs } from '../src/sa_trace/assets/trace.js';
import { collectPhases, groupMessages, collectActivities, healthDescription, mergeTraceEvents, normalizeEvent, readTracePage, tokenSummary, traceAvailable } from '../src/sa_trace/assets/trace.js';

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
  const workerFailure = { ...base, id: 4, kind: 'worker.failed', data: {} };
  const page = await tracePage([workspaceCommand(1, 1), workspaceCommand(2, 127), workspaceCommand(3, 0), workerFailure]);
  page.get('tab-commands').click();
  const content = page.get('activity-content').textContent;
  assert.ok(content.includes('exit 1'));
  assert.ok(content.includes('exit 127'));
  assert.ok(content.includes('exit 0'));
  assert.equal(page.get('stat-tools').textContent, '3');
  assert.equal(page.get('stat-errors').textContent, '2 次失败');
  page.get('event-search').value = 'does not match';
  page.get('show-tool-events').click();
  assert.equal(page.get('event-search').value, '');
  const toolRows = page.get('timeline').querySelectorAll('[data-event]');
  assert.deepEqual(toolRows.map(row => row.dataset.event), ['1', '2', '3']);
  assert.equal(toolRows[0].querySelectorAll('.event-symbol')[0].className, 'event-symbol error');
  assert.equal(toolRows[2].querySelectorAll('.event-symbol')[0].className, 'event-symbol tool');
  assert.equal(page.get('connection-error').hidden, true);
});

test('tool result filters show one final observation per call and combine with search', async () => {
  const delivered = { ...base, id: 4, kind: 'tool.result', data: { tool: 'workspace_exec', callId: 'call-1', result: { success: true } } };
  const unfinished = { ...base, id: 5, kind: 'workspace.tool.started', data: { name: 'workspace_exec', callId: 'open' } };
  const nativeFailure = { ...base, id: 6, kind: 'protocol.receive', data: { method: 'item/completed', params: {
    item: { id: 'native', type: 'dynamicToolCall', tool: 'codex_tool', status: 'completed', success: false },
  } } };
  const page = await tracePage([workspaceCommand(1, 127), workspaceCommand(2, 0), delivered, unfinished, nativeFailure]);
  const toolFilter = page.get('tool-result-filter');
  assert.ok(toolFilter, 'tool result selector is available');
  page.get('show-tool-events').click();
  const ids = () => page.get('timeline').querySelectorAll('[data-event]').map(row => row.dataset.event);
  toolFilter.value = 'failure';
  toolFilter.handlers.change[0]();
  assert.deepEqual(ids(), ['1', '6']);
  page.get('event-search').value = 'test failure';
  page.get('event-search').handlers.input[0]();
  assert.deepEqual(ids(), ['1']);
  page.get('event-search').value = '';
  toolFilter.value = 'success';
  toolFilter.handlers.change[0]();
  assert.deepEqual(ids(), ['2']);
  page.get('clear-filters').click();
  assert.equal(toolFilter.value, '');
  assert.equal(ids().length, 5);
});

test('processing time removes gaps and counts nested tool execution once', async () => {
  const observed = [
    ['router.started', 0, {}], ['router.completed', 2000, {}],
    ['worker.started', 3000, {}, 'first'], ['worker.ended', 6000, {}, 'first'],
    ['task.waiting', 6000, { questionId: 'q' }], ['task.reply', 96000, { questionId: 'q' }],
    ['task.queued', 96000, { queueId: 'b' }], ['task.claimed', 98000, { queueId: 'b' }],
    ['worker.started', 98000, {}, 'second'],
    ['workspace.tool.started', 99000, { callId: 'a' }, 'second'],
    ['workspace.tool.completed', 100000, { callId: 'a' }, 'second'], ['worker.ended', 102000, {}, 'second'],
  ].map(([kind, at, data, runId], id) => ({ ...base, id: id + 1, kind, at, data, runId: runId ?? 'route' }));
  const page = await tracePage(observed);
  const mode = page.get('timing-mode');
  assert.ok(mode, 'timing mode selector is available');
  assert.equal(page.get('stat-duration').textContent, '1m 42s');
  const laneLabels = () => page.get('timeline-lanes').querySelectorAll('.lane-label').map(lane => lane.textContent);
  const tracks = page.get('phase-tracks');
  assert.deepEqual(laneLabels(), ['SA 分派', 'Worker', '权限流程']);
  assert.equal(tracks.getAttribute('aria-pressed'), 'false');
  const selection = page.get('detail-id').textContent;
  tracks.click();
  assert.deepEqual(laneLabels(), ['SA 分派', 'Worker', '工具', '排队', '等待回复']);
  assert.equal(tracks.getAttribute('aria-pressed'), 'true');
  assert.equal(page.get('detail-id').textContent, selection);
  mode.value = 'processing';
  mode.handlers.change[0]();
  assert.equal(page.get('stat-duration').textContent, '9s');
  assert.equal(page.get('scale-ticks').children.at(-1).textContent, '0:09');
  assert.doesNotMatch(page.get('timeline-lanes').textContent, /等待回复|排队/);
  assert.equal(page.get('timeline-lanes').querySelectorAll('[data-phase="10"]').length, 1);
  assert.equal(page.get('timeline').querySelectorAll('[data-event]').length, observed.length);
  mode.value = 'elapsed';
  mode.handlers.change[0]();
  assert.equal(page.get('scale-ticks').children.at(-1).textContent, '1:42');
  assert.match(page.get('timeline-lanes').textContent, /等待回复/);
  tracks.click();
  assert.deepEqual(laneLabels(), ['SA 分派', 'Worker', '权限流程']);
  assert.equal(page.get('stat-duration').textContent, '1m 42s');
});

test('diagnostic folding preserves the selected event, failures and direct search', async () => {
  const observed = ['model.request', 'model.response', 'model.failed', 'model.request', 'diagnostic.status', 'task.state']
    .map((kind, index) => ({ ...base, id: index + 1, kind, turnId: 'turn-1', data: {} }));
  const page = await tracePage(observed);
  const timeline = page.get('timeline');
  const groupEvents = () => timeline.querySelectorAll('.diagnostic-group').map(group => group.querySelectorAll('[data-event]').map(event => event.dataset.event));
  timeline.querySelectorAll('[data-event="4"]')[0].click();
  page.get('fold-diagnostics').click();
  assert.deepEqual(groupEvents(), [['1', '2']]);
  assert.equal(page.get('detail-id').textContent, '#4');
  assert.equal(timeline.querySelectorAll('[data-event="3"]').length, 1);
  const search = page.get('event-search');
  search.value = 'model.response';
  search.handlers.input[0]();
  assert.deepEqual(groupEvents(), []);
  assert.equal(timeline.querySelectorAll('[data-event="2"]').length, 1);
  search.value = '';
  search.handlers.input[0]();
  page.get('raw-toggle').click();
  assert.deepEqual(groupEvents(), []);
  assert.equal(page.get('fold-diagnostics').disabled, true);
});

test('Trace labels observed LLM interactions separately from orchestration, tools and diagnostics', async () => {
  const observations = [
    { kind: 'router.started', component: 'router' },
    { kind: 'model.request', component: 'router', source: 'deepseek_api' },
    { kind: 'model.response', component: 'router', source: 'deepseek_api' },
    { kind: 'model.failed', component: 'worker', source: 'codex_rollout' },
    { kind: 'model.cancelled', component: 'worker', source: 'codex_rollout' },
    { kind: 'diagnostic.status', component: 'worker', source: 'codex_rollout' },
    { kind: 'task.queued' },
    { kind: 'workspace.tool.started', component: 'workspace', data: { name: 'workspace_exec' } },
    { kind: 'protocol.notification', data: { method: 'item/agentMessage/delta', params: { itemId: 'msg', delta: '完成' } } },
    { kind: 'protocol.notification', data: { method: 'item/completed', params: { item: { id: 'msg', type: 'agentMessage' } } } },
    { kind: 'protocol.notification', data: { method: 'item/reasoning/summaryTextDelta' } },
    { kind: 'protocol.notification', data: { method: 'item/completed', params: { item: { type: 'reasoning' } } } },
    { kind: 'protocol.notification', data: { method: 'thread/tokenUsage/updated' } },
  ].map((event, index) => ({ ...base, sessionId: 'session-1', turnId: 'turn-1', id: index + 1, ...event }));
  const page = await tracePage(observations);
  const timeline = page.get('timeline');
  const events = () => timeline.querySelectorAll('[data-event]');
  const ids = () => events().map(row => Number(row.dataset.event));
  const badges = () => events()
    .filter(row => row.querySelectorAll('.event-llm')[0]?.textContent === 'LLM')
    .map(row => Number(row.dataset.event));

  assert.deepEqual(badges(), [2, 3, 4, 5, 9, 11, 12]);
  const failure = timeline.querySelectorAll('[data-event="4"]')[0];
  assert.match(failure.getAttribute('aria-label'), /LLM/);
  assert.equal(failure.querySelectorAll('.error').length, 1);
  const filter = page.query('[data-kind="llm"]');
  assert.ok(filter, 'LLM filter is available');
  filter.click();
  assert.deepEqual(ids(), [2, 3, 4, 5, 9, 11, 12]);
  page.get('raw-toggle').click();
  assert.deepEqual(ids(), [2, 3, 4, 5, 9, 10, 11, 12]);
  assert.deepEqual(badges(), ids());
  page.get('clear-filters').click();
  assert.equal(ids().length, observations.length);
});

test('Router request details and arrow link the response recorded in the same routing run', async () => {
  const route = { ...base, component: 'router', source: 'sa', sessionId: null };
  const model = { ...route, source: 'deepseek_api', runId: null };
  const observed = [
    { ...route, id: 1, kind: 'router.started' },
    { ...model, id: 2, kind: 'model.request', data: { request: { messages: ['router input'] } } },
  ];
  const page = await tracePage(observed);
  const select = id => page.get('timeline').querySelectorAll(`[data-event="${id}"]`)[0].click();
  const detail = page.get('detail-content');
  const links = () => page.get('timeline').querySelectorAll('[data-model-request]');
  select(2);
  page.get('detail-tab-io').click();
  assert.equal(links().length, 0);
  observed.push(
    { ...model, id: 3, kind: 'model.response', data: { message: { content: 'router output' } } },
    { ...route, id: 4, kind: 'router.completed' },
    { ...model, id: 5, kind: 'model.response', data: { message: { content: 'unpaired response' } } },
  );
  await page.tick();
  assert.match(detail.textContent, /router input.*router output/s);
  assert.doesNotMatch(detail.textContent, /unpaired response/);
  assert.deepEqual(links().map(link => [link.dataset.modelRequest, link.dataset.modelResponse]), [['2', '3']]);
  const [line, head] = links()[0].children;
  assert.match(line.getAttribute('d'), /^M 288 85 H .* Q .* H 288$/);
  assert.equal(head.getAttribute('d'), 'M 292 115 L 288 119 L 292 123');
  assert.equal(head.getAttribute('class'), 'trace-model-arrowhead');
  select(3);
  assert.match(detail.textContent, /router input.*router output/s);
  page.get('detail-tab-json').click();
  assert.doesNotMatch(detail.textContent, /router input/);
  const search = page.get('event-search');
  search.value = '模型请求';
  search.handlers.input[0]();
  assert.equal(links().length, 0);
});

test('Rollout request details match by inference call ID within an execution', async () => {
  const codex = { ...base, source: 'codex_rollout', turnId: 'turn-1' };
  const page = await tracePage([
    { ...codex, id: 1, kind: 'model.request', data: { inferenceCallId: 'a', request: { input: 'first input' } } },
    { ...codex, id: 2, kind: 'model.request', data: { inferenceCallId: 'b', request: { input: 'second input' } } },
    { ...codex, id: 3, kind: 'model.response', data: { inferenceCallId: 'b', response: { output_items: ['second output'] } } },
    { ...codex, id: 4, kind: 'model.cancelled', data: { inferenceCallId: 'a', status: 'cancelled' } },
    { ...codex, id: 5, runId: 'other-run', kind: 'model.response', data: { inferenceCallId: 'a', response: { output_items: ['other output'] } } },
  ]);
  const select = id => page.get('timeline').querySelectorAll(`[data-event="${id}"]`)[0].click();
  const detail = page.get('detail-content');
  select(2);
  page.get('detail-tab-io').click();
  assert.match(detail.textContent, /second input.*second output/s);
  select(1);
  assert.match(detail.textContent, /first input.*cancelled/s);
  assert.doesNotMatch(detail.textContent, /second output|other output/);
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
    status: 'waiting', output: { kind: 'repository_request', text: '需要写权限' }, durationMs: 2,
  } });
  assert.equal(request.tool, 'workspace_request');
  assert.equal(request.category, 'permission');
  assert.equal(request.status, 'pending');
  assert.equal(request.success, true);
  assert.equal(request.failed, false);
});

const requestEvents = (success) => {
  const tool = 'workspace_request', callId = 'request-1';
  const scope = { ...base, turnId: 'turn-1' };
  const output = { kind: 'repository_request', text: '准备工作区' };
  const contentItems = [{ type: 'inputText', text: JSON.stringify({ ...output, status: 'pending' }) }];
  return [
    { ...scope, id: 1, kind: 'workspace.tool.completed', source: 'sa', component: 'workspace', sessionId: null,
      turnId: null, data: { name: tool, callId, status: 'waiting', output } },
    { ...scope, id: 2, kind: 'tool.result', data: { tool, callId, result: { success: true, contentItems } } },
    { ...scope, id: 3, kind: 'protocol.send', data: { method: 'turn/interrupt', params: { turnId: 'turn-1' } } },
    { ...scope, id: 4, kind: 'protocol.receive', data: { method: 'item/completed', params: {
      item: { id: callId, type: 'dynamicToolCall', tool, status: success ? 'completed' : 'failed',
        success, contentItems: success ? contentItems : [] },
    } } },
  ];
};

test('deferred workspace calls stay successful in Trace, with original Codex outcomes in JSON', async () => {
  for (const success of [false, true]) {
    const events = requestEvents(success);
    const page = await tracePage(events);
    assert.equal(page.get('stat-tools').textContent, '1');
    assert.equal(page.get('stat-errors').hidden, true);
    assert.match(page.get('detail-heading').textContent, /等待工作区/);
    assert.match(page.get('detail-content').textContent, /status.*pending.*success.*true/);
    assert.doesNotMatch(page.get('detail-content').textContent, /"success": false/);
    assert.equal(collectActivities(events).calls[0].status, 'pending');
    assert.equal(collectActivities(events).calls[0].success, true);
    page.get('detail-tab-io').click();
    assert.match(page.get('detail-content').textContent, /"status": "pending"/);
    assert.match(page.get('detail-content').textContent, /"success": true/);
    page.get('detail-tab-json').click();
    assert.match(page.get('detail-content').textContent, new RegExp('"success": ' + success));
  }
});

test('failed repository calls still count when there is no matching SA interruption or the call reports an error', async () => {
  const events = requestEvents(false);
  const unrelatedInterrupt = { ...events[2], turnId: 'other-turn' };
  const error = requestEvents(false);
  error[3].data.params.item.contentItems = [{ type: 'inputText', text: 'tool failed' }];
  for (const rows of [[events[0], events[1], unrelatedInterrupt, events[3]], error]) {
    const page = await tracePage(rows);
    assert.equal(page.get('stat-tools').textContent, '1');
    assert.equal(page.get('stat-errors').textContent, '1 次失败');
    assert.equal(collectActivities(rows).calls[0].success, false);
  }
  const denied = normalizeEvent({ ...events[0], data: { name: 'workspace_request', result: { status: 'denied' } } });
  assert.equal(denied.status, 'denied');
  assert.equal(denied.success, true);
});

test('Trace groups stages on the same track and each interval selects its event', async () => {
  const page = await tracePage([
    { ...base, id: 1, kind: 'worker.started', data: {} },
    { ...base, id: 2, at: '2026-12-03T10:00:10Z', kind: 'worker.ended', data: { status: 'returned' } },
    { ...base, id: 3, runId: 'run-b', at: '2026-12-03T10:00:20Z', kind: 'worker.started', data: {} },
    { ...base, id: 4, runId: 'run-b', at: '2026-12-03T10:00:40Z', kind: 'worker.ended', data: { status: 'returned' } },
  ]);
  assert.equal(page.get('appearance').getAttribute('aria-pressed'), 'true');
  page.get('appearance').onclick();
  assert.equal(page.appearance.get('sa-appearance'), 'light');
  const tracks = page.get('timeline-lanes').querySelectorAll('.lane-track');
  assert.equal(tracks.length, 1);
  const intervals = tracks[0].querySelectorAll('[data-phase]');
  assert.equal(intervals.length, 2);
  assert.equal(intervals[0].tag, 'button');
  assert.equal(intervals[0].style.width, '25%');
  assert.equal(intervals[1].style.width, '50%');
  assert.deepEqual(page.get('scale-ticks').children.map(tick => tick.textContent), ['0:00', '0:10', '0:20', '0:30', '0:40']);
  intervals[0].click();
  assert.equal(page.get('detail-id').textContent, '#1');
  intervals[1].click();
  assert.equal(page.get('detail-id').textContent, '#3');
});

test('five Worker runs stay on one track and mixed short and long runs remain selectable', async () => {
  const start = Date.parse(base.at);
  const runs = [[0, 14], [39, 67], [3563, 7], [4335, 7], [4345, 65]];
  const page = await tracePage(runs.flatMap(([offset, duration], i) => {
    const run = { ...base, runId: 'run-' + i, data: {} };
    return [
      { ...run, id: 2 * i + 1, at: start + offset * 1000, kind: 'worker.started' },
      { ...run, id: 2 * i + 2, at: start + (offset + duration) * 1000, kind: 'worker.ended' },
    ];
  }));
  const lanes = page.get('timeline-lanes');
  const tracks = lanes.querySelectorAll('.lane-track');
  assert.equal(tracks.length, 1);
  const marks = tracks[0].querySelectorAll('.lane-mark');
  assert.deepEqual(marks.map(mark => mark.textContent), ['2', '', '2']);
  assert.equal(tracks[0].querySelectorAll('.lane-face').length, 5);
  marks[2].click();
  assert.equal(page.get('phase-group-heading').textContent, '2 次 Worker 执行');
  const items = page.get('phase-group-items').children;
  assert.deepEqual(items.map(item => item.dataset.phase), ['7', '9']);
  items[1].click();
  assert.equal(page.get('detail-id').textContent, '#9');
  page.get('phase-zoom').click();
  assert.deepEqual(lanes.querySelectorAll('[data-phase]').map(item => item.dataset.phase), ['7', '9']);
});

test('short calls cluster by call identity, expand at their real durations, and remain selectable', async () => {
  const start = Date.parse(base.at);
  const call = (id, offset, kind, callId) => ({
    ...base, id, at: start + offset, kind, data: { callId, name: 'workspace_exec' },
  });
  const observed = [
    { ...base, id: 1, kind: 'worker.started', data: {} },
    call(2, 1000, 'workspace.tool.started', 'a'),
    call(3, 1076, 'workspace.tool.completed', 'a'),
    { ...call(4, 1077, 'tool.result', 'a'), data: { callId: 'a', tool: 'workspace_exec' } },
    call(5, 2500, 'workspace.tool.started', 'b'),
    call(6, 3000, 'workspace.tool.failed', 'b'),
    call(7, 300000, 'workspace.tool.started', 'c'),
    call(8, 300050, 'workspace.tool.completed', 'c'),
    { ...base, id: 9, at: start + 600000, kind: 'worker.ended', data: {} },
  ];
  const page = await tracePage(observed);
  const lanes = page.get('timeline-lanes');
  assert.equal(lanes.querySelectorAll('.lane-tick').length, 0);
  assert.equal(page.get('phase-tracks').hidden, false);
  page.get('phase-tracks').click();
  assert.equal(lanes.querySelectorAll('.lane-tick').length, 3);
  const group = lanes.querySelectorAll('.lane-cluster')[0];
  assert.equal(group.textContent, '2');
  assert.equal(page.get('stat-tools').textContent, '3');
  group.click();
  const details = page.get('phase-group-items');
  assert.deepEqual(details.children.map(item => item.dataset.phase), ['2', '5']);
  assert.match(details.textContent, /76 ms/);
  assert.match(details.textContent, /500 ms.*失败/);
  details.children[1].click();
  assert.equal(page.get('detail-id').textContent, '#5');
  page.get('phase-zoom').click();
  assert.equal(lanes.querySelectorAll('.lane-cluster').length, 0);
  assert.equal(lanes.querySelectorAll('[data-phase="7"]').length, 0);
  assert.equal(lanes.querySelectorAll('[data-phase="5"]').length, 1);
  assert.equal(page.get('stat-duration').textContent, '10m 0s');
  page.get('phase-reset').click();
  assert.equal(lanes.querySelectorAll('.lane-cluster')[0].textContent, '2');
});

test('nearby queue intervals share numeric markers without stacking their click targets', async () => {
  const entries = [0, 500, 52000, 76000, 3540000, 3576000, 4370000, 4383000, 4385000];
  const startedAt = Date.parse(base.at);
  const observed = entries.flatMap((offset, i) => {
    const data = { queueId: String(i), stage: i === 0 ? 'route' : 'work' };
    return [
      { ...base, id: 2 * i + 1, at: startedAt + offset, kind: 'task.queued', data },
      { ...base, id: 2 * i + 2, at: startedAt + offset + i + 1, kind: 'task.claimed', data },
    ];
  });
  const page = await tracePage(observed);
  const lanes = page.get('timeline-lanes');
  const clusters = () => lanes.querySelectorAll('.lane-cluster');
  assert.deepEqual(clusters().map(marker => marker.textContent), ['4', '2', '3']);
  assert.equal(lanes.querySelectorAll('.lane-track').length, 1);

  clusters()[0].click();
  assert.equal(page.get('phase-group-heading').textContent, '4 次排队');
  const details = page.get('phase-group-items').children;
  assert.deepEqual(details.map(item => item.dataset.phase), ['1', '3', '5', '7']);
  assert.match(details[0].textContent, /Router.*1 ms/);
  assert.match(details[3].textContent, /Worker.*4 ms/);
  details[3].click();
  assert.equal(page.get('detail-id').textContent, '#7');

  page.get('phase-zoom').click();
  assert.deepEqual(clusters().map(marker => marker.textContent), ['2']);
  assert.equal(lanes.querySelectorAll('.lane-tick').length, 4);
  clusters()[0].click();
  page.get('phase-zoom').click();
  assert.deepEqual(clusters().map(marker => marker.textContent), []);
  assert.equal(lanes.querySelectorAll('.lane-mark').length, 2);
  page.get('phase-reset').click();
  assert.deepEqual(clusters().map(marker => marker.textContent), ['4', '2', '3']);
});

test('nearby permission phases are grouped and zoom into separate duration bars', async () => {
  const startedAt = Date.parse(base.at);
  const observed = [[1000, 24510], [3542000, 8709], [3579000, 21266], [4368000, 5688]]
    .flatMap(([offset, duration], i) => {
      const phase = { ...base, component: 'permission_interpreter', runId: `permission-${i}`, data: {} };
      return [
        { ...phase, id: 2 * i + 1, at: startedAt + offset, kind: 'permission.started' },
        { ...phase, id: 2 * i + 2, at: startedAt + offset + duration, kind: 'permission.completed' },
      ];
    });
  const page = await tracePage(observed);
  const track = page.get('timeline-lanes').querySelectorAll('.lane-track')[0];
  const groups = track.querySelectorAll('.lane-cluster');
  assert.deepEqual(groups.map(marker => marker.textContent), ['2']);
  groups[0].click();
  assert.equal(page.get('phase-group-heading').textContent, '2 次权限解释');
  const details = page.get('phase-group-items').children;
  assert.deepEqual(details.map(item => item.dataset.phase), ['3', '5']);
  assert.match(details[0].textContent, /8\.709 s/);
  assert.match(details[1].textContent, /21\.266 s/);
  page.get('phase-zoom').click();
  const zoomed = page.get('timeline-lanes').querySelectorAll('.lane-track')[0];
  assert.equal(zoomed.querySelectorAll('.lane-cluster').length, 0);
  assert.equal(zoomed.querySelectorAll('.lane-tick').length, 0);
  assert.deepEqual(zoomed.querySelectorAll('[data-phase]').map(item => item.dataset.phase), ['3', '5']);
});

test('live task card uses the task source when its routing event is missing', async () => {
  for (const [source, router] of [['local', '程序分派'], ['coding', 'DeepSeek Router']]) {
    const task = { id: 'task-a', title: '测试任务', status: 'completed', source };
    const page = await tracePage([], { mode: 'live', task });
    assert.equal(page.get('runtime-mode').textContent, 'Codex Worker');
    assert.equal(page.get('sidebar-router').textContent, router);
  }
});

test('task card uses observed backends and groups confirmed file changes by repository', async () => {
  const tool = (id, name, repository, args, result, kind = 'workspace.tool.completed') => ({
    ...base, id, kind, source: 'sa', component: 'workspace',
    data: { name, callId: 'file-' + id, arguments: { repository_id: repository, ...args }, result },
  });
  const observed = [
    { ...base, id: 1, kind: 'router.started', data: { backend: 'DeepSeekRouter' } },
    { ...base, id: 2, kind: 'worker.started', data: { backend: 'CodexWorkerRuntime' } },
    tool(3, 'workspace_read', 'web', { path: 'read-only.py' }, { text: 'read only' }),
    tool(4, 'workspace_apply_patch', 'web', { path: 'failed.py' }, { status: 'failed' }),
    tool(5, 'workspace_apply_patch', 'web', { path: 'pending.py' }, null, 'workspace.tool.started'),
    tool(6, 'workspace_apply_patch', 'web', { path: 'app.py' }, {
      operationId: 'op-6', status: 'completed', result: { changed: true, path: 'app.py' },
    }),
    tool(7, 'workspace_git', 'web', { action: 'diff' }, {
      exitCode: 0, stdout: 'app.py | 2 ++\n .../other.py | 1 +\n 2 files changed',
    }),
    tool(8, 'workspace_git', 'api', { action: 'status' }, {
      exitCode: 0, stdout: 'M src/config.py\n?? build/\n?? src/new.py',
    }),
    { ...base, id: 9, kind: 'protocol.receive', data: { method: 'item/completed', params: {
      item: { id: 'native', type: 'fileChange', status: 'completed', changes: [
        { path: '/workspace/api/native.py', kind: 'update' },
        { path: '/elsewhere/unattributed.py', kind: 'update' },
      ] },
    } } },
  ];
  const page = await tracePage(observed, { mode: 'worker', task: {
    id: 'task-a', title: '实际任务', status: 'running', repositories: [{ repoId: 'web' }, { repoId: 'api' }, { repoId: 'empty' }],
  } });
  assert.equal(page.get('runtime-mode').textContent, 'Codex Worker');
  assert.equal(page.get('sidebar-router').textContent, 'DeepSeek Router');
  assert.equal(page.get('sidebar-task-status').textContent, '执行中');
  const repos = page.get('sidebar-repos').querySelectorAll('.repo-mini');
  const files = repo => repo.querySelectorAll('.repo-mini-file').map(file => [file.textContent, file.title]);
  assert.deepEqual(files(repos[0]), [['other.py', '.../other.py（路径缩写）'], ['app.py', 'app.py']]);
  assert.deepEqual(files(repos[1]), [['native.py', 'native.py'], ['config.py', 'src/config.py'], ['new.py', 'src/new.py']]);
  assert.match(repos[0].textContent, /2 个文件/);
  assert.match(repos[2].textContent, /未记录改动/);
  repos[0].querySelectorAll('.repo-mini-file')[1].click();
  assert.equal(page.get('detail-id').textContent, '#7');
  const reRenders = page.get('sidebar-repos').replacements;
  await page.tick();
  assert.equal(page.get('sidebar-repos').replacements, reRenders);
});

test('Trace task selection filters real states and replaces task-specific records', async () => {
  const longTitle = '【全局走查】分支社区顶部章节详情弹层显示多余按钮';
  const tasks = [
    { id: 'task-a', issue: '4729', title: longTitle, status: 'completed' },
    { id: 'task-b', issue: '4738', title: '检查深链路', status: 'running' },
    { id: 'task-c', issue: '4734', title: '检查上传', status: 'failed' },
    { id: 'task-d', issue: '4741', title: '首页白屏', status: 'queued' },
    { id: 'task-e', issue: '4742', title: '等待复现回复', status: 'waiting' },
    { id: 'task-f', issue: '4743', title: '已暂停核对', status: 'paused' },
  ];
  const page = await tracePage(tasks.map(({ id }, index) => ({ ...base, id: index + 1, taskId: id,
    kind: 'task.state', data: { reason: `只有 ${id} 可见` },
  })), { tasks });
  const list = page.get('trace-task-list');
  const ids = () => list.querySelectorAll('[data-trace-task]').map(row => row.dataset.traceTask);
  assert.equal(ids().length, 6);
  const firstTask = list.querySelectorAll('[data-trace-task="task-a"]')[0];
  assert.equal(firstTask.children[0].textContent, '分支社区顶部章节详情弹层显示多余按钮');
  assert.equal(firstTask.title, longTitle);
  const prior = list.replacements;
  await page.tick();
  assert.equal(list.replacements, prior);
  page.query('[data-task-filter="running"]').click();
  await page.flush();
  assert.deepEqual(ids(), ['task-e', 'task-d', 'task-b']);
  assert.match(list.textContent, /等待回复.*排队中.*执行中/);
  list.querySelectorAll('[data-trace-task="task-b"]')[0].click();
  await page.flush();
  assert.equal(page.get('page-title').textContent, '检查深链路');
  assert.equal(page.get('detail-id').textContent, '#2');
  page.query('[data-task-filter="failed"]').click();
  await page.flush();
  assert.deepEqual(ids(), ['task-c']);
  assert.equal(page.get('detail-id').textContent, '#3');
  assert.equal(page.replacedUrls.at(-1), '/trace?task=task-c');
  page.query('[data-task-filter="completed"]').click();
  await page.flush();
  assert.deepEqual(ids(), ['task-a']);
  assert.equal(page.get('detail-id').textContent, '#1');
  assert.equal(page.get('page-title').textContent, longTitle);
  const search = page.get('trace-task-search');
  search.value = '全局走查';
  search.handlers.input[0]();
  assert.deepEqual(ids(), ['task-a']);
  search.value = '#4734';
  search.handlers.input[0]();
  assert.equal(page.get('trace-task-empty').hidden, false);
  page.query('[data-task-filter="all"]').click();
  await page.flush();
  assert.deepEqual(ids(), ['task-c']);
  assert.equal(page.get('trace-task-empty').hidden, true);
  assert.equal(page.get('detail-id').textContent, '#3');
});

test('rapid Trace task changes discard a delayed response for the previous task', async () => {
  const tasks = ['task-a', 'task-b', 'task-c'].map(id => ({ id, title: id, status: 'completed' }));
  let hold;
  const page = await tracePage(tasks.map(({ id }, index) => ({ ...base, id: index + 1, taskId: id,
    kind: 'task.input', data: { text: id },
  })), { tasks, beforeTrace: id => id === 'task-a' && hold });
  let release;
  hold = new Promise(resolve => { release = resolve; });
  const poll = page.tick();
  const list = page.get('trace-task-list');
  list.querySelectorAll('[data-trace-task="task-b"]')[0].click();
  list.querySelectorAll('[data-trace-task="task-c"]')[0].click();
  release();
  await poll;
  await page.flush();
  assert.equal(page.get('detail-id').textContent, '#3');
  assert.equal(page.replacedUrls.at(-1), '/trace?task=task-c');
  assert.deepEqual(page.get('timeline').querySelectorAll('[data-event]').map(row => row.dataset.event), ['3']);
  assert.equal(page.requests.some(({ path }) => path.startsWith('/api/tasks/task-b/')), false);
});

test('Trace sidebar toggles the icon rail and updates the accessible action', async () => {
  const page = await tracePage([]);
  const button = page.get('trace-sidebar-toggle');
  assert.equal(button.getAttribute('aria-expanded'), 'true');
  button.click();
  assert.equal(button.getAttribute('aria-expanded'), 'false');
  assert.equal(button.getAttribute('aria-label'), '展开左侧面板');
  button.click();
  assert.equal(button.getAttribute('aria-expanded'), 'true');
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

test('clicking an event selects it without expanding inline details', async () => {
  const page = await tracePage([workspaceCommand(1, 0), workspaceCommand(2, 127)]);
  const timeline = page.get('timeline');
  assert.equal(page.get('detail-id').textContent, '#2');
  timeline.querySelectorAll('[data-event="1"]')[0].click();
  assert.equal(page.get('detail-id').textContent, '#1');
  assert.equal(timeline.querySelectorAll('.trace-line-body')[0].hidden, true);
  assert.equal(timeline.querySelectorAll('[data-event-toggle="1"]')[0].getAttribute('aria-expanded'), 'false');
});

test('inline command details follow the same call across polls and keep raw events independent', async () => {
  const command = workspaceCommand(2, 127);
  command.data.callId = 'call-1';
  const start = {
    ...command, id: 1, kind: 'workspace.tool.started',
    data: { name: 'workspace_exec', callId: 'call-1', arguments: command.data.arguments },
  };
  const observed = [start];
  const page = await tracePage(observed);
  const timeline = page.get('timeline');
  const row = () => timeline.querySelectorAll('[data-event="1"]')[0];
  const toggle = () => timeline.querySelectorAll('[data-event-toggle="1"]')[0];
  const preview = () => timeline.querySelectorAll('.trace-line-body')[0];
  page.get('detail-tab-io').click();
  assert.equal(toggle().getAttribute('aria-expanded'), 'false');
  toggle().click();
  assert.equal(toggle().getAttribute('aria-expanded'), 'true');
  row().click();
  assert.equal(toggle().getAttribute('aria-expanded'), 'true');
  assert.match(preview().textContent, /python3 -m unittest/);
  assert.match(preview().textContent, /未记录输出/);
  assert.equal(page.get('detail-id').textContent, '#1');
  assert.equal(page.get('detail-tab-io').getAttribute('aria-selected'), 'true');

  observed.push(command, { ...workspaceCommand(3, 0), runId: 'run-other',
    data: { name: 'workspace_exec', callId: 'call-1', result: { stdout: 'different run' } } });
  await page.tick();
  assert.equal(toggle().getAttribute('aria-expanded'), 'true');
  assert.match(preview().textContent, /test output/);
  assert.match(preview().textContent, /test failure/);
  assert.doesNotMatch(preview().textContent, /different run/);
  assert.equal(page.get('detail-id').textContent, '#1');

  toggle().click();
  assert.equal(toggle().getAttribute('aria-expanded'), 'false');
  assert.equal(preview().hidden, true);
  page.get('raw-toggle').click();
  toggle().click();
  assert.match(preview().textContent, /未记录输出/);
  assert.doesNotMatch(preview().textContent, /test output/);
});

test('automatic polls keep Refresh stable and service a manual refresh queued during polling', async () => {
  const page = await tracePage([]);
  const refresh = page.get('refresh');
  const countStateRequests = () => page.requests.filter(({ path }) => path === '/api/state').length;
  const initialReads = countStateRequests();

  const automatic = page.tick();
  assert.equal(refresh.disabled, false);
  refresh.click();
  await automatic;
  assert.equal(countStateRequests(), initialReads + 1);
  assert.equal(refresh.disabled, false);

  refresh.click();
  assert.equal(refresh.disabled, true);
  await page.tick();
  assert.equal(countStateRequests(), initialReads + 2);
  assert.equal(refresh.disabled, false);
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

function reports(id, sum, sessionId = 'session-a') {
  const last = {inputTokens:100, cachedInputTokens:90, outputTokens:5, totalTokens:105};
  return {...base, id, sessionId, turnId:'turn-1', kind:'protocol.receive', data:{
    method:'thread/tokenUsage/updated', params:{tokenUsage:{last, total:{...last,totalTokens:sum}}}}};
}

function inference(id, call, items) {
  const scope = {...base, source:'codex_rollout', turnId:'turn-1'};
  const token_usage = {input_tokens:100, cached_input_tokens:90, output_tokens:5, total_tokens:105};
  return [
    {...scope,id,kind:'model.request',inputPreview:{count:items.length,items:items.map(key=>({key}))},
      data:{inferenceCallId:call, request:{input:[]}}},
    {...scope,id:id+1,kind:'model.response',data:{inferenceCallId:call,response:{token_usage,output_items:[]}}}
  ];
}

test('用量只关联唯一响应，按会话合并累计快照，不跨会话比较', () => {
  const data = [reports(1,105), reports(2,105),reports(3,105,'b'), ...inference(4,'a',['a'])];
  const {updates,byEvent} = cacheUpdates(data.map(normalizeEvent));
  assert.equal(updates.length,2);
  assert.equal(updates[0].rate,90);
  assert.equal(updates[0].miss,10);
  assert.equal(byEvent.get(2),byEvent.get(4));
  assert.equal(byEvent.get(1).response.id,5);
  assert.equal(updates[1].prev,undefined);
  assert.equal(updates[1].response,undefined);
  for (const extra of [[reports(6,210)],inference(7,'b',['b'])]) {
    const result = cacheUpdates([...data,...extra].map(normalizeEvent));
    assert.equal(result.updates[0].request,undefined);
    assert.match(result.updates[0].reason,/无法唯一匹配/);
  }
});

test('上下文比较保留相同前缀，缺诊断时不推断变化，零输入没有命中率', () => {
  const next = [reports(4,210),...inference(5,'b',['a','c'])].map(e=>({...e,turnId:'turn-2'}));
  const data = [reports(1,105),...inference(2,'a',['a','b']),...next];
  const get = () => cacheUpdates(data.map(normalizeEvent)).updates[1];
  assert.equal(compareInputs(get()).common,1);
  next[1].inputPreview.items.push({key:'d'});
  assert.equal(compareInputs(get()),null);
  Object.assign(next[0].data.params.tokenUsage.last,{inputTokens:0,cachedInputTokens:0});
  assert.equal(get().rate,null);
  delete next[0].data.params.tokenUsage.last.cachedInputTokens;
  assert.equal(get().miss,null);
});

test('权限解析可无 runId，验证角色按 attemptId 归属', () => {
  const data = [reports(1,105),...inference(2,'a',['a'])].map(e=>({...e,runId:null,component:'permission_interpreter'}));
  const step = {...base,id:4,kind:'verification.step.started',data:{attemptId:'run-a',role:'coding_test'}};
  const {updates} = cacheUpdates([...data,step,reports(5,105,'b')].map(normalizeEvent));
  assert.equal(updates[0].request.id,2);
  assert.equal(updates[1].role,'编码测试');
});

test('从原始时间线进入用量明细，缺少诊断时仍能回到原始上报', async () => {
  const page = await tracePage([reports(1,105)]);
  page.get('view-cache').click();
  assert.match(page.get('cache-stats').textContent,/90.00%/);
  assert.match(page.get('cache-detail').textContent,/尚无用量一致/);
  page.get('view-execution').click();
  assert.equal(page.get('execution').hidden,false);
  assert.match(page.get('detail-sub').textContent,/缓存命中率/);
});

// Run the actual page script against a small DOM surface and deterministic local HTTP data.
// This exercises its event handlers and polling, instead of duplicating their state transitions.
async function tracePage(observed, { hash = '', responseStatus = 200, writeClipboard, beforeTrace, onOpenTest, mode = 'demo',
  task = { id: 'task-a', title: '测试任务', status: 'completed' }, tasks = [task] } = {}) {
  const [html, script] = await Promise.all([
    readFile(new URL('../src/sa_trace/assets/trace.html', import.meta.url), 'utf8'),
    readFile(new URL('../src/sa_trace/assets/trace.js', import.meta.url), 'utf8'),
  ]);
  const matches = (element, selector) => {
    const dataAttribute = selector.match(/^\[data-([\w-]+)(?:="([^"]+)")?\]$/);
    if (!dataAttribute) return selector.startsWith('.') && element.className.split(' ').includes(selector.slice(1));
    const [, name, expected] = dataAttribute;
    const value = element.dataset[name.replace(/-([a-z])/g, (_, letter) => letter.toUpperCase())];
    return expected === undefined ? value !== undefined : value === expected;
  };
  class Element {
    constructor(tag = 'div') {
      Object.assign(this, { tag, children: [], dataset: {}, attributes: {}, handlers: {}, style: {}, value: '', className: '', scrollTop: 0, scrollLeft: 0, scrollHeight: 100, clientLeft: 0, clientTop: 0, clientWidth: 600, replacements: 0, hidden: false, disabled: false, content: '' });
      this.classList = { toggle() {} };
    }
    set textContent(value) { this.content = String(value); this.children = []; }
    get textContent() { return this.content + this.children.map(child => child.textContent).join(''); }
    get childNodes() { return this.children; }
    setAttribute(name, value) {
      this.attributes[name] = String(value);
      if (name === 'id') this.id = value;
      if (name === 'class') this.className = value;
      if (name.startsWith('data-')) this.dataset[name.slice(5).replace(/-([a-z])/g, (_, letter) => letter.toUpperCase())] = String(value);
    }
    getAttribute(name) { return this.attributes[name] ?? null; }
    addEventListener(name, callback) { (this.handlers[name] ??= []).push(callback); }
    click() { for (const callback of this.handlers.click || []) callback({ target: this }); }
    focus() {}
    scrollIntoView() {}
    getBoundingClientRect() {
      if (this.className === 'event-llm') {
        const row = this.parentElement.parentElement.getBoundingClientRect();
        return { top: row.top + 10, height: 14, right: 280 };
      }
      const top = Number(this.dataset.event || 0) * 34;
      const height = this.dataset.event ? 34 : 345;
      return { top, height, bottom: top + height, left: 0 };
    }
    append(...children) {
      for (const child of children.flatMap(element => element.tag === 'fragment' ? element.children : [element])) {
        child.parentElement = this;
        this.children.push(child);
      }
    }
    replaceChildren(...children) { this.children = []; this.content = ''; this.replacements++; this.append(...children); }
    querySelectorAll(selector) { return this.children.flatMap(child => [...(matches(child, selector) ? [child] : []), ...child.querySelectorAll(selector)]); }
  }
  const elements = [...html.matchAll(/<([a-z][a-z0-9]*)\b([^>]*)>/g)].map(([, tag, attributes]) => {
    const element = new Element(tag);
    for (const [, name, value] of attributes.matchAll(/([\w-]+)="([^"]*)"/g)) element.setAttribute(name, value);
    return element;
  });
  const get = id => elements.find(element => element.id === id);
  const appearance = new Map([['sa-appearance', 'dark']]);
  const document = {
    documentElement: new Element('html'),
    getElementById: get,
    createElement: tag => new Element(tag),
    createElementNS: (_namespace, tag) => new Element(tag),
    createDocumentFragment: () => new Element('fragment'),
    querySelector: selector => elements.find(element => matches(element, selector)),
    querySelectorAll: selector => elements.flatMap(element => [...(matches(element, selector) ? [element] : []), ...element.querySelectorAll(selector)]),
    addEventListener() {}, hidden: false,
  };
  const health = { enabled: true, state: 'ready' };
  const callbacks = [];
  const requests = [], removedStorage = [], replacedUrls = [];
  const flush = async () => { for (let i = 0; i < 8; i++) await new Promise(resolve => setImmediate(resolve)); };
  const entry = onOpenTest ? script.replace('startTracePage();', 'startTracePage(document, {initialTaskId, onOpenTest});') : script;
  runInNewContext(entry.replace(/^export /gm, ''), {
    initialTaskId: task.id, onOpenTest,
    document, URL, URLSearchParams, AbortController, Intl, Date,
    window: { addEventListener() {} },
    navigator: { clipboard: writeClipboard ? { writeText: writeClipboard } : undefined },
    localStorage: { getItem: k => appearance.get(k), setItem: (k,v) => appearance.set(k,v) },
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
      if (path === '/api/state') return { tasks, mode, trace: health };
      const url = new URL(path, 'http://localhost');
      const id = decodeURIComponent(url.pathname.split('/').at(-2));
      await beforeTrace?.(id);
      const after = Number(url.searchParams.get('after'));
      const events = observed.filter(event => event.taskId === id && event.id > after);
      return { taskId: id, events, cursor: events.at(-1)?.id ?? after, hasMore: false, health };
      } };
    },
  });
  await flush();
  return { get, query: document.querySelector, flush, appearance, requests, removedStorage, replacedUrls, async tick() { for (const callback of callbacks) callback(); await flush(); } };
}

const delta = (id, value, extra = {}) => ({ ...base, id, kind: 'protocol.receive', turnId: 't',
  data: { method: 'item/agentMessage/delta', params: { itemId: 'm', delta: value } }, ...extra });

test('raw JSON copy writes the displayed payload and handles clipboard rejection', async () => {
  const observed = [
    { ...base, id: 1, kind: 'worker.started', data: {}, retention: { redacted: true } },
    { ...base, id: 2, kind: 'worker.completed', data: { output: { text: '当前结果' } } },
  ];
  const copied = [];
  let blocked = false;
  const page = await tracePage(observed, { writeClipboard: async value => {
    if (blocked) throw new Error('Permission denied');
    copied.push(value);
  } });
  assert.equal(page.get('detail-json-actions').hidden, true);
  page.get('timeline').querySelectorAll('[data-event="1"]')[0].click();
  page.get('detail-tab-json').click();
  assert.equal(page.get('detail-json-actions').hidden, false);
  const box = page.get('detail-content').querySelectorAll('.detail-json-box')[0];
  assert.ok(box?.children.includes(page.get('detail-json-actions')));
  page.get('detail-copy-json').click();
  await page.tick();
  assert.deepEqual(copied, [JSON.stringify(observed[0], null, 2)]);
  assert.equal(page.get('detail-copy-status').textContent, '已复制');

  page.get('timeline').querySelectorAll('[data-event="2"]')[0].click();
  assert.equal(page.get('detail-copy-status').textContent, '');
  blocked = true;
  page.get('detail-copy-json').click();
  await page.tick();
  assert.equal(copied.length, 1);
  assert.match(page.get('detail-copy-status').textContent, /复制失败/);
  page.get('detail-tab-summary').click();
  assert.equal(page.get('detail-json-actions').hidden, true);
  assert.equal(page.get('detail-content').querySelectorAll('.detail-json-box').length, 0);
});

test('messages retain identity across pages and use authoritative completion without duplicating text', () => {
  const first = delta(1, '第一', { retention: { redacted: true } });
  const events = mergeTraceEvents([first], [first, delta(2, ' 行'), delta(3, '其他', { sessionId: 's2' }),
    delta(4, '另轮', { turnId: 't2' }), delta(5, '另项', { itemId: 'n' }), delta(6, '?', { turnId: '' }),
    delta(7, '?', { turnId: '' }), delta(8, '', { data: { method: 'item/completed',
      params: { item: { type: 'agentMessage', id: 'm', text: '第一 行。' } } } })]);
  const rows = groupMessages(events.map(normalizeEvent));
  assert.equal(rows.length, 6);
  assert.equal(rows[0].id, 1);
  assert.equal(rows[0].body, '第一 行。');
  assert.equal(rows[0].retention.redacted, true);
  assert.deepEqual(rows[0].members, [1, 2, 8]);
  assert.equal(events.length, 8);
});

test('streaming refreshes selected detail, preserves raw JSON and distinguishes 388 events from one Turn', async () => {
  const observed = [delta(1, '开始')];
  const page = await tracePage(observed);
  page.get('timeline').querySelectorAll('[data-event]')[0].click();
  observed.push(...Array.from({ length: 387 }, (_, i) => delta(i + 2, i === 386 ? '结束' : '字')));
  await page.tick();
  assert.equal(page.get('timeline').querySelectorAll('[data-event]').length, 1);
  assert.match(page.get('detail-content').textContent, /开始字{386}结束/);
  assert.match(page.get('event-count').textContent, /388/);
  assert.match(page.get('turn-count').textContent, /^1 个/);
  page.get('detail-tab-json').click();
  assert.match(page.get('detail-content').textContent, /"id": 388/);
  page.get('raw-toggle').click();
  assert.equal(page.get('timeline').querySelectorAll('[data-event]').length, 388);
  page.get('raw-toggle').click();
  assert.equal(page.get('timeline').querySelectorAll('[data-event]').length, 1);
});

const phases = (rows, task = {}, now = 100) => collectPhases(rows.map(([kind, at, data = {}, runId = 'r'], id) =>
  normalizeEvent({ ...base, id, kind, at, data, runId })), task, now);

test('verification and conversation activity use business records, including failed tests but no duplicate deltas', () => {
  const rows = [
    ['task.accepted', {text:'请验证'}], ['task.reply', {text:'已补充'}],
    ['protocol.receive', {method:'item/agentMessage/delta', params:{delta:'收到'}}],
    ['worker.completed', {output:{text:'收到'}}],
    ['verification.step.finished', {name:'编码测试', status:'failed_execution', repositoryId:'app'}],
    ['verification.vac.report', {criterionId:'AC-2', status:'fail'}],
    ['verification.step.finished', {stepId:'legacy'}],
  ].map(([kind, data], id) => ({...base, kind, data, id}));
  const { chat, tests } = collectActivities(rows);
  assert.deepEqual(chat.map(event => event.body), ['请验证', '已补充', '收到']);
  assert.deepEqual(tests.map(event => event.category), ['error', 'error', 'test']);
  assert.equal(tests[0].repository, 'app');
  assert.match(tests[1].title, /VaC.*AC-2/);
  assert.equal(tests[2].title, 'legacy · 结束');
});

test('Trace 从旧 VaC 报告定位原轮次和验收项，普通节点只定位该节点', async () => {
  const opened = [];
  const page = await tracePage([
    { ...base, id:1, kind:'verification.vac.report', data:{attemptId:'attempt-a',criterionId:'AC-2',status:'pass'} },
    { ...base, id:2, kind:'verification.step.finished', data:{attemptId:'attempt-a',status:'pass'} },
    { ...base, id:3, runId:'run-b', kind:'verification.run.finished', data:{status:'cancelled'} },
  ], {onOpenTest: target => opened.push({...target})});
  for (const id of [1, 2]) {
    page.get('timeline').querySelectorAll(`[data-event="${id}"]`)[0].click();
    page.get('detail-sub').querySelectorAll('.chip').find(b => b.textContent === '查看测试').click();
  }
  assert.deepEqual(opened, [
    {runId:'run-a',attemptId:'attempt-a',criterionId:'AC-2'},
    {runId:'run-a',attemptId:'attempt-a'},
  ]);
});

test('test events can be filtered by repository and failure without losing the activity links', async () => {
  const page = await tracePage([
    { ...base, id:1, kind:'verification.run.started', data:{repositories:['app','api'],status:'running'} },
    { ...base, id:2, kind:'verification.step.finished', data:{repositoryId:'api',status:'pass'} },
    { ...base, id:3, kind:'verification.step.finished', data:{repositoryId:'app',status:'failed_execution'} },
    { ...base, id:4, kind:'task.input', data:{text:'补充文字'} },
  ]);
  const visible = () => page.get('timeline').querySelectorAll('[data-event]').map(el => Number(el.dataset.event));
  page.get('repo-filter').value = 'app';
  page.query('[data-kind="test"]').click();
  assert.deepEqual(visible(), [1,3]);
  page.query('[data-kind="error"]').click();
  assert.deepEqual(visible(), [3]);
  page.get('clear-filters').click();
  assert.equal(page.get('repo-filter').value, '');
  page.get('tab-tests').click();
  assert.match(page.get('activity-content').textContent, /执行异常/);
  page.get('tab-chat').click();
  assert.match(page.get('activity-content').textContent, /补充文字/);
});

test('test durations match the exact run and attempt, including an active device wait', () => {
  const start = 'verification.step.started', end = 'verification.step.finished';
  const step = {name:'编码测试', attemptId:'one'};
  const rows = phases([[start, 0, step, 'old'], [start, 5, step], [end, 12, {...step,status:'fail'}],
    [start, 14, {...step,attemptId:'missing'}], [start, 20, {...step,attemptId:'device'}]],
    {status:'completed',verification:{id:'r',status:'running',steps:[{status:'waiting_device',attemptId:'device'}]}}, 35);
  assert.deepEqual(rows.map(e => e.duration), [null, 7, null, 15]);
  assert.equal(rows[1].failed, true);
  assert.equal(rows[3].running, true);
  const human = {role:'human',attemptId:'review'};
  const [review] = phases([['verification.step.waiting',5,human],[end,18,{...human,status:'cancelled'}]]);
  assert.equal(review.kind, 'human');
  assert.equal(review.duration, 13);
  assert.equal(review.interrupted, true);
});

test('queue, router, overlapping tools and runtime boundaries use their own IDs', () => {
  const result = phases([
    ['task.queued', 0, { queueId: 'a' }], ['task.claimed', 2, { queueId: 'a' }],
    ['router.started', 2], ['router.completed', 5], ['worker.started', 6],
    ['workspace.tool.started', 7, { callId: 'a' }], ['workspace.tool.started', 8, { callId: 'b' }],
    ['workspace.tool.failed', 10, { callId: 'b' }], ['workspace.tool.completed', 15, { callId: 'a' }],
    ['worker.ended', 16], ['worker.completed', 19],
  ]);
  assert.deepEqual(result.map(p => [p.kind, p.duration]), [['queue', 2], ['router', 3], ['worker', 10], ['tool', 8], ['tool', 2]]);
  assert.equal(result[4].failed, true);
});

test('missing, inverted and stale boundaries never turn into fabricated durations', () => {
  const result = phases([['router.completed', 1], ['worker.started', 2, {}, 'stale'],
    ['worker.started', 3], ['workspace.tool.started', 15, { callId: 'a' }],
    ['workspace.tool.completed', 12, { callId: 'a' }]], { status: 'running', runId: 'r' });
  assert.deepEqual(result.map(p => p.duration), [null, null, 97, null]);
  assert.equal(result[2].running, true);
  assert.equal(result[3].invalid, true);
});

test('question and receipt boundaries include thinking while editing sums only reported intervals', () => {
  const result = phases([['task.waiting', 9, { questionId: 'q', questionAt: 5 }],
    ['task.reply', 90, { questionId: 'q', receivedAt: 88 }],
    ['task.editing', 91, { questionId: 'q', intervals: [{ startAt: 12, endAt: 14 }, { startAt: 81, endAt: 84 }] }],
    ['task.waiting', 95, { questionId: 'q2' }]], { status: 'waiting', questionId: 'q2' });
  assert.deepEqual(result.map(p => p.duration), [83, 5, 5]);
  assert.equal(result[1].spans.length, 2);
  assert.equal(result[2].running, true);
});

test('historical question closes Worker and starts only an approximate wait, without inventing typing', () => {
  const result = phases([['worker.started', 10], ['worker.completed', 20, { output: { kind: 'question' } }], ['task.reply', 90]]);
  assert.deepEqual(result.map(p => [p.kind, p.duration]), [['worker', 10], ['wait', 70]]);
  assert.equal(result[1].approximate, true);
});

test('late and repeated question observations retain one wait with the original timestamps', () => {
  const result = phases([['task.reply', 90, { questionId: 'q', receivedAt: 80 }],
    ['task.waiting', 91, { questionId: 'q', questionAt: 10 }],
    ['task.waiting', 92, { questionId: 'q', questionAt: 10 }]]);
  assert.deepEqual(result.map(p => p.spans), [[[10, 80]]]);
});

test('protocol tools provide fallback boundaries without duplicating workspace calls', () => {
  const call = { method: 'item/tool/call', params: { callId: 'a', tool: 'workspace_read' } };
  const rows = [['protocol.receive', 1, call], ['tool.result', 9, { callId: 'a' }]];
  assert.deepEqual(phases(rows).map(p => p.duration), [8]);
  rows.splice(1, 0, ['workspace.tool.started', 2, { callId: 'a' }], ['workspace.tool.completed', 7, { callId: 'a' }]);
  assert.deepEqual(phases(rows).map(p => p.duration), [5]);
});

test('summary shows message text once and keeps identifiers and raw diagnostics accessible', async () => {
  const page = await tracePage([{ ...base, id: 1, kind: 'worker.completed', data: { output: { text: '一次正文' } } }]);
  const content = page.get('detail-content');
  assert.equal(content.textContent.split('一次正文').length, 2);
  assert.equal(content.querySelectorAll('.identifiers').length, 1);
  assert.equal(page.get('collection-status').hidden, true);
  page.get('detail-tab-json').click();
  assert.match(content.textContent, /"text": "一次正文"/);
});
