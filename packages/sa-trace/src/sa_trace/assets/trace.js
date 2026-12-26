// Read-only Trace projection. Missing observations stay unknown; no fixture or execution API is used.
const record = value => value && typeof value === 'object' && !Array.isArray(value) ? value : {};
const text = value => typeof value === 'string' ? value : '';
const stringify = value => typeof value === 'string' ? value : JSON.stringify(value ?? {}, null, 2);
const finite = value => typeof value === 'number' && Number.isFinite(value) && value >= 0 ? value : null;
const short = (value, size = 95) => text(value).length > size ? text(value).slice(0, size) + '…' : text(value);

const sourceNames = { sa: 'SA 业务事件', codex_app_server: 'Codex App Server', codex_rollout: 'Codex Rollout Trace' };
const componentNames = { sa: 'SA 程序', router: 'Router', worker: 'Worker', permission_interpreter: '权限解释', workspace: '工作区' };
const kindNames = {
  'worker.ended': 'Worker 调用结束',
  'task.queued': '进入队列', 'task.claimed': '已领取任务', 'task.waiting': '开始等待回复', 'task.editing': '浏览器观测的编辑活动（估算）',
  'task.accepted': '收到任务输入', 'task.reply': '收到本人答复', 'task.input': '收到后续输入', 'task.state': '任务状态更新',
  'router.started': 'Router 开始分派', 'router.completed': 'Router 已完成分派', 'router.failed': 'Router 分派失败',
  'worker.started': 'Worker 开始执行', 'worker.completed': 'Worker 本轮结束', 'worker.failed': 'Worker 执行失败',
  'worker.session': 'Worker 会话已关联',
  'permission.started': '开始解释权限意图', 'permission.completed': '权限意图已解释', 'permission.failed': '权限解释失败',
  'permission.session': '权限会话已关联',
  'permission.decision': '本人权限决定已记录', 'session.opened': '执行会话已关联', 'session.history': '读取原会话状态',
  'turn.accepted': '执行回合已受理', 'model.request': '模型请求上下文', 'model.response': '模型响应诊断',
  'model.failed': '模型请求失败', 'model.cancelled': '模型请求已取消',
  'thread/start': '建立 Codex 会话', 'thread/resume': '恢复 Codex 会话', 'thread/read': '核对 Codex 会话',
  'turn/start': '提交本轮输入', 'turn/interrupt': '请求中断本轮', 'turn/started': 'Codex 开始本轮执行',
  'turn/completed': 'Codex 本轮执行结束', 'turn/plan/updated': '执行计划更新', 'turn/diff/updated': '文件差异更新',
  'item/agentMessage/delta': 'Worker 消息片段', 'item/reasoning/summaryTextDelta': '已公开的推理摘要',
  'item/reasoning/textDelta': '模型提供的推理文本', 'item/commandExecution/outputDelta': '命令输出片段',
  'thread/tokenUsage/updated': '会话 Token 用量更新', 'item/tool/call': 'Worker 调用工具',
  'item/commandExecution/requestApproval': '命令请求审批', 'item/fileChange/requestApproval': '文件修改请求审批',
  'serverRequest/resolved': '审批请求已处理', 'error': 'Codex 执行错误', 'warning': 'Codex 执行提示',
};
const toolNames = { workspace_list: '列出任务仓库', workspace_read: '读取仓库文件', workspace_apply_patch: '修改仓库文件', workspace_exec: '执行容器命令', workspace_request: '申请仓库权限', workspace_process: '查询或停止容器命令' };
const taskLabels = { queued: '排队中', running: '执行中', waiting: '等待回复', completed: '本轮完成', paused: '已暂停', uncertain: '待核对', failed: '失败' };
const activeTaskStatuses = new Set(['queued', 'running', 'waiting']);
const testLabels = {
  planned: '待验证', skipped: '未测试', running: '执行中', waiting_human: '待验收', pass: '已通过',
  fail: '未通过', failed_execution: '执行异常', verified: '验证完成', failed: '验证失败',
  cancelled: '已中止', inconclusive: '待定', blocked_uncovered: '存在未覆盖项', invalidated: '已失效',
};
function taskResult(task) {
  const plan = task?.status === 'completed' && task.verification;
  if (!plan) return { status: task?.status || '', label: taskLabels[task?.status] || task?.status || '—' };
  const code = plan.steps?.some(step => step.status === 'waiting_human') ? 'waiting_human' : plan.status;
  const status = { verified:'completed', running:'running', failed:'failed', blocked_uncovered:'failed' }[code] || 'waiting';
  return { status, label: testLabels[code] || code };
}

function testTitle(kind, data, status) {
  const name = kind.startsWith('verification.step.') ? text(data.name) || text(data.stepId) || '测试节点'
    : kind === 'verification.vac.report' ? ['VaC 核验', text(data.criterionId)].filter(Boolean).join(' · ') : '测试验证';
  const result = testLabels[status] || status || (kind.endsWith('.started') ? '开始' : '结束');
  return name + ' · ' + result;
}
const modelInteractionKinds = new Set(['model.request', 'model.response', 'model.failed', 'model.cancelled']);
const workerLabels = { CodexWorkerRuntime: 'Codex Worker', DemoWorkerRuntime: '演示 Worker' };
const routerLabels = { DeepSeekRouter: 'DeepSeek Router', LocalRouter: '程序分派', DemoRouter: '演示分派' };
const runtimeBackends = {
  demo: ['DemoWorkerRuntime', 'DemoRouter'],
  worker: ['CodexWorkerRuntime', 'LocalRouter'],
  live: ['CodexWorkerRuntime', 'DeepSeekRouter'],
};

function isLlmEvent(event) {
  return modelInteractionKinds.has(event.kind) || event.method === 'item/agentMessage/delta' ||
    event.method.startsWith('item/reasoning/') || (['item/started', 'item/completed'].includes(event.method) &&
      ['agentMessage', 'reasoning'].includes(event.item.type));
}

function modelCounterparts(events) {
  const attempts = new Map(), routes = new Map(), counterparts = new Map();
  const link = ([request, result, extra]) => {
    if (request?.kind !== 'model.request' || !result || result.kind === 'model.request' || extra) return;
    counterparts.set(request.id, result);
    counterparts.set(result.id, request);
  };
  for (const event of events) {
    const route = routes.get(event.taskId);
    if (event.kind === 'router.started' && event.taskId && event.runId) {
      routes.set(event.taskId, { runId: event.runId, events: [], overlapped: Boolean(route) });
    } else if (route && ['router.completed', 'router.failed'].includes(event.kind) && route.runId === event.runId) {
      if (!route.overlapped) link(route.events);
      routes.delete(event.taskId);
    }
    if (!modelInteractionKinds.has(event.kind)) continue;
    const call = text(event.data.inferenceCallId);
    if (event.source === 'codex_rollout' && call) {
      const key = JSON.stringify([event.taskId, event.component, event.runId, event.sessionId, event.turnId, call]);
      if (!attempts.has(key)) attempts.set(key, []);
      attempts.get(key).push(event);
    } else if (event.source === 'deepseek_api' && event.component === 'router' && route) {
      // Historical Router records are only safe to pair within a complete routing run.
      route.events.push(event);
    }
  }
  for (const attempt of attempts.values()) link(attempt);
  return counterparts;
}

function pendingWorkspaceRequest(event) {
  return { ...event, status: 'pending', success: true, failed: false, category: 'permission',
    title: '申请仓库权限 · 等待工作区', sub: short(event.body || [event.tool, event.repository, 'pending'].filter(Boolean).join(' · ')) };
}

function toolExecutionResult(tool, value) {
  const result = record(value);
  return tool.startsWith('workspace_') && typeof result.operationId === 'string' ? result.result : value;
}

export function normalizeEvent(event) {
  const data = record(event.data);
  const params = record(data.params ?? data);
  const item = record(params.item);
  const method = text(data.method) || text(event.kind);
  const kind = text(event.kind);
  const tool = text(data.tool) || (kind.startsWith('workspace.tool.') ? text(data.name) : '') || text(params.tool) || text(item.tool) || text(item.name);
  const args = record(data.arguments ?? params.arguments ?? item.arguments);
  const result = data.result ?? params.result ?? item.result;
  // WorkspaceTools returns an operation envelope around the executor's actual result.
  // Unwrap only that known contract; ordinary tool results and permission waits stay intact.
  const workspaceResult = tool.startsWith('workspace_') ? record(result) : {};
  const executionResult = record(toolExecutionResult(tool, result));
  const callId = text(data.callId) || text(data.call_id) || text(params.callId) || text(params.call_id) ||
    (['dynamicToolCall', 'mcpToolCall', 'commandExecution', 'fileChange'].includes(item.type) ? text(item.id) : '');
  // A business event's data.threadId identifies its source conversation, not a native Agent session.
  const sessionId = text(event.sessionId) || (kind.startsWith('protocol.')
    ? text(params.threadId) || text(record(params.thread).id)
    : ['session.opened', 'session.history', 'turn.accepted'].includes(kind) ? text(data.sessionId) : '');
  const turnId = text(event.turnId) || text(params.turnId) || text(record(params.turn).id);
  const status = text(workspaceResult.status) || text(executionResult.status) || text(data.status) || text(params.status) || text(item.status) || text(record(params.turn).status);
  const exitCode = executionResult.exit_code ?? executionResult.exitCode ?? record(result).exit_code ?? record(result).exitCode ?? item.exitCode;
  const request = tool === 'workspace_request';
  const requestEnded = request && method === 'item/completed';
  const nativeToolEnded = method === 'item/completed' &&
    ['dynamicToolCall', 'mcpToolCall', 'commandExecution', 'fileChange'].includes(item.type);
  const testing = kind.startsWith('verification.');
  const failed = /(?:failed|error)$/.test(kind) || method === 'error' || status === 'failed' ||
    (testing && ['failed_execution', 'fail', 'blocked_uncovered'].includes(status)) ||
    record(result).success === false || executionResult.success === false || (typeof exitCode === 'number' && exitCode !== 0) ||
    ((nativeToolEnded || requestEnded) && (item.success === false || ['interrupted', 'cancelled', 'aborted', 'terminated'].includes(status)));
  const success = failed ? false : kind === 'workspace.tool.completed' ||
    (nativeToolEnded && (item.success === true || status === 'completed' || exitCode === 0)) ||
    record(result).success === true || executionResult.success === true ? true : undefined;
  let category = event.component === 'router' ? 'router' : 'worker';
  if (event.component === 'sa') category = 'sa';
  if (tool || /(?:tool|commandExecution|fileChange)/i.test(method) || ['dynamicToolCall', 'mcpToolCall', 'commandExecution', 'fileChange'].includes(item.type)) category = 'tool';
  if (kind.startsWith('permission.') || event.component === 'permission_interpreter' || /requestApproval/.test(method) || tool === 'workspace_request') category = 'permission';
  if (event.source === 'codex_rollout' || kind.startsWith('model.')) category = 'model';
  if (testing) category = 'test';
  if (failed) category = 'error';
  let title = kindNames[method] || kindNames[kind] || method || '执行事件';
  if (kind.startsWith('workspace.tool.') || kind === 'tool.result' || method === 'item/tool/call') {
    const phase = /started$/.test(kind) || method === 'item/tool/call' ? '开始' : failed ? '失败' : /completed$/.test(kind) || kind === 'tool.result' ? '返回结果' : '';
    title = `${toolNames[tool] || tool || '工具调用'}${phase ? ' · ' + phase : ''}`;
  } else if (method === 'item/started' || method === 'item/completed') {
    const labels = { agentMessage: 'Worker 消息', reasoning: '已公开的推理内容', plan: '执行计划', commandExecution: '命令执行', fileChange: '文件修改', dynamicToolCall: '工具调用', mcpToolCall: 'MCP 工具调用', contextCompaction: '上下文压缩', collabToolCall: '子 Agent 协作' };
    title = `${labels[item.type] || item.type || '执行项'} · ${method.endsWith('started') ? '开始' : '结束'}`;
  }
  if (requestEnded && failed) title = '申请仓库权限 · 失败';
  if (testing) title = testTitle(kind, data, status);
  const body = text(record(data.output).text) || text(data.text) || text(item.text) || text(params.delta) || text(data.message) || text(data.summary) || text(data.reason);
  const command = text(args.command) || (Array.isArray(args.argv) ? args.argv.map(String).join(' ') : '') || text(item.command) || text(params.command);
  const repository = text(args.repository_id) || text(data.repositoryId) || text(data.repository_id);
  const path = text(args.path) || text(data.path);
  const mapped = { ...event, data, params, item, itemId: text(event.itemId) || text(params.itemId) || text(item.id), method, kind, tool, args, result, exitCode, callId, sessionId, turnId, status, success, failed, category, title, body, command, repository, path,
    sub: short(body || command || [tool, repository, path, status].filter(Boolean).join(' · ') || method),
    role: componentNames[event.component] || text(event.component) || 'SA',
    sourceLabel: sourceNames[event.source] || text(event.source) || '未注明来源',
    timestamp: typeof event.at === 'number' ? event.at : Date.parse(event.at),
  };
  return request && !failed && kind === 'workspace.tool.completed' && status === 'waiting' &&
    record(data.output).kind === 'repository_request' ? pendingWorkspaceRequest(mapped) : mapped;
}

// Only merge positively identified messages. Keep the first ID stable across polls.
export function groupMessages(mapped) {
  const rows = [], groups = new Map();
  for (const event of mapped) {
    const delta = event.method === 'item/agentMessage/delta';
    const boundary = event.item.type === 'agentMessage' && ['item/started', 'item/completed'].includes(event.method);
    if (!(delta || boundary) || !event.sessionId || !event.turnId || !event.itemId) {
      rows.push(event);
      continue;
    }
    const key = JSON.stringify([event.sessionId, event.turnId, event.itemId]);
    let row = groups.get(key);
    if (!row) {
      row = { ...event, body: '', members: [], retention: {}, complete: false };
      groups.set(key, row);
      rows.push(row);
    }
    row.members.push(event.id);
    row.retention.truncated ||= Boolean(event.retention?.truncated || event.data.truncated);
    row.retention.redacted ||= Boolean(event.retention?.redacted);
    if (delta && !row.complete) row.body += text(event.params.delta);
    if (event.method === 'item/completed') {
      row.complete = true;
      if (event.body && (!event.retention?.truncated || !row.body)) row.body = event.body;
    }
    if (event.failed) { row.failed = true; row.category = 'error'; }
  }
  for (const row of groups.values()) {
    row.title = row.role + ' 消息' + (row.complete ? '' : ' · 未见结束');
    row.sub = short(row.body) || '尚无正文';
  }
  return rows;
}

// A tokenUsage.total snapshot replaces the previous snapshot for that session.
// It may include history before Trace was enabled, so it is not labelled task cost.
export function tokenSummary(events) {
  const sessions = new Map();
  for (const raw of events) {
    const event = normalizeEvent(raw);
    if (event.method !== 'thread/tokenUsage/updated' || !event.sessionId) continue;
    const usage = record(event.params.tokenUsage);
    const total = record(usage.total);
    if (finite(total.totalTokens) === null) continue;
    sessions.set(event.sessionId, { total: total.totalTokens, input: finite(total.inputTokens), output: finite(total.outputTokens), cached: finite(total.cachedInputTokens), reasoning: finite(total.reasoningOutputTokens) });
  }
  const values = [...sessions.values()];
  const sum = key => values.length && values.every(value => value[key] !== null) ? values.reduce((value, row) => value + row[key], 0) : null;
  return { sessions: sessions.size, total: sum('total'), input: sum('input'), output: sum('output'), cached: sum('cached'), reasoning: sum('reasoning') };
}

// last 描述单次更新，total 是会话快照。只在两个方向均唯一时关联响应。
function counters(raw) {
  const value = record(raw);
  const input = finite(value.inputTokens), hit = finite(value.cachedInputTokens);
  const known = input !== null && hit !== null && hit <= input;
  return {input, hit:known ? hit : null, output:finite(value.outputTokens), total:finite(value.totalTokens),
    miss:known ? input - hit : null, rate:known && input > 0 ? 100 * hit / input : null};
}

function usageKey(event, values) {
  const scope = [event.taskId, event.component, event.sessionId, event.turnId];
  if (!scope.every(Boolean) || values.some(value => finite(value) === null)) return null;
  return JSON.stringify([event.runId, ...scope, ...values]);
}

export function cacheUpdates(mapped, pairs = modelCounterparts(mapped)) {
  const updates = [], byEvent = new Map(), sessions = new Map(), turns = new Map();
  const responses = new Map(), counts = new Map();
  const testRoles = new Map();
  for (const {kind, data} of mapped) {
    if (kind.startsWith('verification.step.') && data.attemptId) {
      const role = {coding_test:'编码测试', real_test:'VaC 测试', custom:'自定义 Agent'}[data.role];
      if (role) testRoles.set(data.attemptId, role);
    }
  }
  for (const event of mapped) {
    if (event.kind === 'model.response' && event.source === 'codex_rollout') {
      const u = record(record(event.data.response).token_usage);
      const key = usageKey(event, [u.input_tokens, u.cached_input_tokens, u.output_tokens, u.total_tokens]);
      if (key) responses.set(key, responses.has(key) ? null : event);
    }
    if (event.method !== 'thread/tokenUsage/updated' || !event.sessionId) continue;
    const usage = record(event.params.tokenUsage), sum = counters(usage.total);
    const prev = sessions.get(event.sessionId);
    if (prev && sum.total !== null && prev.sum.total === sum.total) {
      prev.duplicates++;
      byEvent.set(event.id, prev);
      continue;
    }
    const last = counters(usage.last);
    const key = usageKey(event, [last.input, last.hit, last.output, last.total]);
    if (key) counts.set(key, (counts.get(key) || 0) + 1);
    const turn = JSON.stringify([event.sessionId, event.turnId]);
    if (event.turnId && !turns.has(turn)) turns.set(turn, turns.size + 1);
    const row = {...last, key, event, sum, prev, n:updates.length + 1, turn:turns.get(turn), duplicates:0,
      role:event.component === 'worker' ? testRoles.get(event.runId) || '编码 Worker' : event.role};
    sessions.set(event.sessionId, row);
    updates.push(row);
    byEvent.set(event.id, row);
  }
  for (const row of updates) {
    const response = responses.get(row.key);
    if (!row.key || !responses.has(row.key)) row.reason = '尚无用量一致的响应诊断，可能尚未导入或未启用采集。';
    else if (!response || counts.get(row.key) !== 1) row.reason = '同一轮内出现多条相同用量，无法唯一匹配。';
    else {
      row.response = response;
      row.request = pairs.get(response.id);
      byEvent.set(response.id, row);
      if (row.request) byEvent.set(row.request.id, row);
      else row.reason = '缺少可唯一关联的请求记录。';
    }
  }
  return {updates, byEvent};
}

function sessionTotals(rows) {
  const latest = new Map(rows.map(r => [r.event.sessionId, r.sum]));
  const sum = field => [...latest.values()].reduce((acc, row) =>
    acc === null || row[field] === null ? null : acc + row[field], 0);
  return {...counters({inputTokens:sum('input'), cachedInputTokens:sum('hit'),
    outputTokens:sum('output'), totalTokens:sum('total')}), sessions:latest.size};
}

function diagnosticItems(event, output = false) {
  if (!event) return null;
  const preview = event.inputPreview;
  if (!output && Array.isArray(preview?.items)) {
    return {items:preview.items, count:preview.count, complete:!preview.continued && preview.items.length === preview.count};
  }
  const data = event.data;
  const items = output ? data.response?.output_items : data.request?.input;
  if (!Array.isArray(items)) return null;
  const complete = !data.truncated && !event.retention?.truncated && !event.retention?.redacted && !data.request?.previous_response_id;
  return {count:items.length, complete, items:items.map(item => {
    const x = record(item);
    const label = [x.type, x.role, x.name].map(text).filter(Boolean).join(' · ') || '内容项';
    let body = '';
    if (x.type === 'message' && ['user','assistant'].includes(x.role) && Array.isArray(x.content)) {
      body = x.content.map(p => text(p?.text)).filter(Boolean).join('\n');
    } else if (['function_call','custom_tool_call'].includes(x.type)) body = text(x.input) || text(x.arguments);
    return {label, body, key:complete && !output ? JSON.stringify(item) : null};
  })};
}

export function compareInputs(row) {
  const before = diagnosticItems(row.prev?.request), after = diagnosticItems(row.request);
  if (!before?.complete || !after?.complete ||
      Boolean(row.request.inputPreview) !== Boolean(row.prev.request.inputPreview)) return null;
  let common = 0;
  while (common < Math.min(before.count, after.count) && before.items[common].key &&
         before.items[common].key === after.items[common].key) common++;
  return {before, after, common};
}

export function traceAvailable(health) {
  return health?.enabled === true && !['unavailable', 'disabled', 'closed'].includes(health.state);
}

export async function readTracePage(api, taskId, after, health) {
  if (!taskId || !traceAvailable(health)) return null;
  const data = await api(`/api/tasks/${encodeURIComponent(taskId)}/trace?after=${after}&limit=200`);
  if (!Array.isArray(data.events)) throw new Error('Trace 数据格式不匹配，请更新后台后重试。');
  const nextCursor = finite(data.cursor);
  if (nextCursor === null || nextCursor < after || (data.hasMore && nextCursor === after)) {
    throw new Error('Trace 分页游标无效，已停止本次追赶以避免重复读取。');
  }
  return data;
}

export function mergeTraceEvents(existing, incoming) {
  const ids = new Set(existing.map(event => event.id));
  // The authenticated endpoint already selects the canonical Task and its aliases.
  // Retain each event's original taskId for inspection instead of filtering aliases out.
  return existing.concat(incoming.filter(event => {
    if (ids.has(event.id)) return false;
    ids.add(event.id);
    return true;
  }));
}

export function healthDescription(health) {
  const stateLabels = { disabled: '关闭', unavailable: '不可用', closed: '已停止', ready: '就绪', starting: '启动中' };
  const parts = ['状态：' + (stateLabels[health.state] || (health.enabled === false ? '关闭' : text(health.state) || '未知')), ...['accepted', 'persisted', 'pending', 'dropped', 'truncated', 'redacted'].map(key => {
    const labels = { accepted: '已接收', persisted: '已落盘', pending: '待写入', dropped: '丢弃', truncated: '截断', redacted: '脱敏' };
    return `${labels[key]}：${finite(health[key]) ?? '—'}`;
  })];
  if (health.captureId) parts.push('采集进程：' + health.captureId);
  if (health.lastError) parts.push('最近错误：' + health.lastError);
  return parts.join(' · ');
}

function isToolCall(event) {
  return Boolean(event.tool || ['commandExecution', 'fileChange', 'dynamicToolCall', 'mcpToolCall'].includes(event.item.type))
    && !['delta', 'outputDelta', 'requestApproval'].some(suffix => event.method.endsWith(suffix));
}

const toolCallKey = event => event.callId
  ? JSON.stringify([event.runId || event.sessionId || '', event.callId])
  : JSON.stringify([event.source, event.id]);

function traceOutput(event, commandEvent) {
  const result = toolExecutionResult(event.tool, event.result);
  const { stdout, stderr, output, error } = record(result);
  if (typeof stdout === 'string' || typeof stderr === 'string') {
    const streams = [['标准输出', text(stdout)], ['标准错误', text(stderr)]].filter(([, value]) => value);
    return streams.length ? streams : [['输出', '（空）']];
  }
  const value = event.item.aggregatedOutput ?? (event.method === 'item/commandExecution/outputDelta' ? event.params.delta : null)
    ?? event.data.error ?? error ?? event.data.output ?? output
    ?? (event.members ? event.body : commandEvent && typeof result !== 'string' ? null : result ?? event.body);
  return value != null && value !== '' ? [['输出', value]] : [];
}

function tracePreview(event, linkedCall) {
  const command = event.command || linkedCall?.command;
  const commandEvent = Boolean(command || event.tool === 'workspace_exec' || event.item.type === 'commandExecution');
  const ownOutput = traceOutput(event, commandEvent);
  const relatedOutput = !ownOutput.length && linkedCall && linkedCall.id !== event.id ? traceOutput(linkedCall, commandEvent) : [];
  const fields = command ? [['命令', command]] : [];
  fields.push(...ownOutput, ...relatedOutput);
  if (commandEvent && fields.length && !ownOutput.length && !relatedOutput.length) fields.push(['输出', '此事件未记录输出。']);
  const outputEvent = relatedOutput.length ? linkedCall : event;
  const result = record(toolExecutionResult(outputEvent.tool, outputEvent.result));
  return { fields, relatedId: relatedOutput.length ? outputEvent.id : null,
    truncated: event.retention?.truncated || event.data.truncated ||
      outputEvent.retention?.truncated || outputEvent.data.truncated || result.truncated };
}

function projectWorkspaceRequests(mapped) {
  const waiting = new Set(), replies = new Map(), interrupts = new Map();
  return mapped.map((event, index) => {
    const turn = event.runId && event.sessionId && event.turnId && JSON.stringify([event.runId, event.sessionId, event.turnId]);
    if (event.kind === 'protocol.send' && event.method === 'turn/interrupt' && turn) interrupts.set(turn, index);
    if (event.tool !== 'workspace_request' || !event.runId || !event.callId) return event;
    const key = toolCallKey(event);
    if (event.kind === 'workspace.tool.completed' && event.status === 'pending') waiting.add(key);
    if (!waiting.has(key) || !turn) return event;
    if (event.kind === 'tool.result' && event.success === true) {
      replies.set(key, { turn, index });
      return pendingWorkspaceRequest(event);
    }
    const reply = replies.get(key);
    if (event.method !== 'item/completed' || reply?.turn !== turn) return event;
    // A controlled interruption can close the native item before it consumes the pending reply.
    const interruptedWithEmptyResult = event.item.status === 'failed' && event.item.success === false &&
      Array.isArray(event.item.contentItems) && !event.item.contentItems.length && interrupts.get(turn) > reply.index;
    return !event.failed || interruptedWithEmptyResult ? pendingWorkspaceRequest(event) : event;
  });
}

export function collectActivities(events) {
  return collectMappedActivities(projectWorkspaceRequests(events.map(normalizeEvent)));
}

function repoGitPaths(event, result) {
  if (event.tool !== 'workspace_git' || result.exitCode !== 0 || typeof result.stdout !== 'string') return [];
  const action = event.args.action;
  if (action === 'diff') {
    return result.stdout.split(/\r?\n/).flatMap(line => {
      const path = line.match(/^\s*(.+?)\s+\|\s+(?:\d+\s*[+-]*|Bin .+|Unmerged)\s*$/)?.[1];
      return path ? [path] : [];
    });
  }
  if (action === 'status') {
    return result.stdout.split(/\r?\n/).flatMap(line => {
      // The Git adapter trims the leading space from the first unstaged status.
      const path = line.match(/^(?:[ MADRCUT]{2}|[MADRCUT]|\?\?) (.+)$/)?.[1];
      return path && !path.replace(/"$/, '').endsWith('/') ? [path] : [];
    });
  }
  return [];
}

function observedRepositoryChanges(mapped, files) {
  const changes = [];
  for (const event of files) {
    if (event.failed || !event.path) continue;
    const result = record(toolExecutionResult(event.tool, event.result));
    const patched = event.tool === 'workspace_apply_patch' &&
      event.kind === 'workspace.tool.completed' && (result.changed === true || result.changed == null && result.status === 'applied');
    const nativeChange = event.item.type === 'fileChange' && event.method === 'item/completed' && event.success === true;
    if (patched || nativeChange) changes.push({ repository: event.repository, path: event.path, eventId: event.id });
  }
  for (const event of mapped) {
    if (event.kind !== 'workspace.tool.completed' || event.failed || event.tool !== 'workspace_git' || !event.repository) continue;
    const result = record(toolExecutionResult(event.tool, event.result));
    for (const path of repoGitPaths(event, result)) changes.push({ repository: event.repository, path, eventId: event.id });
  }
  return changes;
}

function taskRepositories(repositories, changes) {
  const byId = new Map(repositories.filter(repo => repo.repoId).map(repo => [repo.repoId, { ...repo, files: new Map() }]));
  for (const { repository, path, eventId } of changes) {
    let repo = byId.get(repository);
    let name = path;
    // Native events can omit the repository field. An explicit mount prefix is evidence.
    if (!repository) {
      const normalized = path.replaceAll('\\', '/');
      const matches = [];
      for (const entry of byId.values()) {
        const host = text(entry.worktreePath).replaceAll('\\', '/').replace(/\/$/, '');
        const prefix = [`/workspace/${entry.repoId}`, host].find(value => value && normalized.startsWith(value + '/'));
        if (prefix) matches.push({ repo: entry, name: normalized.slice(prefix.length + 1) });
      }
      if (matches.length === 1) ({ repo, name } = matches[0]);
    }
    if (!repo && repository) {
      repo = { repoId: repository, files: new Map() };
      byId.set(repository, repo);
    }
    const previous = repo?.files.get(name);
    if (repo && name && (!previous || eventId > previous.eventId)) repo.files.set(name, { path: name, eventId });
  }
  return [...byId.values()].map(repo => ({ id: repo.repoId, files: [...repo.files.values()].sort((a, b) => a.path.localeCompare(b.path)) }));
}

function collectMappedActivities(mapped) {
  const calls = new Map();
  const files = [];
  const commands = [];
  const permissions = [];
  const sessions = new Map();
  for (const event of mapped) {
    if (event.sessionId) {
      const previous = sessions.get(event.sessionId);
      const turns = previous?.turns || new Set();
      if (event.turnId) turns.add(event.turnId);
      sessions.set(event.sessionId, { ...event, firstEventId: previous?.firstEventId ?? event.id, turns });
    }
    if (event.category === 'permission' || event.kind.startsWith('permission.')) permissions.push(event);
    if (!isToolCall(event)) continue;
    // Business and protocol observations of the same call share runId + callId.
    const key = toolCallKey(event);
    const previous = calls.get(key);
    // A successful protocol response only confirms delivery of the tool result.
    // Keep the observed workspace outcome as the primary record for the activity row.
    const keepExecution = previous && ['workspace.tool.completed', 'workspace.tool.failed'].includes(previous.kind) &&
      (event.kind === 'tool.result' || event.kind.startsWith('protocol.')) &&
      !(previous.status === 'pending' && event.tool === 'workspace_request' && event.failed);
    const primary = keepExecution ? previous : event;
    const secondary = keepExecution ? event : previous;
    const merged = previous ? {
      ...secondary, ...primary, args: Object.keys(primary.args).length ? primary.args : secondary.args,
      tool: primary.tool || secondary.tool, command: primary.command || secondary.command,
      repository: primary.repository || secondary.repository, path: primary.path || secondary.path,
      result: primary.result && secondary.result && typeof primary.result === 'object' && typeof secondary.result === 'object'
        ? { ...secondary.result, ...primary.result } : primary.result ?? secondary.result,
      exitCode: primary.exitCode ?? secondary.exitCode,
      callId: primary.callId || secondary.callId,
    } : event;
    calls.set(key, merged);
  }
  for (const event of calls.values()) {
    if (event.command || event.tool === 'workspace_exec' || event.item.type === 'commandExecution') commands.push(event);
    if (['workspace_read', 'workspace_apply_patch'].includes(event.tool)) files.push(event);
    if (event.item.type === 'fileChange') {
      for (const change of Array.isArray(event.item.changes) ? event.item.changes : []) {
        files.push({ ...event, path: text(change.path), body: text(change.diff), fileAction: text(change.kind) || '修改' });
      }
    }
  }
  const tests = mapped.filter(event => event.kind.startsWith('verification.'));
  const chat = mapped.filter(event => event.body && ['task.accepted', 'task.input', 'task.reply', 'worker.completed'].includes(event.kind));
  return { calls: [...calls.values()], files, commands, permissions, sessions: [...sessions.values()], tests, chat };
}

const stamp = value => typeof value === 'number' ? (Number.isFinite(new Date(value).getTime()) ? value : null)
  : text(value) && Number.isFinite(Date.parse(value)) ? Date.parse(value) : null;
const phaseNames = { router: 'Router', worker: 'Worker', test: '测试验证', human: '人工验收', tool: '工具', permission: '权限解释', queue: '排队', wait: '等待回复', edit: '编辑活动' };
const clusterNames = { ...phaseNames, router: 'SA 分派', worker: 'Worker 执行', tool: '工具调用' };
function clusterCaption(phases) {
  const kind = phases[0].kind;
  if (phases.some(phase => phase.kind !== kind)) return `${phases.length} 个权限流程区间`;
  const name = clusterNames[kind];
  return `${phases.length} 次${/^[A-Za-z]/.test(name) ? ' ' : ''}${name}`;
}

// A missing endpoint is a boundary, never a duration. Only extend a verified open phase.
export function collectPhases(mapped, task = {}, now = Date.now()) {
  const phases = [], open = new Map();
  const endedRuns = new Set(mapped.filter(e => e.kind === 'worker.ended' && e.runId).map(e => e.runId));
  const questions = new Map();
  const workspaceCalls = new Set();
  const callKey = e => JSON.stringify([e.runId || e.sessionId, e.callId || e.itemId]);
  for (const e of mapped) {
    if (e.kind === 'task.waiting' && e.data.questionId && !questions.has(e.data.questionId)) questions.set(e.data.questionId, e);
    if (e.kind.startsWith('workspace.tool.') && (e.callId || e.itemId)) workspaceCalls.add(callKey(e));
  }
  // Older captures used the same observation for Worker completion and a new question.
  const boundaries = [], seenQuestions = new Set();
  for (const e of mapped) {
    // Fast replies may be captured before the persisted question observation.
    const question = questions.get(e.data.questionId);
    if (question && ['task.waiting', 'task.reply', 'permission.decision'].includes(e.kind)) {
      if (!seenQuestions.has(question)) boundaries.push(question);
      seenQuestions.add(question);
      if (e.kind === 'task.waiting') continue;
    }
    boundaries.push(e);
    if (e.kind === 'worker.completed' && e.data.output?.kind === 'question' && !endedRuns.has(e.runId)) {
      boundaries.push({ ...e, kind: 'legacy.question' });
    }
  }
  let legacyQuestion = null;
  for (const e of boundaries) {
    const d = e.data;
    const legacyQuestionStart = e.kind === 'legacy.question';
    if (endedRuns.has(e.runId) && ['worker.completed', 'worker.failed'].includes(e.kind)) continue;
    let kind, identity, first, approximate = false;
    let at = stamp(e.at);
    if (e.kind === 'task.editing') {
      const spans = (Array.isArray(d.intervals) ? d.intervals : []).filter(v =>
        finite(v?.startAt) !== null && finite(v.endAt) !== null && v.endAt >= v.startAt)
        .map(v => [v.startAt, v.endAt]);
      phases.push({ kind: 'edit', label: '编辑活动（估算）', id: e.id, spans,
        start: spans[0]?.[0] ?? null, end: spans.at(-1)?.[1] ?? null,
        duration: spans.length ? spans.reduce((sum, [a, b]) => sum + b - a, 0) : null });
      continue;
    }
    if (['task.queued', 'task.claimed'].includes(e.kind)) {
      kind = 'queue';
      identity = d.queueId || (!('queueId' in d) && d.eventId && [d.sourceInstance, d.eventId]);
      first = e.kind === 'task.queued';
    } else if (['task.waiting', 'task.reply', 'permission.decision'].includes(e.kind) ||
        legacyQuestionStart) {
      if (!d.questionId && e.kind === 'permission.decision') continue;
      kind = 'wait';
      first = e.kind === 'task.waiting' || legacyQuestionStart;
      if (legacyQuestionStart) {
        const matches = (task.messages || []).filter(m => m.role === 'assistant' && m.text && m.text === d.output.text);
        const message = matches.length === 1 ? matches[0] : null;
        if (message && questions.has(message.id)) continue;
        legacyQuestion = message?.id || 'legacy-' + e.id;
        at = stamp(message?.at) ?? at;
      }
      approximate = legacyQuestionStart || (!first && !d.questionId && !!legacyQuestion);
      identity = d.questionId || legacyQuestion;
      if (!legacyQuestionStart) {
        at = stamp(first ? d.questionAt : d.receivedAt) ?? at;
        legacyQuestion = null;
      }
    } else if (['verification.step.started', 'verification.step.waiting', 'verification.step.finished'].includes(e.kind)) {
      kind = d.role === 'human' ? 'human' : 'test';
      first = !e.kind.endsWith('.finished');
      identity = d.attemptId && [e.runId, d.attemptId];
    } else if (/^(router|worker|permission|workspace\.tool)\.(started|ended|completed|failed|cancelled|interrupted|terminated|aborted)$/.test(e.kind)) {
      kind = e.kind.startsWith('workspace.') ? 'tool' : e.kind.split('.')[0];
      first = e.kind.endsWith('.started');
      identity = kind === 'tool' ? (e.callId || e.itemId) && [e.runId, e.callId || e.itemId]
        : e.runId || (kind === 'router' && 'legacy');
    } else if (e.method === 'item/tool/call' || e.kind === 'tool.result') {
      if (workspaceCalls.has(callKey(e))) continue;
      kind = 'tool';
      first = e.method === 'item/tool/call';
      identity = (e.callId || e.itemId) && ['protocol', callKey(e)];
    } else if (['item/started', 'item/completed'].includes(e.method) &&
        ['commandExecution', 'mcpToolCall', 'fileChange'].includes(e.item.type)) {
      if (workspaceCalls.has(callKey(e))) continue;
      kind = 'tool';
      first = e.method === 'item/started';
      identity = e.itemId && [e.sessionId, e.turnId, e.itemId];
    } else continue;
    const key = identity && JSON.stringify([kind, kind === 'wait' || kind === 'queue' ? null : e.taskId, identity]);
    const prior = key && open.get(key);
    // Repeated starts without distinct IDs are ambiguous. Do not pair them by proximity.
    if (first && prior && !approximate) { open.set(key, 'ambiguous'); }
    const pair = !first && prior && prior !== 'ambiguous';
    const queueTarget = kind === 'queue' && { route: 'Router', work: 'Worker' }[d.stage];
    const label = [phaseNames[kind], kind === 'tool' ? e.tool : ['test', 'human'].includes(kind) ? d.name || d.stepId : queueTarget].filter(Boolean).join(' · ');
    const phase = pair ? prior : { kind, id: e.id, label,
      start: null, end: null, approximate, identity, runId: e.runId };
    if (kind === 'tool') phase.callKey = toolCallKey(e);
    if (!pair) phases.push(phase);
    if (first) {
      phase.start = at;
      if (key && (!prior || approximate)) open.set(key, phase);
    } else {
      phase.end = at;
      phase.failed = e.failed || d.status === 'error';
      phase.interrupted = ['test', 'human'].includes(kind) ? d.status === 'cancelled' : /\.(cancelled|interrupted|terminated|aborted)$/.test(e.kind);
      if (pair) open.delete(key);
    }
  }
  const active = new Set([...open.values()].filter(p => p !== 'ambiguous'));
  const lastQueue = phases.filter(p => p.kind === 'queue').at(-1);
  for (const p of phases) {
    if (p.kind === 'edit') continue;
    const matchingRun = task.runId && p.runId === task.runId;
    const current = p.kind === 'wait' ? ['waiting', 'paused'].includes(task.status) && p.identity === task.questionId
      : p.kind === 'queue' ? task.status === 'queued' && lastQueue === p
      : ['test', 'human'].includes(p.kind) ? p.runId === task.verification?.id && task.verification?.status === 'running' &&
        task.verification.steps?.some(step => ['running', 'waiting_device', 'waiting_human'].includes(step.status) && step.attemptId === p.identity[1])
      : task.status === 'running' && matchingRun && p.kind !== 'tool';
    p.running = Boolean(active.has(p) && current && p.start !== null && p.start <= now);
    const end = p.running ? now : p.end;
    p.invalid = p.start !== null && end !== null && end < p.start;
    p.duration = p.start !== null && end !== null && !p.invalid ? end - p.start : null;
    p.spans = p.duration === null ? [] : [[p.start, end]];
  }
  return phases.sort((a, b) => (a.start ?? a.end ?? Infinity) - (b.start ?? b.end ?? Infinity));
}

const TICK_THRESHOLD = 4;

function processingPhases(phases) {
  let elapsed = 0;
  let coveredUntil = -Infinity;
  // Processing phases each have one interval. Keep concurrent work aligned on the same time axis.
  return phases.filter(phase => ['router', 'worker', 'test', 'tool', 'permission'].includes(phase.kind)).map(phase => {
    if (!phase.spans.length) return phase;
    const [actualStart, actualEnd] = phase.spans[0];
    coveredUntil = Math.max(coveredUntil, actualStart);
    const start = elapsed - (coveredUntil - actualStart);
    const end = start + phase.duration;
    elapsed = Math.max(elapsed, end);
    coveredUntil = Math.max(coveredUntil, actualEnd);
    return { ...phase, start, end: phase.running ? null : end, spans: [[start, end]], actualStart, actualEnd };
  });
}

function layoutPhaseMarks(phases, min, max, width, target) {
  if (!width) return [];
  const scale = width / Math.max(1, max - min);
  const position = at => Math.max(0, Math.min(width, (at - min) * scale));
  const bounds = (center, length) => {
    const size = Math.min(width, Math.max(target, length));
    const left = Math.max(0, Math.min(width - size, center - size / 2));
    return [left, left + size];
  };
  const unique = new Set();
  const intervals = [];
  for (const phase of phases) {
    if (!phase.spans.length) continue;
    const [start, end] = phase.spans[0];
    if (end < min || start > max || (end > start && (end === min || start === max))) continue;
    if (phase.callKey) {
      if (unique.has(phase.callKey)) continue;
      unique.add(phase.callKey);
    }
    const x = position(start), size = position(end) - x;
    const [left, right] = bounds(x + size / 2, size);
    intervals.push({ phase, x, size, left, right });
  }
  // Share one click target when intervals collide, keeping their actual positions.
  const marks = [];
  for (const interval of intervals.sort((a, b) => a.left - b.left)) {
    const last = marks.at(-1);
    if (last && interval.left < last.right) {
      last.parts.push(interval);
      last.right = Math.max(last.right, interval.right);
    } else {
      marks.push({ left: interval.left, right: interval.right, parts: [interval] });
    }
  }
  return marks;
}

// The workbench loads these optional assets only when the user opens Trace.
export async function mountTrace(container, taskId, signal, { onReturnToChat, onBrowseTasks, onOpenTest } = {}) {
  const response = await fetch('/trace', { cache: 'no-store', signal });
  if (!response.ok) throw new Error('无法读取 Trace 页面。');
  const markup = await response.text();
  if (signal.aborted) return;
  const page = new DOMParser().parseFromString(markup, 'text/html');
  const app = page.getElementById('trace-app');
  const announcer = page.getElementById('announcer');
  const symbols = page.querySelector('.symbol-library');
  if (!app || !announcer || !symbols) throw new Error('Trace 页面资源版本不一致。');
  const host = document.createElement('div');
  const root = host.attachShadow({ mode: 'open' });
  const css = document.createElement('link');
  css.rel = 'stylesheet';
  css.href = '/trace.css';
  root.append(css, symbols, app, announcer);
  app.querySelector('.trace-sidebar').hidden = true;
  root.getElementById('overview').after(root.getElementById('trace-task-context'));
  if (!taskId) {
    app.dataset.taskListEmpty = 'true';
    const empty = root.getElementById('trace-task-empty');
    empty.textContent = '从任务列表选择一项任务查看 Trace。';
    empty.hidden = false;
  }
  const browse = root.getElementById('trace-browse-tasks');
  browse.hidden = !onBrowseTasks;
  if (onBrowseTasks) browse.addEventListener('click', onBrowseTasks, { signal });
  root.getElementById('appearance').hidden = true;
  const standalone = root.getElementById('standalone-trace');
  standalone.href = taskId ? '/trace?task=' + encodeURIComponent(taskId) : '/trace';
  standalone.hidden = false;
  container.replaceChildren(host);
  return startTracePage(root, { initialTaskId: taskId, signal, onReturnToChat, onOpenTest });
}

function startTracePage(root = document, { initialTaskId, signal, onReturnToChat, onOpenTest } = {}) {
  const embedded = root !== document;
  const $ = id => root.getElementById(id);
  const node = (tag, value = '', className = '') => {
    const element = document.createElement(tag);
    element.textContent = value;
    if (className) element.className = className;
    return element;
  };
  const svgNamespace = 'http://www.w3.org/2000/svg';
  function svg(tag, attrs = {}) {
    const el = document.createElementNS(svgNamespace, tag);
    for (const [key, value] of Object.entries(attrs)) el.setAttribute(key, value);
    return el;
  }
  function traceIcon(name, className = 'trace-icon') {
    if (!document.createElementNS) return null;
    const drawing = svg('svg', { viewBox: '0 0 24 24', class: className, 'aria-hidden': 'true' });
    const definition = $('i-' + name);
    if (definition) drawing.append(...Array.from(definition.childNodes, child => child.cloneNode(true)));
    return drawing;
  }
  function disclosureSummary(label) {
    const summary = node('summary');
    const chevron = traceIcon('chevron', 'trace-icon trace-chevron');
    if (chevron) summary.append(chevron);
    summary.append(node('span', label));
    return summary;
  }
  function marker(event) {
    const type = event.failed ? 'error' : /wait|approval/.test(event.kind) ? 'wait'
      : event.kind === 'worker.completed' ? 'done' : event.category;
    const icon = { router:'trace', worker:'agent', tool:'terminal', permission:'shield', error:'error',
      test:event.status==='running'?'play':'shield', wait:'clock', done:'check', model:'token', task:'user', user:'user' }[type] ?? 'info';
    const symbol = node('span', '', 'event-symbol ' + type);
    symbol.setAttribute('aria-hidden', 'true');
    const drawing = traceIcon(icon);
    if (drawing) symbol.append(drawing);
    return symbol;
  }
  function chart(id, values, bars = false) {
    const target = $(id);
    const signature = JSON.stringify(values);
    if (target.dataset.values === signature) return;
    target.dataset.values = signature;
    if (!document.createElementNS || values.length < 2) { target.replaceChildren(); return; }
    const drawing = svg('svg', { viewBox:'0 0 80 35', role:'img',
      'aria-label':bars ? '最近已上报的会话累计 Token' : '最近已观测阶段时长' });
    const max = Math.max(1, ...values);
    const points = values.map((value, index) => [4 + index * 72 / (values.length - 1), 31 - 25 * value / max]);
    if (bars) {
      for (const [x, y] of points) drawing.append(svg('path', { d:`M ${x} 31 V ${y}`, class:'chart-bar' }));
    } else {
      const path = points.map(point => point.join(' ')).join(' L ');
      drawing.append(svg('path', { d:`M ${path} V 34 H 4 Z`, class:'chart-fill' }), svg('path', { d:'M ' + path }));
    }
    target.replaceChildren(drawing);
  }
  if (!embedded) {
    const hash = location.hash.slice(1);
    // Discard obsolete local access credentials; retain ordinary navigation anchors.
    try { sessionStorage.removeItem('sac-token'); } catch { /* Storage may be disabled. */ }
    if (/^[a-f0-9]{64}$/i.test(hash)) history.replaceState(null, '', location.pathname + location.search);
  }
  let taskId = initialTaskId ?? new URLSearchParams(location.search).get('task') ?? '';
  let rawView = false, identifiersOpen = false, rows = [], projection;
  let tasks = [], events = [], health = {}, cursor = 0, generation = 0, selectedId = null, expandedId = null;
  const taskFilters = Array.from(root.querySelectorAll('[data-task-filter]'));
  let taskFilter = 'all', taskListSignature, tasksLoaded = false;
  let configuredMode = '';
  let category = 'all', detailView = 'summary', activityView = 'files', follow = true;
  let busy = false, manualRefreshPending = false, lastStateRead = 0, evicted = 0, taskMissing = false;
  let timelineSignature, detailSignature, activitySignature, lanesSignature;
  let redrawModelLinks = () => {};
  let lastTimelineEventId = null, detailIdentity = null, detailJson = null;
  const jsonActions = $('detail-json-actions');
  const copyJsonButton = $('detail-copy-json');
  const copyJsonStatus = $('detail-copy-status');
  let phaseRange = null, phaseExtent = [], phaseGroupIds = [], phaseGroup = [], phaseGroupSignature;
  let showAllTracks = false, foldDiagnostics = false;
  let sidebarCollapsed;
  const compactSidebar = globalThis.matchMedia?.('(max-width: 920px)');
  const coarsePointer = globalThis.matchMedia?.('(pointer: coarse)');
  const MAX_EVENTS = 10000;
  const time = at => at != null && Number.isFinite(new Date(at).getTime()) ? new Date(at).toLocaleTimeString('zh-CN', { hour12: false }) : '—';
  const relativeTime = ms => {
    const seconds = Math.floor(Math.max(0, ms) / 1000);
    if (seconds >= 86400) return `${Math.floor(seconds / 86400)}d ${Math.floor(seconds / 3600) % 24}h`;
    return Math.floor(seconds / 60) + ':' + String(seconds % 60).padStart(2, '0');
  };
  const elapsed = milliseconds => {
    if (!Number.isFinite(milliseconds) || milliseconds < 0) return '—';
    const seconds = Math.floor(milliseconds / 1000);
    const hours = Math.floor(seconds / 3600);
    if (hours >= 24) return `${Math.floor(hours / 24)} 天 ${hours % 24} 小时`;
    if (hours) return `${hours} 小时 ${Math.floor(seconds / 60) % 60} 分`;
    return seconds < 60 ? `${seconds}s` : `${Math.floor(seconds / 60)}m ${seconds % 60}s`;
  };
  const number = value => value === null ? '—' : new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 0 }).format(value);

  async function api(path) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 10000);
    try {
      const requestSignal = signal ? AbortSignal.any([signal, controller.signal]) : controller.signal;
      const response = await fetch(path, { cache: 'no-store', signal: requestSignal });
      if (response.status === 403) throw new Error('请求来源被拒绝，请从本机工作台地址直接打开页面。');
      let value;
      try { value = await response.json(); } catch { throw new Error('Trace 接口未返回有效 JSON，请确认连接的是新版 Python 后台。'); }
      if (!response.ok) throw new Error(typeof value.error === 'string' ? value.error : '读取 Trace 失败，稍后自动重试。');
      return value;
    } catch (error) {
      if (controller.signal.aborted) throw new Error('读取 Trace 超时，已保留当前记录，稍后自动重试。');
      throw error;
    } finally {
      clearTimeout(timer);
    }
  }

  function updateTaskLink(id) {
    const url = new URL(embedded ? '/trace' : location.href, location.origin ?? location.href);
    if (id) url.searchParams.set('task', id); else url.searchParams.delete('task');
    if (embedded) $('standalone-trace').href = url.pathname + url.search;
    else history.replaceState(null, '', url.pathname + url.search);
  }

  const eventFilters = ['event-search', 'source-filter', 'session-filter', 'repo-filter', 'tool-result-filter'];
  function chooseTask(id) {
    if (!id || id === taskId) return;
    taskId = id;
    if ($('cache-reader').open) $('cache-reader').close();
    focusedUsage = null;
    panel = 'overview';
    roleFilter = '';
    closedRoles.clear();
    generation++;
    lastStateRead = 0;
    events = [];
    health = {};
    cursor = 0;
    evicted = 0;
    selectedId = expandedId = null;
    lastTimelineEventId = null;
    timelineSignature = detailSignature = activitySignature = lanesSignature = null;
    phaseRange = null;
    phaseGroupIds = [];
    taskMissing = false;
    category = 'all';
    for (const control of root.querySelectorAll('[data-kind]')) control.setAttribute('aria-pressed', String(control.dataset.kind === category));
    for (const id of [...eventFilters, 'activity-search']) $(id).value = '';
    $('timeline').scrollTop = 0;
    updateTaskLink(id);
    $('connection-error').hidden = true;
    $('sync-status').textContent = '正在读取任务轨迹…';
    render();
    void poll();
  }

  async function refreshTasks(requestGeneration) {
    const state = await api('/api/state');
    if (signal?.aborted || requestGeneration !== generation) return;
    tasks = Array.isArray(state.tasks) ? state.tasks : [];
    tasksLoaded = true;
    health = state.trace && typeof state.trace === 'object' ? state.trace : { enabled: false, state: 'unavailable' };
    configuredMode = text(state.mode);
    taskMissing = Boolean(taskId && !tasks.some(task => task.id === taskId));
    lastStateRead = Date.now();
  }

  async function poll() {
    if (busy || signal?.aborted || (embedded && root.host.closest('[hidden]'))) return;
    busy = true;
    const manual = manualRefreshPending;
    manualRefreshPending = false;
    if (manual) {
      lastStateRead = 0;
      $('refresh').disabled = true;
    }
    const requestGeneration = generation;
    try {
      if (Date.now() - lastStateRead > 8000) await refreshTasks(requestGeneration);
      if (signal?.aborted || requestGeneration !== generation) return;
      if (taskId && traceAvailable(health)) {
        let more = false;
        // Catch up without one unbounded request or an overlapping poll.
        for (let page = 0; page < 4; page++) {
          const data = await readTracePage(api, taskId, cursor, health);
          if (signal?.aborted || requestGeneration !== generation) return;
          if (!data) break;
          if (typeof data.taskId === 'string' && data.taskId && data.taskId !== taskId) {
            taskId = data.taskId;
            updateTaskLink(taskId);
          }
          taskMissing = !tasks.some(task => task.id === taskId);
          if (data.events.length) events = mergeTraceEvents(events, data.events);
          if (events.length > MAX_EVENTS) {
            const removed = events.splice(0, events.length - MAX_EVENTS);
            evicted += removed.length;
          }
          health = record(data.health);
          more = Boolean(data.hasMore);
          cursor = data.cursor;
          if (!more) break;
        }
        $('sync-status').textContent = more ? '正在追赶历史记录…' : `已同步 ${time(Date.now())}`;
      } else {
        $('sync-status').textContent = !traceAvailable(health) ? '采集未启用或不可用' : taskMissing ? '任务不存在' : '请选择任务';
      }
      $('connection-error').hidden = true;
      render();
    } catch (error) {
      if (signal?.aborted || requestGeneration !== generation) return;
      $('connection-error').textContent = error instanceof Error ? error.message : '读取失败，稍后自动重试。';
      $('connection-error').hidden = false;
      $('sync-status').textContent = '连接中断 · 已保留当前记录';
    } finally {
      busy = false;
      if (manual) $('refresh').disabled = false;
      if (manualRefreshPending || requestGeneration !== generation) void poll();
    }
  }

  function renderTaskList(selectFirst = false) {
    if (!tasksLoaded) return;
    const query = $('trace-task-search').value.trim().replace(/^#(?=\d)/, '').toLocaleLowerCase();
    const matchesStatus = (task, filter) => filter === 'all' ||
      (filter === 'running' ? activeTaskStatuses.has(task.status) : task.status === filter);
    const entries = tasks.slice().reverse().map(task => ({
      id: task.id, title: task.title || task.id, issue: task.issue, source: task.source, ...taskResult(task),
      lastActivity: Math.max(stamp(task.messages?.at(-1)?.at) ?? 0, stamp(task.verification?.updatedAt) ?? 0),
    }));
    const matching = entries.filter(task => matchesStatus(task, taskFilter) &&
      [task.id, task.title, task.issue, task.source].some(value => String(value ?? '').toLocaleLowerCase().includes(query)));
    matching.sort((left, right) => (right.lastActivity ?? 0) - (left.lastActivity ?? 0));
    if (selectFirst && matching.length && !matching.some(task => task.id === taskId)) {
      chooseTask(matching[0].id);
      return;
    }
    const counts = taskFilters.map(button => entries.filter(task => matchesStatus(task, button.dataset.taskFilter)).length);
    const signature = JSON.stringify([taskId, taskFilter, query, matching, counts]);
    if (taskListSignature === signature) return;
    taskListSignature = signature;
    for (const [index, button] of taskFilters.entries()) {
      button.setAttribute('aria-pressed', String(button.dataset.taskFilter === taskFilter));
      const count = $('trace-task-count-' + button.dataset.taskFilter);
      count.textContent = counts[index] > 99 ? '99+' : counts[index];
      count.title = `${counts[index]} 项`;
    }
    const empty = matching.length === 0;
    const emptyLabel = tasks.length ? '没有匹配的任务。试试更换状态或清空搜索。' : '尚无任务。';
    $('trace-task-count').textContent = `${matching.length} 项`;
    $('trace-task-empty').textContent = emptyLabel;
    $('trace-task-empty').hidden = !empty;
    $('trace-app').dataset.taskListEmpty = String(empty);
    const list = $('trace-task-list');
    const focused = root.activeElement?.dataset.traceTask;
    const fragment = document.createDocumentFragment();
    for (const task of matching) {
      const item = node('li');
      const row = node('button', '', 'trace-task-row');
      row.type = 'button';
      row.dataset.traceTask = task.id;
      row.setAttribute('aria-current', String(task.id === taskId));
      row.title = task.title;
      const status = node('span', '', 'trace-task-status');
      status.dataset.state = task.status || '';
      status.append(node('span', '', 'trace-task-dot'), node('span', task.label));
      const meta = node('span', '', 'trace-task-row-meta');
      if (task.issue) meta.append(node('span', '#' + task.issue, 'mono'));
      meta.append(status);
      if (task.lastActivity !== null) {
        const lastActivity = node('time', time(task.lastActivity));
        lastActivity.dateTime = new Date(task.lastActivity).toISOString();
        lastActivity.title = '最近消息 · ' + new Date(task.lastActivity).toLocaleString('zh-CN');
        meta.append(lastActivity);
      }
      const listTitle = task.title.replace(/^【全局走查】\s*/, '') || task.title;
      row.append(node('strong', listTitle), meta);
      const chevron = traceIcon('chevron');
      if (chevron) row.append(chevron);
      row.addEventListener('click', () => chooseTask(task.id));
      item.append(row);
      fragment.append(item);
    }
    if (empty) fragment.append(node('li', tasks.length ? '没有匹配的任务' : '尚无任务', 'trace-task-list-note'));
    list.replaceChildren(fragment);
    if (focused) Array.from(list.querySelectorAll('[data-trace-task]')).find(row => row.dataset.traceTask === focused)?.focus({ preventScroll: true });
  }

  function updateOptions(id, values, label) {
    const select = $(id);
    const previous = select.value;
    const unique = [...new Set(values.filter(Boolean))];
    if (JSON.stringify(unique) === select.dataset.values) return;
    select.dataset.values = JSON.stringify(unique);
    const options = [node('option', label)];
    options[0].value = '';
    for (const value of unique) {
      const option = node('option', id === 'source-filter' ? sourceNames[value] || value : value);
      option.value = value;
      options.push(option);
    }
    select.replaceChildren(...options);
    if (unique.includes(previous)) select.value = previous;
  }

  function eventRepositories(event) {
    if (event.repository) return [event.repository];
    return event.kind === 'verification.run.started' && Array.isArray(event.data.repositories)
      ? event.data.repositories.filter(id => typeof id === 'string') : [];
  }

  function filteredEvents(mapped) {
    const query = $('event-search').value.trim().toLowerCase();
    const repo = $('repo-filter').value;
    const toolResult = category === 'tool' ? $('tool-result-filter').value : '';
    const results = toolResult && new Set(projection.activities.calls
      .filter(call => toolResult === 'failure' ? call.failed : call.success === true)
      .map(call => call.id));
    return mapped.filter(event => (category === 'all' || event.category === category ||
      category === 'test' && event.kind.startsWith('verification.') ||
      category === 'tool' && isToolCall(event) || category === 'llm' && isLlmEvent(event)) &&
      (!results || results.has(event.id)) &&
      (!$('source-filter').value || event.source === $('source-filter').value) &&
      (!$('session-filter').value || event.sessionId === $('session-filter').value) &&
      (!repo || eventRepositories(event).includes(repo)) &&
      (!query || `${event.title} ${event.body} ${event.sub} ${event.itemId} ${stringify(event.data)}`.toLowerCase().includes(query)));
  }

  function renderHealth() {
    let message;
    let warning = false;
    const globalDrops = finite(health.dropped) ?? 0;
    if (!taskId) message = '请选择任务。此页面只读取 Trace，不会创建或恢复任务。';
    else if (taskMissing) { message = '此任务不在当前后台中，请从列表选择；其他后台的数据不会自动混入。'; warning = true; }
    else if (health.state === 'unavailable') { message = 'Trace 扩展当前不可用或未安装，已停止查询。页面保留已加载记录；任务执行不依赖 Trace。'; warning = true; }
    else if (health.enabled === false || health.state === 'closed') message = '当前后台已关闭 Trace 采集，已停止查询。页面保留已加载记录；任务仍可正常运行。';
    else if (health.lastError || globalDrops > 0) {
      message = `采集存在缺口：本进程全局丢弃 ${globalDrops} 条事件${health.lastError ? `；${health.lastError}` : ''}。不能据此保证本任务记录完整。`;
      warning = true;
    } else if (!events.length) message = '尚无已采集事件。历史任务不会补造记录；后续被实际观察到的执行事件会显示在这里。';
    else message = '';
    if (evicted) { message += ` 本页仅保留最近 ${MAX_EVENTS} 条记录，${evicted} 条较早记录已移出页面；下方统计仅针对当前窗口。`; warning = true; }
    $('collection-status').hidden = !message;
    $('collection-status').textContent = message;
    $('collection-status').classList.toggle('warning', warning);
    $('health-detail').textContent = healthDescription(health);
  }

  function renderTaskCard(task, status) {
    const backend = (kind, fallback) => projection.mapped.findLast(event => event.kind === kind && text(event.data.backend))?.data.backend || fallback;
    const localInLive = configuredMode === 'live' && task?.source === 'local';
    const [fallbackWorker, fallbackRouter] = runtimeBackends[localInLive ? 'worker' : configuredMode] ?? [];
    const worker = backend('worker.started', fallbackWorker);
    const router = backend('router.started', fallbackRouter);
    $('runtime-mode').textContent = workerLabels[worker] || worker || '—';
    $('sidebar-router').textContent = routerLabels[router] || router || '—';
    const state = $('sidebar-task-status');
    state.textContent = status;
    state.dataset.state = task?.status || '';
    const repos = $('sidebar-repos');
    const groups = taskRepositories(task?.repositories ?? [], projection.repositoryChanges);
    const signature = JSON.stringify([taskId, groups]);
    if (repos.dataset.value === signature) return;
    repos.dataset.value = signature;
    const fragment = document.createDocumentFragment();
    for (const repo of groups) {
      const section = node('div', '', 'repo-mini');
      const header = node('div', '', 'repo-mini-head');
      const icon = traceIcon('folder');
      if (icon) header.append(icon);
      const count = node('span', repo.files.length ? `${repo.files.length} 个文件` : '未记录改动', 'repo-mini-count');
      count.dataset.hasChanges = String(repo.files.length > 0);
      header.append(node('span', repo.id, 'mono'), count);
      section.append(header);
      if (repo.files.length) {
        const list = node('ul', '', 'repo-mini-files');
        for (const file of repo.files) {
          const item = node('li');
          const name = file.path.split(/[/\\]/).at(-1);
          const button = node('button', name, 'repo-mini-file');
          button.type = 'button';
          button.title = /^\.{3}[/\\]/.test(file.path) ? `${file.path}（路径缩写）` : file.path;
          button.addEventListener('click', () => {
            selectEvent(file.eventId);
            $('detail-heading').focus({ preventScroll: true });
            $('detail-heading').scrollIntoView({ block: 'nearest' });
          });
          item.append(button);
          list.append(item);
        }
        section.append(list);
      }
      fragment.append(section);
    }
    if (task && !groups.length) fragment.append(node('p', '未记录关联仓库', 'repo-mini muted'));
    repos.replaceChildren(fragment);
  }

  function render() {
    const task = tasks.find(value => value.id === taskId);
    if (!embedded) renderTaskList();
    $('trace-task-context').hidden = !task;
    if (projection?.events !== events) {
      const raw = events.map(normalizeEvent);
      const mapped = projectWorkspaceRequests(raw);
      const activities = collectMappedActivities(mapped);
      const callsByKey = new Map(activities.calls.filter(event => event.callId).map(event => [toolCallKey(event), event]));
      const repositoryChanges = observedRepositoryChanges(mapped, activities.files);
      projection = { events, raw, mapped, grouped: groupMessages(mapped), activities, callsByKey,
        modelCounterparts: modelCounterparts(mapped), repositoryChanges, usage: tokenSummary(events) };
      projection.cache = cacheUpdates(mapped, projection.modelCounterparts);
    }
    const { mapped, activities, usage } = projection;
    const title = task?.title || (taskMissing ? '找不到任务' : '执行轨迹');
    if (!embedded) document.title = `${title} · Trace · LazyHz SuperAgent`;
    $('page-title').textContent = title;
    $('sidebar-task-title').textContent = title;
    $('task-id').textContent = taskId;
    const taskRef = task?.issue ? `${String(task.source || 'SA').toUpperCase()} / ${task.issue}` : taskId;
    $('task-ref').textContent = $('sidebar-task-ref').textContent = taskRef;
    const { label: status, status: state } = taskResult(task);
    $('task-status').textContent = status;
    $('task-status').dataset.state = state;
    $('stat-result').textContent = status;
    $('stat-result').dataset.state = state;
    $('stat-result-caption').textContent = task?.source ? String(task.source).toUpperCase() + ' 任务' : '';
    $('sidebar-event-count').textContent = events.length ? String(events.length) : '';
    $('stat-result-note').hidden = !task?.error;
    $('stat-result-note').textContent = task?.error || '';
    $('sidebar-sessions').textContent = `${activities.sessions.length} 个会话`;
    const turns = new Set(mapped.filter(event => event.sessionId && event.turnId).map(event => JSON.stringify([event.sessionId, event.turnId])));
    $('turn-count').textContent = `${turns.size} 个 Turn`;
    renderTaskCard(task, status);
    $('stat-tools').textContent = mapped.length ? String(activities.calls.length) : '—';
    const errors = activities.calls.filter(event => event.failed).length;
    $('stat-errors').hidden = errors === 0;
    $('stat-errors').textContent = `${errors} 次失败`;
    $('show-tool-events').hidden = activities.calls.length === 0;
    $('stat-tokens').textContent = number(usage.total);
    $('stat-cache').textContent = usage.cached === null ? '缓存用量未上报' : '缓存 ' + number(usage.cached);
    const usageSnapshots = mapped.map(event => finite(record(record(event.params.tokenUsage).total).totalTokens))
      .filter(value => value !== null).slice(-6);
    chart('token-chart', usageSnapshots, true);
    $('stat-token-note').textContent = usage.sessions ? `${usage.sessions} 个会话；输入 ${number(usage.input)} / 输出 ${number(usage.output)} / 缓存 ${number(usage.cached)}` : '未上报，不估算';
    $('stat-token-note').title = '每个会话只取最新累计值；可能包含 Trace 启用前的历史。不代表本任务精确费用或 system/tools/skills 占比。';
    updateOptions('source-filter', mapped.map(event => event.source), '全部来源');
    updateOptions('session-filter', mapped.map(event => event.sessionId), '全部会话');
    updateOptions('repo-filter', mapped.flatMap(eventRepositories), '全部仓库');
    renderHealth();
    renderInsights();
    renderLanes(mapped, task);
    rows = rawView ? projection.raw : projection.grouped;
    const owner = rows.find(row => row.members?.includes(selectedId));
    if (owner) selectedId = owner.id;
    renderTimeline(rows);
    renderDetail(rows);
    renderActivities(activities);
  }

  const pageNames = ['execution', 'cache', 'analysis'];
  const sections = {overview:'用量概览', input:'实际输入', output:'实际输出', changes:'上下文变化'};
  const percent = value => value == null ? '—' : value.toFixed(2) + '%';
  const seq = row => '#' + String(row.n).padStart(2, '0');
  const stat = value => number(value ?? null);
  const inRole = row => !roleFilter || row.role === roleFilter;
  let page = 'execution', panel = 'overview', roleFilter = '', metric = 'rate', sorting = 0;
  let focusedUsage = null, lastInsight, lastUpdateKey;
  const closedRoles = new Set();
  function action(label, click, className = 'cache-link') {
    const button = node('button', label, className);
    button.type = 'button';
    button.addEventListener('click', click);
    return button;
  }
  function switcher(target, options, current, choose) {
    target.replaceChildren(...Object.entries(options).map(([key,label]) => {
      const button = action(label, () => choose(key), 'cache-option');
      button.setAttribute('aria-pressed', String(key === current));
      return button;
    }));
  }
  function headline(...children) {
    const el = node('div', '', 'cache-head');
    el.append(...children);
    return el;
  }
  function openUsage(row, section) {
    if (!inRole(row)) roleFilter = '';
    focusedUsage = row.event.id;
    panel = section;
    closedRoles.delete(row.role);
    $('view-cache').click();
    $('cache-detail').scrollIntoView({block:'nearest'});
  }
  function locateEvent(id) {
    if ($('cache-reader').open) $('cache-reader').close();
    $('view-execution').click();
    if (!filteredEvents(rows).some(row => row.id === id)) $('clear-filters').click();
    selectEvent(id);
    root.querySelector('[data-event="' + id + '"]')?.scrollIntoView({block:'center'});
  }
  function renderInsights() {
    if (page === 'execution' || lastInsight === projection) return;
    const previous = lastInsight;
    lastInsight = projection;
    if (page === 'analysis') {
      const tests = projection.activities.tests;
      $('analysis').replaceChildren(node('h2','测试分析 · ' + tests.length + ' 条验证事件'));
      if (!tests.length) $('analysis').append(node('p','当前没有独立验证记录。Worker 工具调用不能证明测试通过。','empty'));
      for (const event of tests) {
        $('analysis').append(action(time(event.at) + '　' + event.title + '　' + (event.status || '') +
          '　#' + event.id, () => locateEvent(event.id), 'analysis-row'));
      }
      return;
    }
    // 流式消息到达时不要重建用户正在阅读的内容。
    const key = JSON.stringify(projection.cache.updates.map(r =>
      [r.event.id, r.request?.id, r.response?.id, r.role, r.duplicates, r.reason]));
    if (!previous || lastUpdateKey !== key) renderCache();
    lastUpdateKey = key;
  }
  function renderCache() {
    const {updates} = projection.cache;
    $('cache-empty').hidden = Boolean(updates.length);
    $('cache-body').hidden = !updates.length;
    if (!updates.length) return;
    const roles = [...new Set(updates.map(row => row.role))];
    if (!roles.includes(roleFilter)) roleFilter = '';
    const visible = updates.filter(inRole);
    const active = visible.find(row => row.event.id === focusedUsage) || visible.at(-1);
    const total = sessionTotals(visible);
    const cards = [
      ['Token 总量', stat(total.total), '输入 ' + stat(total.input) + ' · 输出 ' + stat(total.output)],
      ['缓存命中率', percent(total.rate), '已缓存 ' + stat(total.hit)],
      ['未缓存输入', stat(total.miss), total.rate == null ? '比例未知' : '占输入 ' + percent(100 - total.rate)],
      ['会话首次观测输入', stat(visible.filter(r => !r.prev).reduce((acc,r) =>
        acc === null || r.input === null ? null : acc + r.input, 0)), total.sessions + ' 个会话 · ' + (roleFilter || '全部角色')],
    ];
    $('cache-stats').replaceChildren(...cards.map(([title,value,note]) => {
      const card = node('article','','stat');
      card.append(node('div',title,'stat-label'),node('div',value,'stat-value'),node('div',note,'stat-note'));
      return card;
    }));
    switcher($('cache-roles'), Object.fromEntries(['',...roles].map(k => [k,k || '全部角色'])), roleFilter,
      key => {roleFilter = key; renderCache();});
    switcher($('cache-modes'), {rate:'命中率',miss:'未缓存输入'}, metric,
      key => {metric = key; renderCache();});
    renderTrend(visible, active);
    renderUsage(active, visible);
    renderGroups(visible, active);
  }
  function renderTrend(visible, active) {
    const axis = $('cache-chart'), plot = node('div','','cache-points');
    axis.replaceChildren(plot);
    const max = metric === 'rate' ? 100 : Math.max(1,...visible.map(row => row.miss || 0));
    $('cache-key').replaceChildren(node('span','● 会话内更新','cache-link'),node('span','　● 首次观测','cache-first'),node('span','　'+visible.length+' 条更新'));
    const drawing = svg('svg',{viewBox:'0 0 100 100',preserveAspectRatio:'none','aria-hidden':'true'});
    plot.append(drawing);
    for (let i = 0; i <= 4; i++) {
      const label = node('span',metric === 'rate' ? i*25+'%' : stat(Math.round(i*max/4)),'cache-grid');
      label.style.bottom = i*25+'%';
      plot.append(label);
    }
    let previous;
    const stride = Math.ceil(visible.length / (axis.clientWidth < 400 ? 6 : 12));
    visible.forEach((row,i) => {
      const x = visible.length === 1 ? 50 : i*100/(visible.length-1);
      const label = node('span',String(row.n),'cache-axis');
      label.style.left = x+'%';
      if (i%stride === 0) plot.append(label);
      if (row[metric] == null) {previous = null; return;}
      const y = row[metric]*100/max;
      if (previous && row.prev === previous.row) {
        const path = 'M '+previous.x+' '+(100-previous.y)+' L '+x+' '+(100-y);
        drawing.append(svg('path',{d:path+' V 100 H '+previous.x+' Z',class:'cache-area'}),
          svg('path',{d:path,class:'cache-line'}));
      }
      const dot = action('', () => { focusedUsage = row.event.id; renderCache(); }, 'cache-dot' + (!row.prev?' first':''));
      dot.title = seq(row)+' · '+row.role+' · '+(metric==='rate'?percent(row.rate):stat(row.miss)+' Token');
      dot.setAttribute('aria-label',dot.title);
      dot.setAttribute('aria-pressed',String(active === row));
      dot.style.left = x+'%'; dot.style.bottom = y+'%';
      plot.append(dot);
      previous = {row,x,y};
    });
  }
  function renderGroups(visible, active) {
    const table = $('cache-rows'), roles = [...new Set(visible.map(row=>row.role))];
    table.replaceChildren();
    const show = (r, field) => {
      focusedUsage = r.event.id;
      panel = field;
      renderCache();
      $('cache-detail').scrollIntoView({block:'nearest'});
    };
    function addRow(data, name, row) {
      const tr = node('tr','',row ? (row===active?'selected':'update') : 'group');
      const left = node('td');
      left.append(name);
      tr.append(left);
      for (const field of ['input','hit','miss','output']) {
        const cell = node('td');
        if (row && ['input','output'].includes(field)) {
          const link = action(stat(data[field]), () => show(row,field));
          link.setAttribute('aria-label',seq(row)+' '+sections[field]+' '+stat(data[field]));
          cell.append(link);
        } else cell.textContent = stat(data[field]);
        tr.append(cell);
      }
      const value = node('td');
      if (data.rate !== null) {
        const meter = node('progress');
        meter.max = 100; meter.value = data.rate;
        value.append(meter);
      }
      value.append(node('span',percent(data.rate)));
      tr.append(value);
      table.append(tr);
    }
    for (const role of roles) {
      const group = visible.filter(r=>r.role===role), closed = closedRoles.has(role);
      const toggle = action((closed?'▸ ':'▾ ')+role+'　'+group.length+' 条', () => {
        if (closed) closedRoles.delete(role); else closedRoles.add(role);
        renderGroups(visible,active);
      },'cache-group');
      toggle.setAttribute('aria-expanded',String(!closed));
      addRow(sessionTotals(group),toggle);
      if (closed) continue;
      if (sorting) group.sort((a,b) => a.miss===null ? Number(b.miss!==null) : b.miss===null ? -1 : sorting*(a.miss-b.miss));
      for (const row of group) {
        const label = seq(row)+'　'+time(row.event.at)+(row.turn?' · Turn '+row.turn:'');
        addRow(row,action(label,()=>show(row,panel),'cache-label'),row);
      }
    }
    $('cache-count').textContent = sessionTotals(visible).sessions+' 个会话 · '+visible.length+
      ' 条更新 · 已合并 '+visible.reduce((n,r)=>n+r.duplicates,0)+' 条重复上报';
    $('cache-expand').textContent = roles.some(role=>closedRoles.has(role))?'展开全部':'收起全部';
    $('cache-sort').textContent = '未缓存输入 '+(sorting===0?'↕':sorting===1?'↑':'↓');
  }
  function valuesLine(pairs) {
    const line = node('div','','cache-values');
    for (const [label,value] of pairs) {
      const item = node('div');
      item.append(node('span',label), node('b',value));
      line.append(item);
    }
    return line;
  }
  function renderUsage(row, visible) {
    const box = $('cache-detail'), dialog = $('cache-reader'), index = visible.indexOf(row);
    const zoom = action(dialog.open?'收起':'放大', () => {
      if (dialog.open) dialog.close();
      else { dialog.append(box); dialog.showModal(); zoom.textContent = '收起'; }
    });
    const nav = node('div','','cache-nav');
    nav.append(zoom);
    for (const step of [-1,1]) {
      const adjacent = visible[index+step];
      const next = action(step<0?'‹':'›', () => {focusedUsage=adjacent.event.id; renderCache();}, 'cache-step');
      next.setAttribute('aria-label',step<0?'上一条':'下一条');
      next.disabled = !adjacent;
      nav.append(next);
    }
    const tabs = node('div','','cache-switch');
    switcher(tabs, sections, panel, value => {panel = value; renderUsage(row,visible);});
    const content = node('div','','cache-content');
    content.tabIndex = 0;
    box.replaceChildren(headline(node('h2','用量详情 · '+seq(row)), nav),
      headline(node('span',row.role+(row.turn?' · Turn '+row.turn:'')), node('time',time(row.event.at))),tabs,content);
    const event = panel === 'output' ? row.response : panel === 'overview' ? row.event : row.request;
    if (panel === 'overview') {
      const meter = node('progress','','cache-meter');
      meter.max = 100; meter.value = row.rate ?? 0; meter.hidden = row.rate === null;
      let delta = row.prev ? '上次命中率 '+percent(row.prev.rate) : '会话首次观测';
      if (row.rate !== null && row.prev?.rate != null) {
        const diff = row.rate-row.prev.rate;
        delta += '　'+(diff>=0?'↑ ':'↓ ')+Math.abs(diff).toFixed(2)+' 个百分点';
      }
      content.append(node('span','本次命中率','cache-tip'), node('strong',percent(row.rate),'cache-rate'),meter,
        valuesLine([['输入总量',stat(row.input)],['已缓存',stat(row.hit)],['未缓存',stat(row.miss)]]),
        node('p',delta,'cache-note'));
      if (row.reason) content.append(node('p',row.reason,'cache-tip'));
    } else renderContext(content,row);
    const caption = panel==='overview' ? '输出 '+stat(row.output)+' Token' :
      text(row.request?.inputPreview?.model || row.request?.data.model || row.request?.data.request?.model) || '客户端记录';
    const target = event || row.event;
    box.append(headline(node('span',caption),action('查看事件 #'+target.id+' ↗',()=>locateEvent(target.id))));
  }
  function appendEntries(parent, items, offset, newItems, autoOpen) {
    items.forEach((item,i) => {
      const card = node('details','',newItems?'cache-entry added':'cache-entry');
      const title = text(item.label).replace('custom_tool_call_output','工具返回').replace('custom_tool_call','工具调用')
        .replace('message · user','用户消息').replace('message · assistant','Worker 消息')
        .replace('message · developer','开发者指令').replace('additional_tools','工具定义');
      let body = text(item.body);
      if (body.startsWith('{"kind":"result"')) {
        try { body = text(JSON.parse(body)?.text) || body; } catch { /* 截断的 JSON 原样展示。 */ }
      }
      card.append(disclosureSummary((offset+i+1)+'　'+title+(newItems?'　新增':'')),
        node('pre',body || '仅显示条目类型，正文未保留或已省略。'));
      card.open = Boolean(item.body && (autoOpen===true || autoOpen===i));
      parent.append(card);
    });
  }
  function renderContext(content,row) {
    const output = panel==='output', changes = panel==='changes';
    const event = output ? row.response : row.request;
    const data = diagnosticItems(event,output);
    if (!data) {
      content.append(node('p',row.reason || '诊断正文不可用或超过采集上限。请查看原事件。','cache-note'));
      return;
    }
    const comparison = !output && compareInputs(row);
    const diff = row.input!==null && row.prev?.input!=null ? row.input-row.prev.input : null;
    content.append(headline(node('b',(output?'响应':'请求')+' #'+event.id+' · '+data.count+' 项'),
      node('span',stat(output?row.output:row.input)+' Token')));
    if (changes && comparison) {
      const {common,before,after} = comparison;
      content.append(node('p',seq(row.prev)+' → '+seq(row)+'　同一会话 · 输入 '+before.count+' → '+after.count+' 项','cache-tip'),
        valuesLine([['相同前缀项',stat(common)],[common===before.count?'追加项':'后续项',stat(after.count-common)],
          ['输入 Token 变化',diff===null?'—':(diff>0?'+':'')+diff.toLocaleString('zh-CN')]]),
        node('p','本次未缓存 '+stat(row.miss)+' Token。输入项变化与缓存统计独立计算，无法定位实际命中的文字。','cache-note'));
      if (common<before.count) {
        const removed = node('details','','cache-prior');
        removed.append(disclosureSummary('上次从第 '+(common+1)+' 项起的内容 · '+(before.count-common)+' 项'));
        appendEntries(removed,before.items.slice(common),common,false,false);
        content.append(removed);
      }
    } else if (changes) {
      content.append(node('p',row.prev?'相邻请求不完整或格式不同，无法可靠比较。':'该会话首次观测，无上一条可比较。','cache-note'));
    }
    content.append(node('p',output?'模型消息与工具调用节选。执行结果见后续输入。':
      '客户端输入节选。图片、敏感内容及部分正文已省略，长内容可能截断。','cache-tip'));
    if (!data.complete) content.append(node('p','记录不完整、已脱敏或含续传引用，仅展示可用内容。','cache-tip'));
    const common = comparison?.common || 0;
    const retained = node('details','','cache-prior');
    if (common) {
      retained.append(disclosureSummary('与 '+seq(row.prev)+' 相同的前 '+common+' 项'));
      appendEntries(retained,data.items.slice(0,common),0,false,false);
      if (!changes) content.append(retained);
    }
    const fresh = data.items.slice(common);
    const appended = comparison && common===comparison.before.count;
    if (comparison) content.append(node('b',(appended?'追加输入':'本次后续内容')+' · '+fresh.length+' 项'));
    appendEntries(content,fresh,data.count-data.items.length+common,appended,
      output || (changes && fresh.length<=3) ? true : fresh.findIndex(item=>item.body && !item.label.includes('additional_tools')));
    if (changes && common) content.append(retained);
  }
  $('cache-reader').addEventListener('close', () => {
    $('cache-columns').append($('cache-detail'));
    if (page==='cache') renderCache();
  });
  $('cache-sort').addEventListener('click',()=>{sorting = sorting===0 ? -1 : sorting===-1 ? 1 : 0; renderCache();});
  $('cache-expand').addEventListener('click',()=>{
    const roles = projection.cache.updates.filter(inRole).map(row=>row.role);
    if (roles.some(role=>closedRoles.has(role))) closedRoles.clear();
    else roles.forEach(role=>closedRoles.add(role));
    renderCache();
  });
  bindTabs('[data-insight]', button => {
    page = button.dataset.insight;
    for (const name of pageNames) $(name).hidden = page!==name;
    for (const id of ['fold-diagnostics','filter-toggle','follow']) $(id).hidden = page!=='execution';
    lastInsight = null;
    if (page==='execution') {
      lanesSignature = timelineSignature = null;
      render();
    } else renderInsights();
  });

  function renderLanes(mapped, task) {
    const now = Date.now();
    const processing = $('timing-mode').value === 'processing';
    const observed = collectPhases(mapped, traceAvailable(health) ? task : { messages: task?.messages }, now);
    // One editing event can contain several independently selectable intervals.
    const phases = processing ? processingPhases(observed) : observed.flatMap(phase =>
      phase.spans.length <= 1 ? phase : phase.spans.map(([start, end], index) => ({
        ...phase, intervalId: phase.id + '-' + index, start, end, duration: end - start, spans: [[start, end]],
      })));
    const axis = $('scale-ticks');
    const width = axis.clientWidth;
    const target = coarsePointer?.matches ? 44 : 24;
    const signature = JSON.stringify([taskId, processing, phases, phaseRange, width, target, showAllTracks]);
    if (signature === lanesSignature) return;
    lanesSignature = signature;
    const bounds = processing ? phases.flatMap(p => p.spans.flat())
      : phases.flatMap(p => [p.start, p.running ? now : p.end]).filter(Number.isFinite);
    const first = Math.min(...bounds), last = Math.max(...bounds);
    phaseExtent = [first, last];
    const [min, max] = phaseRange || [first, last];
    const span = Math.max(1, max - min);
    const steps = width < 240 ? 2 : 4;
    const precision = phaseRange && span < 12000 ? (span < 2000 ? 3 : 1) : 0;
    const axisTime = offset => relativeTime(offset) + (precision
      ? '.' + String(Math.floor(offset % 1000)).padStart(3, '0').slice(0, precision) : '');
    const date = at => new Date(at).toLocaleDateString('zh-CN') + ' ' + phaseClock(at);
    axis.replaceChildren(...(bounds.length
      ? Array.from({ length:steps + 1 }, (_, i) => {
        const tick = node('span', axisTime(min - first + (max - min) * i / steps));
        tick.style.left = (i / steps * 100) + '%';
        return tick;
      }) : [node('span', '暂无时间边界')]));
    $('scale-range').textContent = !bounds.length ? '' : processing
      ? `累计处理时间 ${axisTime(min)} 至 ${axisTime(max)}` : date(min) + ' 至 ' + date(max);
    $('stat-duration').textContent = bounds.length > 1 && (processing || last > first) ? elapsed(last - first) : '—';
    $('stat-duration-note').textContent = processing ? '已观测处理耗时' : '已观测阶段跨度 · 含用户等待';
    $('phase-reset').hidden = !phaseRange;
    $('editing-status').textContent = observed.some(p => p.kind === 'edit' && p.spans.length) ? '' : '未采集到编辑活动，耗时未知。';
    chart('duration-chart', phases.map(p => p.duration).filter(Number.isFinite).slice(-8));
    const fragment = document.createDocumentFragment();
    if (!phases.length) fragment.append(node('p', '尚未观察到阶段起止事件。', 'empty'));
    const mainKinds = ['router', 'worker', 'test', 'human', 'permission', 'wait'];
    const canOverview = phases.some(phase => mainKinds.includes(phase.kind));
    const canSwitchTracks = canOverview && phases.some(phase => ['wait', 'human'].includes(phase.kind) || !mainKinds.includes(phase.kind));
    const overviewTracks = canOverview && !showAllTracks;
    const tracksButton = $('phase-tracks');
    tracksButton.hidden = !canSwitchTracks;
    tracksButton.setAttribute('aria-pressed', String(showAllTracks));
    tracksButton.textContent = showAllTracks ? '收起完整轨道' : '完整轨道';
    const lanes = $('timeline-lanes');
    lanes.dataset.mode = overviewTracks ? 'overview' : 'all';
    const tracks = overviewTracks
      ? [['SA 分派', ['router']], ['Worker', ['worker']], ['测试验证', ['test', 'human']], ['权限流程', ['permission', 'wait']]]
      : Object.entries({ ...phaseNames, router: 'SA 分派' }).map(([kind, name]) => [name, [kind]]);
    for (const [name, kinds] of tracks) {
      const group = phases.filter(phase => kinds.includes(phase.kind));
      if (!group.length) continue;
      const lane = node('div', '', 'lane');
      const track = node('div', '', 'lane-track');
      const unavailable = node('div', '', 'unplaced-phases');
      for (const phase of group.filter(p => !p.spans.length)) {
        const at = phase.start ?? phase.end;
        if (!phaseRange || (!processing && (at === null || (at >= min && at <= max)))) {
          unavailable.append(phaseButton(phase, 'unplaced-phase', phaseSummary(phase)));
        }
      }
      for (const mark of layoutPhaseMarks(group, min, max, width, target)) {
        const members = mark.parts.map(part => part.phase);
        const ids = members.map(p => p.intervalId ?? p.id);
        const [phase] = members;
        const grouped = members.length > 1;
        const item = grouped ? node('button', '', 'lane-mark lane-cluster') : phaseButton(phase, 'lane-mark');
        item.className += ' ' + phase.kind;
        item.style.left = (mark.left / width * 100) + '%';
        item.style.width = ((mark.right - mark.left) / width * 100) + '%';
        for (const part of mark.parts) {
          const tick = part.size < TICK_THRESHOLD;
          const face = node('span', '', 'lane-face ' + part.phase.kind + (tick ? ' lane-tick' : '') +
            (part.phase.running ? ' running' : '') + (part.phase.failed ? ' failed' : ''));
          face.setAttribute('aria-hidden', 'true');
          face.style.left = ((tick ? Math.max(0, Math.min(width - 3, part.x + part.size / 2 - 1.5)) : part.x) - mark.left) + 'px';
          if (!tick) face.style.width = part.size + 'px';
          item.append(face);
        }
        if (!grouped) {
          item.title = phaseSummary(phase) + ' · ' + phaseClock(phase.actualStart ?? phase.start) + ' – ' + phaseClock(phase.actualEnd ?? phase.spans[0][1]);
        } else {
          const badge = node('span', String(members.length), 'lane-count');
          badge.setAttribute('aria-hidden', 'true');
          item.append(badge);
          const caption = clusterCaption(members);
          item.type = 'button';
          item.dataset.cluster = String(ids[0]);
          item.dataset.clusterMembers = ids.join(',');
          const start = Math.min(...members.map(p => p.actualStart ?? p.start));
          const end = Math.max(...members.map(p => p.actualEnd ?? p.spans[0][1]));
          item.setAttribute('aria-controls', 'phase-group');
          item.setAttribute('aria-label', caption + '，查看明细');
          item.title = `${caption} · ${phaseClock(start)} – ${phaseClock(end)}`;
          item.addEventListener('click', () => {
            const expanded = item.getAttribute('aria-expanded') === 'true';
            phaseGroupIds = expanded ? [] : ids;
            updatePhaseGroup(phases);
            if (!expanded) $('phase-group-heading').focus();
          });
        }
        track.append(item);
      }
      lane.append(node('span', name, 'lane-label'), track);
      if (unavailable.children.length) lane.append(unavailable);
      fragment.append(lane);
    }
    const focused = root.activeElement?.dataset;
    const scroll = lanes.scrollTop;
    lanes.replaceChildren(fragment);
    lanes.scrollTop = scroll;
    if (focused?.phase || focused?.cluster) {
      const key = focused.phase ? 'phase' : 'cluster';
      Array.from(lanes.querySelectorAll(`[data-${key}]`)).find(el => el.dataset[key] === focused[key])?.focus({ preventScroll: true });
    }
    updatePhaseGroup(phases);
  }

  function phaseClock(at) {
    return time(at) + '.' + String(Math.trunc(at) % 1000).padStart(3, '0');
  }

  function phaseSummary(phase) {
    const ms = phase.duration;
    const duration = ms === null ? '' : ms < 1000 ? ms + ' ms'
      : ms < 60000 ? ms / 1000 + ' s' : Math.floor(ms / 60000) + ' 分 ' + (ms % 60000) / 1000 + ' 秒';
    const status = phase.invalid ? '时间倒置' : phase.running ? '进行中' : phase.start === null ? '缺少开始'
      : phase.end === null ? '未见结束' : phase.failed ? '失败' : phase.interrupted ? '已中止' : '';
    return [phase.label, phase.approximate ? '旧记录估算' : '', duration, status].filter(Boolean).join(' · ');
  }

  function phaseButton(phase, className, caption = '') {
    const item = node('button', caption, className);
    item.type = 'button';
    item.dataset.phase = String(phase.id);
    item.setAttribute('aria-label', phaseSummary(phase) + '，查看事件');
    item.addEventListener('click', () => {
      selectEvent(phase.id);
      $('detail-heading').focus({ preventScroll: true });
      $('detail-heading').scrollIntoView?.({ block: 'nearest' });
    });
    return item;
  }

  function groupBounds() {
    return [phaseGroup[0].start, Math.max(...phaseGroup.map(p => p.spans[0][1]))];
  }

  function groupRange() {
    const [start, end] = groupBounds();
    const padding = Math.max(1, (end - start) * 0.15);
    return [Math.max(phaseExtent[0], Math.floor(start - padding)), Math.min(phaseExtent[1], Math.ceil(end + padding))];
  }

  function updatePhaseGroup(phases) {
    const wanted = new Set(phaseGroupIds);
    phaseGroup = wanted.size ? phases.filter(p => wanted.has(p.intervalId ?? p.id) && p.spans.length).sort((a, b) => a.start - b.start) : [];
    const members = phaseGroupIds.join(',');
    for (const marker of $('timeline-lanes').querySelectorAll('[data-cluster]')) {
      marker.setAttribute('aria-expanded', String(marker.dataset.clusterMembers === members));
    }
    const signature = JSON.stringify([phaseGroup, phaseRange]);
    if (signature === phaseGroupSignature) return;
    phaseGroupSignature = signature;
    $('phase-group').hidden = !phaseGroup.length;
    if (!phaseGroup.length) {
      $('phase-group-items').replaceChildren();
      return;
    }
    const start = phaseGroup[0].actualStart ?? phaseGroup[0].start;
    const end = Math.max(...phaseGroup.map(p => p.actualEnd ?? p.spans[0][1]));
    $('phase-group-heading').textContent = clusterCaption(phaseGroup);
    $('phase-group-range').textContent = phaseClock(start) + ' – ' + phaseClock(end);
    const next = groupRange();
    const current = phaseRange || phaseExtent;
    $('phase-zoom').disabled = current[0] === next[0] && current[1] === next[1];
    $('phase-group-items').replaceChildren(...phaseGroup.map(p =>
      phaseButton(p, 'phase-group-item', phaseClock(p.actualStart ?? p.start) + ' · ' + phaseSummary(p))));
  }

  function drawModelLinks(timeline, artwork, pairs) {
    const bounds = timeline.getBoundingClientRect();
    const originX = bounds.left + timeline.clientLeft - timeline.scrollLeft;
    const originY = bounds.top + timeline.clientTop - timeline.scrollTop;
    const intervals = [];
    for (const { request, response } of pairs) {
      const from = request.badge.getBoundingClientRect(), to = response.badge.getBoundingClientRect();
      if (!from.height || !to.height) continue;
      const start = Math.round(from.top + from.height / 2 - originY);
      const end = Math.round(to.top + to.height / 2 - originY);
      const startX = Math.ceil(from.right - originX) + 8;
      const endX = Math.ceil(to.right - originX) + 8;
      if (end > start) intervals.push({ start, end, startX, endX, request, response });
    }
    const laneEnds = [];
    for (const interval of intervals.sort((a, b) => a.start - b.start)) {
      const free = laneEnds.findIndex(end => end < interval.start);
      interval.lane = free === -1 ? laneEnds.length : free;
      laneEnds[interval.lane] = interval.end;
    }
    const spacing = Math.min(4, 12 / Math.max(1, laneEnds.length - 1));
    const links = intervals.map(({ start, end, startX, endX, request, response, lane }) => {
      const x = Math.max(startX, endX) + 11 + lane * spacing;
      const link = svg('g', { 'data-model-request': request.id, 'data-model-response': response.id,
        'data-selected': String(request.id === selectedId || response.id === selectedId) });
      link.append(
        svg('path', { d: `M ${startX} ${start} H ${x - 4} Q ${x} ${start} ${x} ${start + 4} V ${end - 4} Q ${x} ${end} ${x - 4} ${end} H ${endX}` }),
        svg('path', { d: `M ${endX + 4} ${end - 4} L ${endX} ${end} L ${endX + 4} ${end + 4}`, class: 'trace-model-arrowhead' }),
      );
      return link;
    });
    artwork.setAttribute('height', intervals.length ? Math.max(...intervals.map(({ end }) => end)) + 5 : 0);
    artwork.replaceChildren(...links);
  }

  function renderTimeline(mapped) {
    $('tool-result-controls').hidden = category !== 'tool';
    $('fold-diagnostics').disabled = rawView;
    const visible = filteredEvents(mapped);
    const lastId = row => row.members?.at(-1) ?? row.id;
    const latest = visible.reduce((last, row) => !last || lastId(row) > lastId(last) ? row : last, null);
    const newestId = latest?.id ?? null;
    // Only new visible observations (or explicitly resumed following) move selection.
    // Health-only / empty polls must preserve the event and detail tab being inspected.
    if (follow && newestId !== lastTimelineEventId) selectedId = newestId;
    if (!mapped.some(event => event.id === selectedId) || (follow && !visible.some(event => event.id === selectedId))) selectedId = visible[0]?.id ?? null;
    lastTimelineEventId = newestId;
    const signature = JSON.stringify([taskId, mapped.length, mapped[0]?.id, mapped.at(-1)?.id, events.at(-1)?.id, rawView, selectedId, expandedId, category,
      $('event-search').value, $('source-filter').value, $('session-filter').value, $('repo-filter').value, $('tool-result-filter').value, follow, taskMissing, foldDiagnostics]);
    if (signature === timelineSignature) return;
    timelineSignature = signature;
    const filtered = visible.length !== mapped.length;
    $('event-count').textContent = `${events.length} 条原始事件`;
    $('visible-count').textContent = `${visible.length} / ${mapped.length} 条${rawView ? '原始事件' : '合并后记录'}`;
    const matching = $('event-match-meter');
    matching.max = Math.max(1, mapped.length);
    matching.value = visible.length;
    $('filter-summary').hidden = !filtered && !(category === 'tool' && $('tool-result-filter').value);
    $('filter-text').textContent = `匹配 ${visible.length} 条记录`;
    const timeline = $('timeline');
    const previousScroll = timeline.scrollTop;
    const focusedId = root.activeElement?.dataset.event;
    const focusedToggle = root.activeElement?.dataset.eventToggle;
    const focusedGroup = root.activeElement?.dataset.diagnosticSummary;
    const openGroups = new Set(Array.from(timeline.querySelectorAll('[data-diagnostic-group]'))
      .filter(group => group.open).map(group => group.dataset.diagnosticGroup));
    const fragment = document.createDocumentFragment();
    const fold = foldDiagnostics && !rawView && category === 'all' && !$('repo-filter').value &&
      !['event-search', 'source-filter', 'session-filter'].some(id => $(id).value);
    let diagnostics = [];
    function flushDiagnostics() {
      if (diagnostics.length === 1) fragment.append(diagnostics[0]);
      if (diagnostics.length > 1) {
        const key = `${taskId}:${diagnostics[0].dataset.diagnosticEvent}`;
        const group = node('details', '', 'diagnostic-group');
        group.dataset.diagnosticGroup = key;
        group.open = openGroups.has(key) || diagnostics.some(step => step.dataset.diagnosticEvent === focusedId);
        const summary = disclosureSummary(`${diagnostics.length} 条连续请求与诊断`);
        summary.dataset.diagnosticSummary = key;
        group.append(summary, ...diagnostics);
        fragment.append(group);
      }
      diagnostics = [];
    }
    let previousTurn;
    // Keep the DOM bounded while search still covers every loaded event.
    const index = visible.findIndex(row => row.id === selectedId);
    const offset = index < 0 ? Math.max(0, visible.length - 600) : Math.max(0, Math.min(index - 300, visible.length - 600));
    const windowed = visible.slice(offset, offset + 600);
    const modelRows = new Map();
    const firstObserved = projection.mapped.reduce((first, row) => Number.isFinite(row.timestamp) ? Math.min(first, row.timestamp) : first, Infinity);
    if (visible.length > windowed.length) fragment.append(node('p', `列表显示第 ${offset + 1}–${offset + windowed.length} 条匹配记录。可用搜索或会话筛选定位较早记录。`, 'filter-summary'));
    for (const event of windowed) {
      const turn = event.turnId ? `${event.sessionId}:${event.turnId}` : '';
      if (previousTurn !== turn) {
        flushDiagnostics();
        if (turn) {
          const label = node('div', '', 'turn-label');
          label.append(node('b', 'TURN'), node('span', short(event.turnId, 24)), node('span', event.role));
          fragment.append(label);
        }
        previousTurn = turn;
      }
      const step = node('div', '', 'trace-step');
      step.dataset.selected = String(event.id === selectedId);
      const state = event.failed ? 'error' : event.kind === 'task.waiting' || ['waiting_human', 'pending'].includes(event.status) ? 'wait'
        : event.kind === 'worker.completed' ? 'done' : '';
      const diagnostic = ['model.request', 'model.response', 'diagnostic.status'].includes(event.kind);
      const llm = isLlmEvent(event);
      if (llm) step.dataset.llm = 'true';
      step.dataset.state = state;
      const statusLabel = { error: '失败', wait: '等待', done: '完成' }[state];
      const linkedCall = !rawView && event.callId ? projection.callsByKey.get(toolCallKey(event)) : null;
      const preview = tracePreview(event, linkedCall);
      const expandable = preview.fields.length > 0;
      const expanded = expandable && event.id === expandedId;
      const previewId = 'trace-output-' + event.id;
      const header = node('div', '', 'trace-line-header');
      const button = node('button', '', 'event trace-line');
      button.type = 'button';
      button.dataset.event = String(event.id);
      button.setAttribute('aria-pressed', String(event.id === selectedId));
      const heading = node('span', '', 'event-name');
      heading.append(node('strong', event.title));
      if (event.repository && event.kind.startsWith('verification.')) heading.append(node('span', event.repository, 'event-role'));
      if (!event.title.includes(event.role)) heading.append(node('span', event.role, 'event-role'));
      if (llm) {
        const badge = node('span', 'LLM', 'event-llm');
        heading.append(badge);
        if (event.kind === 'model.request' || event.kind === 'model.response') modelRows.set(event.id, { id: event.id, badge });
      }
      const metric = [typeof event.exitCode === 'number' ? 'exit ' + event.exitCode : '',
        preview.truncated ? '已截断' : event.members ? `${event.members.length} 条` : event.source === 'codex_rollout' ? '诊断' : ''].filter(Boolean).join(' · ');
      const absoluteTime = time(event.at);
      const observed = node('time', Number.isFinite(event.timestamp) && Number.isFinite(firstObserved)
        ? relativeTime(event.timestamp - firstObserved) : '—');
      observed.title = absoluteTime;
      if (!expandable) button.title = event.sub;
      const status = statusLabel && !event.title.includes(statusLabel) ? statusLabel : '';
      button.setAttribute('aria-label', [absoluteTime, event.title, llm ? 'LLM' : '', status, metric].filter(Boolean).join(' '));
      const trailing = node('span', '', 'trace-line-trailing');
      if (status) trailing.append(node('span', status, 'trace-line-status'));
      const eventNumber = `#${event.id}`;
      trailing.append(node('span', diagnostic ? [eventNumber, preview.truncated ? '已截断' : ''].filter(Boolean).join(' · ') : metric || eventNumber, 'event-metric'));
      button.append(observed, marker(event), heading, trailing);
      button.addEventListener('click', () => {
        selectEvent(event.id, expanded ? event.id : null);
        if (!expandable && (globalThis.matchMedia?.('(max-width: 920px)').matches || (embedded && root.host.clientWidth < 831))) {
          $('detail-heading').focus({ preventScroll: true });
          $('detail-heading').scrollIntoView({ block: 'start' });
        }
      });
      header.append(button);
      step.append(header);
      if (expandable) {
        const toggle = node('button', '', 'trace-line-toggle');
        toggle.type = 'button';
        toggle.dataset.eventToggle = String(event.id);
        toggle.setAttribute('aria-label', `${expanded ? '收起' : '展开'}事件 ${eventNumber} 的行内内容`);
        toggle.setAttribute('aria-expanded', String(expanded));
        toggle.setAttribute('aria-controls', previewId);
        const chevron = traceIcon('chevron', 'trace-icon trace-chevron');
        if (chevron) toggle.append(chevron);
        toggle.addEventListener('click', () => selectEvent(event.id, expanded ? null : event.id));
        header.append(toggle);
        const body = node('div', '', 'trace-line-body');
        body.id = previewId;
        body.hidden = !expanded;
        if (expanded) {
          if (preview.relatedId !== null) body.append(node('p', `输出来自同一次工具调用的事件 #${preview.relatedId}`, 'trace-line-note'));
          for (const [label, value] of preview.fields) {
            const content = node('pre', stringify(value), 'codebox');
            content.tabIndex = 0;
            content.setAttribute('aria-label', label);
            body.append(node('p', label, 'trace-line-note'), content);
          }
        }
        step.append(body);
      }
      if (fold && diagnostic && !event.failed && event.id !== selectedId) {
        step.dataset.diagnosticEvent = String(event.id);
        diagnostics.push(step);
      } else {
        flushDiagnostics();
        fragment.append(step);
      }
    }
    flushDiagnostics();
    if (!windowed.length) fragment.append(node('p', taskMissing ? '此任务不存在。' : !taskId ? '请选择任务。' : mapped.length ? '没有匹配的事件，可调整筛选条件。' : '尚无 Trace 记录。只展示采集启用后观察到的事件。', 'empty'));
    const pairs = [];
    for (const [id, request] of modelRows) {
      const counterpart = projection.modelCounterparts.get(id);
      if (counterpart?.kind !== 'model.response') continue;
      const response = modelRows.get(counterpart.id);
      if (response) pairs.push({ request, response });
    }
    redrawModelLinks = () => {};
    if (pairs.length && document.createElementNS) {
      for (const { request, response } of pairs) {
        request.badge.parentElement.dataset.modelLink = 'true';
        response.badge.parentElement.dataset.modelLink = 'true';
      }
      const artwork = svg('svg', { class: 'trace-model-links', height: 0, 'aria-hidden': 'true' });
      fragment.append(artwork);
      redrawModelLinks = () => drawModelLinks(timeline, artwork, pairs);
    }
    timeline.replaceChildren(fragment);
    if (follow) {
      const active = Array.from(timeline.querySelectorAll('[data-event]')).find(el => el.dataset.event === String(selectedId));
      if (active?.getBoundingClientRect) {
        const box = active.getBoundingClientRect(), viewport = timeline.getBoundingClientRect();
        if (box.bottom > viewport.bottom) timeline.scrollTop += box.bottom - viewport.bottom;
        else if (box.top < viewport.top) timeline.scrollTop += box.top - viewport.top;
      }
    }
    else timeline.scrollTop = previousScroll;
    if (focusedId) Array.from(timeline.querySelectorAll('[data-event]')).find(element => element.dataset.event === focusedId)?.focus({ preventScroll: true });
    if (focusedToggle) Array.from(timeline.querySelectorAll('[data-event-toggle]')).find(element => element.dataset.eventToggle === focusedToggle)?.focus({ preventScroll: true });
    if (focusedGroup) Array.from(timeline.querySelectorAll('[data-diagnostic-summary]')).find(element => element.dataset.diagnosticSummary === focusedGroup)?.focus({ preventScroll: true });
    redrawModelLinks();
  }

  function selectEvent(id, openId = null) {
    selectedId = rows.find(row => row.members?.includes(id))?.id ?? id;
    expandedId = openId;
    follow = false;
    updateFollow();
    renderTimeline(rows);
    renderDetail(rows);
  }

  function renderDetail(mapped) {
    const event = mapped.find(value => value.id === selectedId);
    const counterpart = detailView === 'io' ? projection.modelCounterparts.get(event?.id) : null;
    const usage = projection.cache.byEvent.get(event?.id);
    const signature = JSON.stringify([taskId, event?.id, event?.members?.at(-1), event?.status, event?.success, detailView, rawView, counterpart?.id, usage?.request?.id, usage?.response?.id]);
    if (signature === detailSignature) return;
    detailSignature = signature;
    detailJson = null;
    const copyFocused = root.activeElement === copyJsonButton;
    $('detail-id').textContent = event ? `#${event.id}` : '';
    $('detail-heading').textContent = event?.title || '选择事件';
    $('detail-icon').replaceChildren(...(event ? [marker(event)] : []));
    $('detail-time').textContent = event ? time(event.at) : '';
    $('detail-sub').replaceChildren(...(event ? [
      node('span', event.sourceLabel, 'tag source'),
      ...[event.role, event.repository].filter(Boolean).map(value => node('span', value, 'tag')),
    ] : []));
    const fragment = document.createDocumentFragment();
    if (usage) {
      const section = event.kind === 'model.request' ? 'input' : event.kind === 'model.response' ? 'output' : 'overview';
      const hint = section === 'overview' ? '缓存命中率 '+percent(usage.rate) : sections[section];
      $('detail-sub').append(action(hint+' · '+seq(usage)+' ↗', () => openUsage(usage, section)));
    }
    if (onOpenTest && taskId === initialTaskId && event?.kind.startsWith('verification.')) {
      const open = node('button', '查看测试', 'chip');
      open.type = 'button';
      const target = {runId: event.runId, attemptId: event.data.attemptId};
      if (event.kind === 'verification.vac.report') target.criterionId = event.data.criterionId;
      open.addEventListener('click', () => onOpenTest(target));
      $('detail-sub').append(open);
    }
    if (!event) fragment.append(node('p', '选择一个事件，查看实际参数与结果。', 'empty'));
    else {
      const pendingRequest = !rawView && event.tool === 'workspace_request' && event.status === 'pending' && event.success === true;
      if (event.retention?.truncated || event.data.truncated || counterpart?.retention?.truncated || counterpart?.data.truncated) fragment.append(node('p', '此记录已按采集预算截断，不能当作完整请求或完整输出。', 'callout'));
      if (event.retention?.redacted || counterpart?.retention?.redacted) fragment.append(node('p', '此记录包含已过滤的敏感字段。', 'callout'));
      const diagnosticNote = event.source === 'codex_rollout'
        ? 'Codex 客户端请求诊断。可能包含逻辑请求或续传引用，不代表服务端完整内部 Prompt；不提供精确的 system/tools/skills Token 分账。' : '';
      if (diagnosticNote && detailView !== 'json') fragment.append(node('p', diagnosticNote, 'callout'));
      if (detailView === 'json') {
        const ids = new Set(event.members);
        const payload = event.members ? events.filter(value => ids.has(value.id)) : events.find(value => value.id === event.id);
        detailJson = node('pre', stringify(payload), 'detail-json-value');
        const codebox = node('div', '', 'codebox detail-json-box');
        codebox.append(detailJson, jsonActions);
        const heading = node('div', '', 'content-label detail-json-label');
        heading.append(node('span', '事件记录'), node('span', 'application/json', 'mono'));
        fragment.append(heading, codebox);
        if (diagnosticNote) fragment.append(node('p', diagnosticNote, 'detail-json-note'));
      }
      else if (detailView === 'io' && modelInteractionKinds.has(event.kind)) {
        const request = event.kind === 'model.request' ? event : counterpart;
        const result = event.kind === 'model.request' ? counterpart : event;
        const output = result?.data.response ?? (result?.source === 'deepseek_api' ? result.data
          : result?.data.status ? { status: result.data.status } : null);
        for (const [label, observation, value] of [['输入', request, request?.data.request], ['输出', result, output]]) {
          const caption = observation ? `${label} · #${observation.id}` : label;
          const empty = observation ? '此事件未记录内容。' : '尚无可关联的事件。';
          fragment.append(node('h3', caption, 'content-label'));
          if (usage && observation) {
            const part = observation.kind === 'model.request' ? 'input' : 'output';
            fragment.append(action('查看'+sections[part]+' · '+seq(usage)+' ↗', () => openUsage(usage,part)));
          }
          fragment.append(node('pre', value == null ? empty : stringify(value), 'codebox'));
        }
      } else if (detailView === 'io') {
        const input = event.members ? null : event.data.request ?? (event.kind === 'protocol.send' ? event.params : Object.keys(event.args).length ? event.args : null);
        const output = pendingRequest ? { status: event.status, success: event.success }
          : event.members ? event.body : event.data.response ?? event.result ?? (event.kind === 'protocol.receive' ? event.params : event.data.output ?? null);
        for (const [label, value] of [['输入', input], ['输出', output]]) {
          fragment.append(node('h3', label, 'content-label'), node('pre', value === null ? '此事件未记录此项；请查看 JSON。' : stringify(value), 'codebox'));
        }
      } else {
        if (event.members) fragment.append(node('p', `合并了 ${event.members.length} 条事件。JSON 可查看逐条记录。`, 'message-note'));
        if (event.body) fragment.append(node('p', event.body, 'detail-summary'));
        const metadata = node('dl', '', 'meta-grid');
        for (const [label, value] of [['任务 ID', event.taskId], ['Session', event.sessionId], ['Turn / 事件', [event.turnId, '#'+event.id].filter(Boolean).join(' / ')], ['来源 / 时间', [event.sourceLabel, time(event.at)].join(' · ')]]) {
          const cell = node('div');
          cell.append(node('dt', label), node('dd', value || '—'));
          metadata.append(cell);
        }
        if (event.tool === 'workspace_request' && typeof event.success === 'boolean') {
          for (const [label, value] of [['status', event.status || (event.failed ? 'failed' : '—')], ['success', String(event.success)]]) {
            const cell = node('div');
            cell.append(node('dt', label), node('dd', value));
            metadata.append(cell);
          }
        }
        fragment.append(metadata);
        const identifiers = node('details', '', 'identifiers');
        identifiers.open = identifiersOpen;
        identifiers.addEventListener('toggle', () => { identifiersOpen = identifiers.open; });
        const extra = node('dl', '', 'meta-grid');
        for (const [label, value] of [['Run', event.runId], ['Item / Call', event.callId || event.itemId]]) {
          const cell = node('div');
          cell.append(node('dt', label), node('dd', value || '—'));
          extra.append(cell);
        }
        identifiers.append(disclosureSummary('关联标识'), extra);
        const content = event.command || event.body || event.data.request || event.data.response || event.result || event.data;
        if (!pendingRequest && !event.members && (!event.body || event.command)) fragment.append(node('h3', event.command ? '实际命令' : event.source === 'codex_rollout' ? '诊断内容' : '事件内容', 'content-label'), node('pre', stringify(content), 'codebox'));
        if (event.args.old_text !== undefined || event.args.new_text !== undefined) {
          fragment.append(node('h3', '工具提交的替换内容', 'content-label'), node('pre', stringify({ path: event.path, old_text: event.args.old_text, new_text: event.args.new_text }), 'codebox'));
        }
        fragment.append(identifiers);
      }
    }
    const content = $('detail-content');
    jsonActions.hidden = !detailJson;
    copyJsonButton.disabled = false;
    copyJsonStatus.textContent = '';
    const identity = JSON.stringify([taskId, event?.id, detailView, rawView]);
    const continuing = identity === detailIdentity;
    detailIdentity = identity;
    const scroll = continuing ? content.scrollTop : 0;
    const atEnd = content.scrollHeight - content.clientHeight - scroll < 32;
    content.replaceChildren(fragment);
    content.scrollTop = continuing && follow && event?.members && !event.complete && atEnd ? content.scrollHeight : scroll;
    if (copyFocused && detailJson) copyJsonButton.focus({ preventScroll: true });
  }

  async function copyDetailJson() {
    const json = detailJson;
    if (!json || copyJsonButton.disabled) return;
    copyJsonButton.disabled = true;
    let message;
    try {
      await navigator.clipboard.writeText(json.textContent);
      message = '已复制';
    } catch {
      message = '复制失败，可选中 JSON 手动复制';
    }
    if (json === detailJson) {
      copyJsonButton.disabled = false;
      copyJsonStatus.textContent = message;
    }
  }

  function renderActivities(activities) {
    for (const key of ['files', 'commands', 'permissions', 'sessions', 'tests', 'chat']) $('count-' + key).textContent = String(activities[key].length);
    const query = $('activity-search').value.toLowerCase().trim();
    const signature = JSON.stringify([taskId, events.length, events[0]?.id, events.at(-1)?.id, activityView, query]);
    if (signature === activitySignature) return;
    activitySignature = signature;
    const rows = activities[activityView].filter(event => !query || stringify({ data: event.data, path: event.path, command: event.command, session: event.sessionId, run: event.runId, title: event.title }).toLowerCase().includes(query));
    const fragment = document.createDocumentFragment();
    if (!rows.length) fragment.append(node('p', query ? '没有匹配的活动记录。' : '尚未观察到此类活动；未采集不代表未执行。', 'empty'));
    else {
      const table = node('table', '', 'activity-table');
      const head = node('thead');
      const tr = node('tr');
      const headings = { tests: ['测试活动', '仓库', '验证轮次', '时间'], chat: ['消息', '角色', '时间', '来源'], files: ['文件', '仓库', '行为 / 状态', '来源'], commands: ['命令', '仓库', '退出码 / 状态', '来源'], permissions: ['权限事件', '仓库 / 会话', '时间', '来源'], sessions: ['Session', '角色', '已观察 Turn', '最近时间'] }[activityView];
      for (const heading of headings) tr.append(node('th', heading));
      head.append(tr); table.append(head);
      const body = node('tbody');
      for (const event of rows.slice(-300)) {
        const row = node('tr');
        const exit = event.exitCode;
        let values;
        if (activityView === 'files') values = [event.path || '路径未记录', event.repository || '—', event.tool === 'workspace_read' ? '读取' : `${event.fileAction || '修改请求'} · ${event.failed ? '失败' : event.status || '已观察'}`, event.sourceLabel];
        if (activityView === 'commands') values = [event.command || '命令参数未记录', event.repository || '—', exit !== undefined ? `exit ${exit}` : event.failed ? '失败' : event.status || '结果未记录', event.sourceLabel];
        if (activityView === 'permissions') values = [event.title, event.repository || event.sessionId || '—', time(event.at), event.sourceLabel];
        if (activityView === 'sessions') values = [event.sessionId, event.role, String(event.turns.size), time(event.at)];
        if (activityView === 'tests') values = [event.title, eventRepositories(event).join(', ') || '—', event.runId?.slice(0,8) || '—', time(event.at)];
        if (activityView === 'chat') values = [short(event.body, 160), event.kind === 'worker.completed' ? 'SuperAgent' : '用户', time(event.at), event.sourceLabel];
        values.forEach((value, index) => {
          const cell = node('td');
          if (activityView === 'tests' && index === 2) cell.title = event.runId || '';
          if (index === 0) {
            const button = node('button', value);
            button.type = 'button';
            button.addEventListener('click', () => { selectEvent(event.id); $('detail-heading').scrollIntoView({ block: 'nearest' }); });
            cell.append(button);
          } else cell.textContent = value;
          row.append(cell);
        });
        body.append(row);
      }
      table.append(body); fragment.append(table);
      if (rows.length > 300) fragment.append(node('p', '活动表显示最后 300 条匹配记录；可搜索更早记录。', 'filter-summary'));
    }
    $('activity-content').replaceChildren(fragment);
  }

  function updateFollow() {
    $('follow').setAttribute('aria-pressed', String(follow));
    $('follow-label').textContent = follow ? '暂停跟随' : '恢复跟随';
    $('follow-state').textContent = follow ? '自动跟随已开启' : '已暂停跟随 · 仍在接收事件';
  }

  function updateSidebar() {
    const collapsed = sidebarCollapsed ?? compactSidebar?.matches ?? false;
    $('trace-app').dataset.sidebar = collapsed ? 'collapsed' : 'expanded';
    const button = $('trace-sidebar-toggle');
    button.setAttribute('aria-expanded', String(!collapsed));
    button.setAttribute('aria-label', collapsed ? '展开左侧面板' : '收起左侧面板');
    button.title = button.getAttribute('aria-label');
  }

  function bindTabs(selector, callback) {
    const buttons = Array.from(root.querySelectorAll(selector));
    for (const button of buttons) {
      button.addEventListener('click', () => {
        for (const other of buttons) {
          other.setAttribute('aria-selected', String(other === button));
          other.tabIndex = other === button ? 0 : -1;
        }
        callback(button);
      });
      button.addEventListener('keydown', event => {
        if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
        event.preventDefault();
        const index = buttons.indexOf(button);
        const target = event.key === 'Home' ? 0 : event.key === 'End' ? buttons.length - 1 : (index + (event.key === 'ArrowRight' ? 1 : -1) + buttons.length) % buttons.length;
        buttons[target].focus(); buttons[target].click();
      });
    }
  }

  $('trace-sidebar-toggle').addEventListener('click', () => {
    sidebarCollapsed = $('trace-sidebar-toggle').getAttribute('aria-expanded') === 'true';
    updateSidebar();
  });
  compactSidebar?.addEventListener('change', updateSidebar, { signal });
  coarsePointer?.addEventListener('change', render, { signal });
  $('timeline').addEventListener('toggle', () => redrawModelLinks(), { capture: true, signal });
  const timelineObserver = typeof ResizeObserver === 'function' ? new ResizeObserver(() => {
    render();
    redrawModelLinks();
  }) : null;
  timelineObserver?.observe($('scale-ticks'));
  timelineObserver?.observe($('timeline'));
  signal?.addEventListener('abort', () => timelineObserver?.disconnect(), { once: true });
  updateSidebar();
  $('timing-mode').addEventListener('change', () => {
    phaseRange = null;
    phaseGroupIds = [];
    render();
  });
  $('phase-tracks').addEventListener('click', () => {
    showAllTracks = !showAllTracks;
    phaseGroupIds = [];
    render();
  });
  $('phase-zoom').addEventListener('click', () => {
    if (!phaseGroup.length || $('phase-zoom').disabled) return;
    phaseRange = groupRange();
    render();
    $('phase-reset').focus();
  });
  $('phase-reset').addEventListener('click', () => {
    phaseRange = null;
    render();
    if (phaseGroup.length) $('phase-group-heading').focus();
  });
  $('raw-toggle').addEventListener('click', () => {
    rawView = !rawView;
    expandedId = null;
    $('raw-toggle').setAttribute('aria-pressed', String(rawView));
    $('raw-toggle').textContent = rawView ? '返回合并视图' : '查看原始事件';
    follow = false;
    updateFollow();
    render();
  });
  $('fold-diagnostics').addEventListener('click', () => {
    foldDiagnostics = !foldDiagnostics;
    const button = $('fold-diagnostics');
    button.setAttribute('aria-pressed', String(foldDiagnostics));
    button.textContent = foldDiagnostics ? '取消折叠' : '折叠诊断';
    renderTimeline(rows);
    renderDetail(rows);
  });
  $('show-tool-events').addEventListener('click', () => {
    for (const id of eventFilters) $(id).value = '';
    const button = root.querySelector('[data-kind="tool"]');
    button.click();
    $('timeline').scrollTop = 0;
    button.scrollIntoView({ block: 'nearest' });
    button.focus({ preventScroll: true });
  });
  for (const button of taskFilters) button.addEventListener('click', () => {
    taskFilter = button.dataset.taskFilter;
    renderTaskList(true);
  });
  $('trace-task-search').addEventListener('input', () => renderTaskList(true));
  if (onReturnToChat && taskId) {
    const button = $('return-to-chat');
    button.hidden = false;
    button.addEventListener('click', () => onReturnToChat(taskId), { signal });
  }
  $('refresh').addEventListener('click', () => { manualRefreshPending = true; void poll(); });
  $('follow').addEventListener('click', () => {
    follow = !follow;
    if (follow) {
      lastTimelineEventId = null;
      expandedId = null;
    }
    updateFollow();
    render();
  });
  $('filter-toggle').addEventListener('click', () => {
    const expanded = $('filter-toggle').getAttribute('aria-expanded') === 'true';
    $('filter-toggle').setAttribute('aria-expanded', String(!expanded)); $('extra-filters').hidden = expanded;
  });
  for (const button of root.querySelectorAll('[data-kind]')) button.addEventListener('click', () => {
    category = button.dataset.kind;
    for (const other of root.querySelectorAll('[data-kind]')) other.setAttribute('aria-pressed', String(other === button));
    render();
  });
  for (const id of [...eventFilters, 'activity-search']) $(id).addEventListener(id.endsWith('filter') ? 'change' : 'input', render);
  $('clear-filters').addEventListener('click', () => {
    category = 'all';
    for (const id of eventFilters) $(id).value = '';
    for (const button of root.querySelectorAll('[data-kind]')) button.setAttribute('aria-pressed', String(button.dataset.kind === 'all'));
    render();
  });
  copyJsonButton.addEventListener('click', copyDetailJson);
  bindTabs('[data-detail]', button => { detailView = button.dataset.detail; $('detail-content').setAttribute('aria-labelledby', button.id); renderDetail(rows); });
  bindTabs('[data-activity]', button => { activityView = button.dataset.activity; $('activity-content').setAttribute('aria-labelledby', button.id); renderActivities(collectActivities(events)); });
  for (const id of ['health']) {
    for (const anchor of root.querySelectorAll('a[href="#' + id + '"]')) anchor.addEventListener('click', () => {
      if (page !== 'execution') $('view-execution').click();
      $(id).open = true;
    });
  }
  if (embedded) {
    for (const anchor of root.querySelectorAll('a[href^="#"]')) anchor.addEventListener('click', event => {
      event.preventDefault();
      $(anchor.getAttribute('href').slice(1))?.scrollIntoView({ block: 'start' });
    });
  }
  render();
  void poll();
  // This timer queries local observations only. It never resumes the Worker.
  const refresh = () => { if (!document.hidden) void poll(); };
  const timer = setInterval(refresh, 1000);
  document.addEventListener('visibilitychange', refresh, { signal });
  signal?.addEventListener('abort', () => clearInterval(timer), { once: true });
  return { refresh };
}

// The standalone page keeps its own appearance control.
function bindAppearance() {
  const root = document.documentElement;
  if (!root) return;
  const button = document.getElementById('appearance');
  const key = 'sa-appearance';
  function apply(value) {
    const dark = value === 'dark';
    root.dataset.theme = dark ? 'dark' : 'light';
    button.setAttribute('aria-pressed', String(dark));
    button.title = dark ? '切换浅色外观' : '切换深色外观';
  }
  try { apply(localStorage.getItem(key)); } catch { apply('light'); }
  button.onclick = () => {
    apply(root.dataset.theme === 'dark' ? 'light' : 'dark');
    try { localStorage.setItem(key, root.dataset.theme); } catch { /* Current page only. */ }
  };
  window.addEventListener('storage', event => { if (event.key === key) apply(event.newValue); });
}

if (typeof document !== 'undefined' && document.getElementById('trace-app')) {
  bindAppearance();
  startTracePage();
}
