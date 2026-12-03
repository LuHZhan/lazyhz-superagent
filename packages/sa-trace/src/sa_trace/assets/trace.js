// Read-only Trace projection. Missing observations stay unknown; no fixture or execution API is used.
const record = value => value && typeof value === 'object' && !Array.isArray(value) ? value : {};
const text = value => typeof value === 'string' ? value : '';
const stringify = value => typeof value === 'string' ? value : JSON.stringify(value ?? {}, null, 2);
const finite = value => typeof value === 'number' && Number.isFinite(value) && value >= 0 ? value : null;
const short = (value, size = 95) => text(value).length > size ? text(value).slice(0, size) + '…' : text(value);

const sourceNames = { sa: 'SA 业务事件', codex_app_server: 'Codex App Server', codex_rollout: 'Codex Rollout Trace' };
const componentNames = { sa: 'SA 程序', router: 'Router', worker: 'Worker', permission_interpreter: '权限解释', workspace: '工作区' };
const kindNames = {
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
  const executionResult = typeof workspaceResult.operationId === 'string' ? record(workspaceResult.result) : record(result);
  const callId = text(data.callId) || text(data.call_id) || text(params.callId) || text(params.call_id) ||
    (['dynamicToolCall', 'mcpToolCall', 'commandExecution', 'fileChange'].includes(item.type) ? text(item.id) : '');
  // A business event's data.threadId identifies its source conversation, not a native Agent session.
  const sessionId = text(event.sessionId) || (kind.startsWith('protocol.')
    ? text(params.threadId) || text(record(params.thread).id)
    : ['session.opened', 'session.history', 'turn.accepted'].includes(kind) ? text(data.sessionId) : '');
  const turnId = text(event.turnId) || text(params.turnId) || text(record(params.turn).id);
  const status = text(workspaceResult.status) || text(executionResult.status) || text(data.status) || text(params.status) || text(item.status) || text(record(params.turn).status);
  const exitCode = executionResult.exit_code ?? executionResult.exitCode ?? record(result).exit_code ?? record(result).exitCode ?? item.exitCode;
  const failed = /(?:failed|error)$/.test(kind) || method === 'error' || status === 'failed' ||
    record(result).success === false || (typeof exitCode === 'number' && exitCode !== 0);
  let category = event.component === 'router' ? 'router' : 'worker';
  if (event.component === 'sa') category = 'sa';
  if (tool || /(?:tool|commandExecution|fileChange)/i.test(method) || ['dynamicToolCall', 'mcpToolCall', 'commandExecution', 'fileChange'].includes(item.type)) category = 'tool';
  if (kind.startsWith('permission.') || event.component === 'permission_interpreter' || /requestApproval/.test(method) || tool === 'workspace_request') category = 'permission';
  if (event.source === 'codex_rollout' || kind.startsWith('model.')) category = 'model';
  if (failed) category = 'error';
  let title = kindNames[method] || kindNames[kind] || method || '执行事件';
  if (kind.startsWith('workspace.tool.') || kind === 'tool.result' || method === 'item/tool/call') {
    const phase = /started$/.test(kind) || method === 'item/tool/call' ? '开始' : failed ? '失败' : /completed$/.test(kind) || kind === 'tool.result' ? '返回结果' : '';
    title = `${toolNames[tool] || tool || '工具调用'}${phase ? ' · ' + phase : ''}`;
  } else if (method === 'item/started' || method === 'item/completed') {
    const labels = { agentMessage: 'Worker 消息', reasoning: '已公开的推理内容', plan: '执行计划', commandExecution: '命令执行', fileChange: '文件修改', dynamicToolCall: '工具调用', mcpToolCall: 'MCP 工具调用', contextCompaction: '上下文压缩', collabToolCall: '子 Agent 协作' };
    title = `${labels[item.type] || item.type || '执行项'} · ${method.endsWith('started') ? '开始' : '结束'}`;
  }
  const body = text(record(data.output).text) || text(data.text) || text(item.text) || text(params.delta) || text(data.message) || text(data.summary) || text(data.reason);
  const command = text(args.command) || (Array.isArray(args.argv) ? args.argv.map(String).join(' ') : '') || text(item.command) || text(params.command);
  const repository = text(args.repository_id) || text(data.repositoryId) || text(data.repository_id);
  const path = text(args.path) || text(data.path);
  return { ...event, data, params, item, method, kind, tool, args, result, exitCode, callId, sessionId, turnId, status, failed, category, title, body, command, repository, path,
    sub: short(body || command || [tool, repository, path, status].filter(Boolean).join(' · ') || method),
    role: componentNames[event.component] || text(event.component) || 'SA',
    sourceLabel: sourceNames[event.source] || text(event.source) || '未注明来源',
    timestamp: typeof event.at === 'number' ? event.at : Date.parse(event.at),
  };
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

export function collectActivities(events) {
  const calls = new Map();
  const files = [];
  const commands = [];
  const permissions = [];
  const sessions = new Map();
  for (const raw of events) {
    const event = normalizeEvent(raw);
    if (event.sessionId) {
      const previous = sessions.get(event.sessionId);
      const turns = previous?.turns || new Set();
      if (event.turnId) turns.add(event.turnId);
      sessions.set(event.sessionId, { ...event, firstEventId: previous?.firstEventId ?? event.id, turns });
    }
    if (event.category === 'permission' || event.kind.startsWith('permission.')) permissions.push(event);
    const isTool = event.tool || ['commandExecution', 'fileChange', 'dynamicToolCall', 'mcpToolCall'].includes(event.item.type);
    if (!isTool || ['delta', 'outputDelta', 'requestApproval'].some(suffix => event.method.endsWith(suffix))) continue;
    // Business and protocol observations of the same call share runId + callId.
    const key = event.callId ? `${event.runId || event.sessionId || ''}:${event.callId}` : `${event.source}:${event.id}`;
    const previous = calls.get(key);
    // A successful protocol response only confirms delivery of the tool result.
    // Keep the observed workspace outcome as the primary record for the activity row.
    const keepExecution = previous && ['workspace.tool.completed', 'workspace.tool.failed'].includes(previous.kind) &&
      (event.kind === 'tool.result' || event.kind.startsWith('protocol.'));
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
  return { calls: [...calls.values()], files, commands, permissions, sessions: [...sessions.values()] };
}

if (typeof document !== 'undefined') {
  startTracePage();
}

function startTracePage() {
  const $ = id => document.getElementById(id);
  const node = (tag, value = '', className = '') => {
    const element = document.createElement(tag);
    element.textContent = value;
    if (className) element.className = className;
    return element;
  };
  const hash = location.hash.slice(1);
  // Discard obsolete local access credentials; retain ordinary navigation anchors.
  try { sessionStorage.removeItem('sac-token'); } catch { /* Storage may be disabled. */ }
  if (/^[a-f0-9]{64}$/i.test(hash)) {
    history.replaceState(null, '', location.pathname + location.search);
  }
  let taskId = new URLSearchParams(location.search).get('task') || '';
  let tasks = [], events = [], health = {}, cursor = 0, generation = 0, selectedId = null;
  let category = 'all', detailView = 'summary', activityView = 'files', follow = true;
  let busy = false, lastStateRead = 0, evicted = 0, taskMissing = false;
  let timelineSignature, detailSignature, activitySignature, lanesSignature;
  let lastTimelineEventId = null;
  const MAX_EVENTS = 10000;
  const time = at => Number.isFinite(new Date(at).getTime()) ? new Date(at).toLocaleTimeString('zh-CN', { hour12: false }) : '—';
  const elapsed = milliseconds => {
    if (!Number.isFinite(milliseconds) || milliseconds < 0) return '—';
    const seconds = Math.floor(milliseconds / 1000);
    return seconds < 60 ? `${seconds}s` : `${Math.floor(seconds / 60)}m ${seconds % 60}s`;
  };
  const number = value => value === null ? '—' : new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 0 }).format(value);

  async function api(path) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 10000);
    try {
      const response = await fetch(path, { cache: 'no-store', signal: controller.signal });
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

  function chooseTask(id) {
    taskId = id;
    generation++;
    lastStateRead = 0;
    events = [];
    health = {};
    cursor = 0;
    evicted = 0;
    selectedId = null;
    lastTimelineEventId = null;
    timelineSignature = detailSignature = activitySignature = lanesSignature = null;
    taskMissing = false;
    const url = new URL(location.href);
    if (id) url.searchParams.set('task', id); else url.searchParams.delete('task');
    history.replaceState(null, '', url.pathname + url.search);
    $('connection-error').hidden = true;
    render();
    void poll();
  }

  async function refreshTasks() {
    const state = await api('/api/state');
    tasks = Array.isArray(state.tasks) ? state.tasks : [];
    health = state.trace && typeof state.trace === 'object' ? state.trace : { enabled: false, state: 'unavailable' };
    const previous = $('task-select').value;
    const options = [node('option', '选择任务')];
    options[0].value = '';
    for (const task of [...tasks].reverse()) {
      const option = node('option', task.title || task.id);
      option.value = task.id;
      options.push(option);
    }
    $('task-select').replaceChildren(...options);
    $('task-select').value = taskId || previous;
    const modes = { demo: '演示模式 · 模拟 Agent 的执行记录', worker: '真实 Codex Worker', live: 'DeepSeek Router · Codex Worker' };
    $('runtime-mode').textContent = modes[state.mode] || state.mode || 'SA 后台';
    $('sidebar-mode').textContent = modes[state.mode] || state.mode || '—';
    document.querySelector('.source-badge').textContent = state.mode === 'demo' ? '演示执行记录' : '已采集数据';
    document.querySelector('.source-badge').classList.toggle('demo', state.mode === 'demo');
    taskMissing = Boolean(taskId && !tasks.some(task => task.id === taskId));
    lastStateRead = Date.now();
  }

  async function poll() {
    if (busy) return;
    busy = true;
    $('refresh').disabled = true;
    const requestGeneration = generation;
    try {
      if (Date.now() - lastStateRead > 8000) await refreshTasks();
      if (requestGeneration !== generation) return;
      if (taskId && traceAvailable(health)) {
        let more = false;
        // Catch up without one unbounded request or an overlapping poll.
        for (let page = 0; page < 4; page++) {
          const data = await readTracePage(api, taskId, cursor, health);
          if (requestGeneration !== generation) return;
          if (!data) break;
          if (typeof data.taskId === 'string' && data.taskId && data.taskId !== taskId) {
            taskId = data.taskId;
            const url = new URL(location.href);
            url.searchParams.set('task', taskId);
            history.replaceState(null, '', url.pathname + url.search);
            $('task-select').value = taskId;
          }
          taskMissing = !tasks.some(task => task.id === taskId);
          events = mergeTraceEvents(events, data.events);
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
      if (requestGeneration !== generation) return;
      $('connection-error').textContent = error instanceof Error ? error.message : '读取失败，稍后自动重试。';
      $('connection-error').hidden = false;
      $('sync-status').textContent = '连接中断 · 已保留当前记录';
    } finally {
      busy = false;
      $('refresh').disabled = false;
    }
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
      const option = node('option', sourceNames[value] || value);
      option.value = value;
      options.push(option);
    }
    select.replaceChildren(...options);
    if (unique.includes(previous)) select.value = previous;
  }

  function filteredEvents(mapped) {
    const query = $('event-search').value.trim().toLowerCase();
    return mapped.filter(event => (category === 'all' || event.category === category) &&
      (!$('source-filter').value || event.source === $('source-filter').value) &&
      (!$('session-filter').value || event.sessionId === $('session-filter').value) &&
      (!query || `${event.title} ${event.sub} ${stringify(event.data)}`.toLowerCase().includes(query)));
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
    else message = '正在展示实际采集的事件。暂停跟随只停止自动定位，后台仍继续采集和运行任务。';
    if (evicted) { message += ` 本页仅保留最近 ${MAX_EVENTS} 条记录，${evicted} 条较早记录已移出页面；下方统计仅针对当前窗口。`; warning = true; }
    $('collection-status').textContent = message;
    $('collection-status').classList.toggle('warning', warning);
    $('health-detail').textContent = healthDescription(health);
  }

  function render() {
    const task = tasks.find(value => value.id === taskId);
    const mapped = events.map(normalizeEvent);
    const activities = collectActivities(events);
    const usage = tokenSummary(events);
    const title = task?.title || (taskMissing ? '找不到任务' : '执行轨迹');
    document.title = `${title} · Trace · LazyHz SuperAgent`;
    $('page-title').textContent = title;
    $('sidebar-title').textContent = task?.title || '请选择任务';
    $('sidebar-task').textContent = taskId;
    $('task-id').textContent = taskId;
    const status = taskLabels[task?.status] || task?.status || '—';
    for (const id of ['task-status', 'sidebar-status', 'stat-result']) $(id).textContent = status;
    $('stat-result').className = 'stat-value' + (task?.status === 'failed' ? ' error' : task?.status === 'completed' ? ' success' : '');
    $('stat-result-note').textContent = task?.error ? short(task.error) : '来自任务管理；本轮结束不等于全部交付';
    $('sidebar-sessions').textContent = String(activities.sessions.length);
    const turns = new Set(mapped.filter(event => event.turnId).map(event => `${event.sessionId}:${event.turnId}`));
    $('turn-count').textContent = `${turns.size} 个已观察 Turn`;
    const stamps = mapped.map(event => event.timestamp).filter(Number.isFinite);
    $('stat-duration').textContent = stamps.length ? elapsed(stamps[stamps.length - 1] - stamps[0]) : '—';
    $('stat-tools').textContent = activities.calls.length ? String(activities.calls.length) : '—';
    const errors = mapped.filter(event => event.failed).length;
    $('stat-errors').textContent = `${errors} 条错误观察 · 同一错误可能有多个事件`;
    $('stat-tokens').textContent = number(usage.total);
    $('stat-token-note').textContent = usage.sessions ? `${usage.sessions} 个会话；输入 ${number(usage.input)} / 输出 ${number(usage.output)} / 缓存 ${number(usage.cached)}` : '未上报，不估算';
    $('stat-token-note').title = '每个会话只取最新累计值；可能包含 Trace 启用前的历史。不代表本任务精确费用或 system/tools/skills 占比。';
    updateOptions('source-filter', mapped.map(event => event.source), '全部来源');
    updateOptions('session-filter', mapped.map(event => event.sessionId), '全部会话');
    renderHealth();
    renderLanes(mapped);
    renderTimeline(mapped);
    renderDetail(mapped);
    renderActivities(activities);
  }

  function renderLanes(mapped) {
    const signature = JSON.stringify([taskId, mapped.length, mapped[0]?.id, mapped.at(-1)?.id]);
    if (signature === lanesSignature) return;
    lanesSignature = signature;
    const valid = mapped.filter(event => Number.isFinite(event.timestamp));
    $('scale-start').textContent = valid.length ? time(valid[0].timestamp) : '—';
    $('scale-end').textContent = valid.length ? time(valid.at(-1).timestamp) : '—';
    const span = valid.length ? Math.max(valid.at(-1).timestamp - valid[0].timestamp, 1) : 1;
    const fragment = document.createDocumentFragment();
    for (const [key, label] of [['sa', 'SA / Router'], ['worker', 'Worker'], ['tool', '工具'], ['permission', '权限流程']]) {
      const lane = node('div', '', 'lane');
      const track = node('div', '', 'lane-track');
      const categoryEvents = valid.filter(event => key === 'sa' ? ['sa', 'router'].includes(event.category) : event.category === key);
      // At most one mark per visual slot; the full records remain in the event list.
      const positions = new Set(categoryEvents.map(event => Math.min(99.5, Math.floor((event.timestamp - valid[0].timestamp) / span * 200) / 2)));
      for (const position of positions) {
        const marker = node('span', '', `lane-marker ${key}`);
        marker.style.left = position + '%';
        track.append(marker);
      }
      lane.append(node('span', label), track);
      fragment.append(lane);
    }
    $('timeline-lanes').replaceChildren(fragment);
  }

  function renderTimeline(mapped) {
    const visible = filteredEvents(mapped);
    const newestId = visible.at(-1)?.id ?? null;
    // Only new visible observations (or explicitly resumed following) move selection.
    // Health-only / empty polls must preserve the event and detail tab being inspected.
    if (follow && newestId !== lastTimelineEventId) selectedId = newestId;
    if (!mapped.some(event => event.id === selectedId)) selectedId = visible[0]?.id ?? null;
    lastTimelineEventId = newestId;
    const signature = JSON.stringify([taskId, mapped.length, mapped[0]?.id, mapped.at(-1)?.id, selectedId, category,
      $('event-search').value, $('source-filter').value, $('session-filter').value, follow, taskMissing]);
    if (signature === timelineSignature) return;
    timelineSignature = signature;
    const filtered = visible.length !== mapped.length;
    $('event-count').textContent = `${mapped.length} events`;
    $('visible-count').textContent = `${visible.length} / ${mapped.length} 条已加载事件`;
    $('filter-summary').hidden = !filtered;
    $('filter-text').textContent = `匹配 ${visible.length} 条事件`;
    const timeline = $('timeline');
    const previousScroll = timeline.scrollTop;
    const focusedId = document.activeElement?.dataset.event;
    const fragment = document.createDocumentFragment();
    let previousTurn;
    // Keep the DOM bounded while search still covers every loaded event.
    const windowed = visible.slice(-600);
    if (visible.length > windowed.length) fragment.append(node('p', `列表显示最后 ${windowed.length} 条匹配事件。可用搜索或会话筛选定位较早记录。`, 'filter-summary'));
    for (const event of windowed) {
      const turn = event.turnId ? `${event.sessionId}:${event.turnId}` : '';
      if (turn && previousTurn !== turn) {
        const label = node('div', '', 'turn-label');
        label.append(node('b', 'TURN'), node('span', short(event.turnId, 24)), node('span', event.role));
        fragment.append(label);
        previousTurn = turn;
      }
      const button = node('button', '', 'event');
      button.type = 'button';
      button.dataset.event = String(event.id);
      button.setAttribute('aria-pressed', String(event.id === selectedId));
      const symbol = node('span', event.failed ? '!' : event.category === 'permission' ? '◇' : event.category === 'tool' ? '›_' : '·', `event-symbol ${event.category}`);
      const body = node('span');
      const heading = node('span', '', 'event-name');
      heading.append(node('strong', event.title), node('span', event.role, 'event-role'));
      body.append(heading, node('span', event.sub, 'event-sub'));
      const metric = event.retention?.truncated || event.data.truncated ? '已截断' : event.source === 'codex_rollout' ? '诊断' : '';
      button.append(node('time', time(event.at)), symbol, body, node('span', metric, 'event-metric'));
      button.addEventListener('click', () => selectEvent(event.id));
      fragment.append(button);
    }
    if (!windowed.length) fragment.append(node('p', taskMissing ? '此任务不存在。' : !taskId ? '请选择任务。' : mapped.length ? '没有匹配的事件，可调整筛选条件。' : '尚无 Trace 记录。只展示采集启用后观察到的事件。', 'empty'));
    timeline.replaceChildren(fragment);
    if (follow) timeline.scrollTop = timeline.scrollHeight;
    else timeline.scrollTop = previousScroll;
    if (focusedId) Array.from(timeline.querySelectorAll('[data-event]')).find(element => element.dataset.event === focusedId)?.focus({ preventScroll: true });
  }

  function selectEvent(id) {
    selectedId = id;
    follow = false;
    updateFollow();
    for (const element of document.querySelectorAll('[data-event]')) element.setAttribute('aria-pressed', String(element.dataset.event === String(id)));
    renderDetail(events.map(normalizeEvent));
  }

  function renderDetail(mapped) {
    const event = mapped.find(value => value.id === selectedId);
    const signature = JSON.stringify([taskId, event?.id, detailView]);
    if (signature === detailSignature) return;
    detailSignature = signature;
    $('detail-id').textContent = event ? `#${event.id}` : '';
    $('detail-heading').textContent = event?.title || '选择左侧事件';
    $('detail-time').textContent = event ? time(event.at) : '';
    $('detail-sub').replaceChildren(...(event ? [event.sourceLabel, event.role, event.repository].filter(Boolean).map(value => node('span', value, 'tag')) : []));
    const fragment = document.createDocumentFragment();
    if (!event) fragment.append(node('p', '选择一个事件，查看实际参数与结果。', 'empty'));
    else {
      if (event.retention?.truncated || event.data.truncated) fragment.append(node('p', '此记录已按采集预算截断，不能当作完整请求或完整输出。', 'callout'));
      if (event.retention?.redacted) fragment.append(node('p', '此记录包含已过滤的敏感字段。', 'callout'));
      if (event.source === 'codex_rollout') fragment.append(node('p', 'Codex 客户端请求诊断。可能包含逻辑请求或续传引用，不代表服务端完整内部 Prompt；不提供精确的 system/tools/skills Token 分账。', 'callout'));
      if (detailView === 'json') fragment.append(node('pre', stringify(events.find(value => value.id === event.id)), 'codebox'));
      else if (detailView === 'io') {
        const input = event.data.request ?? (event.kind === 'protocol.send' ? event.params : Object.keys(event.args).length ? event.args : null);
        const output = event.data.response ?? event.result ?? (event.kind === 'protocol.receive' ? event.params : event.data.output ?? null);
        for (const [label, value] of [['输入', input], ['输出', output]]) {
          fragment.append(node('h3', label, 'content-label'), node('pre', value === null ? '此事件未记录此项；请查看 JSON。' : stringify(value), 'codebox'));
        }
      } else {
        fragment.append(node('p', event.body || `${event.sourceLabel} 观察到 ${event.method}。`, 'detail-summary'));
        const metadata = node('dl', '', 'meta-grid');
        for (const [label, value] of [['Task', event.taskId], ['Run', event.runId], ['Session', event.sessionId], ['Turn', event.turnId], ['Item / Call', event.callId || event.itemId], ['来源', event.sourceLabel]]) {
          const cell = node('div');
          cell.append(node('dt', label), node('dd', value || '—'));
          metadata.append(cell);
        }
        fragment.append(metadata);
        const content = event.command || event.body || event.data.request || event.data.response || event.result || event.data;
        fragment.append(node('h3', event.command ? '实际命令' : event.source === 'codex_rollout' ? '诊断内容' : '事件内容', 'content-label'), node('pre', stringify(content), 'codebox'));
        if (event.args.old_text !== undefined || event.args.new_text !== undefined) {
          fragment.append(node('h3', '工具提交的替换内容', 'content-label'), node('pre', stringify({ path: event.path, old_text: event.args.old_text, new_text: event.args.new_text }), 'codebox'));
        }
      }
    }
    const content = $('detail-content');
    const scroll = content.scrollTop;
    content.replaceChildren(fragment);
    content.scrollTop = scroll;
  }

  function renderActivities(activities) {
    for (const key of ['files', 'commands', 'permissions', 'sessions']) $('count-' + key).textContent = String(activities[key].length);
    const query = $('activity-search').value.toLowerCase().trim();
    const signature = JSON.stringify([taskId, events.length, events[0]?.id, events.at(-1)?.id, activityView, query]);
    if (signature === activitySignature) return;
    activitySignature = signature;
    const rows = activities[activityView].filter(event => !query || stringify({ data: event.data, path: event.path, command: event.command, session: event.sessionId, title: event.title }).toLowerCase().includes(query));
    const fragment = document.createDocumentFragment();
    if (!rows.length) fragment.append(node('p', query ? '没有匹配的活动记录。' : '尚未观察到此类活动；未采集不代表未执行。', 'empty'));
    else {
      const table = node('table', '', 'activity-table');
      const head = node('thead');
      const tr = node('tr');
      const headings = { files: ['文件', '仓库', '行为 / 状态', '来源'], commands: ['命令', '仓库', '退出码 / 状态', '来源'], permissions: ['权限事件', '仓库 / 会话', '时间', '来源'], sessions: ['Session', '角色', '已观察 Turn', '最近时间'] }[activityView];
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
        values.forEach((value, index) => {
          const cell = node('td');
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
    $('follow').textContent = follow ? '暂停跟随' : '恢复跟随';
    $('follow-state').textContent = follow ? '自动跟随已开启' : '已暂停跟随 · 仍在接收事件';
  }

  function bindTabs(selector, callback) {
    const buttons = Array.from(document.querySelectorAll(selector));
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

  $('task-select').addEventListener('change', event => chooseTask(event.target.value));
  $('refresh').addEventListener('click', () => { lastStateRead = 0; void poll(); });
  $('follow').addEventListener('click', () => { follow = !follow; if (follow) lastTimelineEventId = null; updateFollow(); render(); });
  $('filter-toggle').addEventListener('click', () => {
    const expanded = $('filter-toggle').getAttribute('aria-expanded') === 'true';
    $('filter-toggle').setAttribute('aria-expanded', String(!expanded)); $('extra-filters').hidden = expanded;
  });
  for (const button of document.querySelectorAll('[data-kind]')) button.addEventListener('click', () => {
    category = button.dataset.kind;
    for (const other of document.querySelectorAll('[data-kind]')) other.setAttribute('aria-pressed', String(other === button));
    render();
  });
  for (const id of ['event-search', 'activity-search', 'source-filter', 'session-filter']) $(id).addEventListener(id.endsWith('filter') ? 'change' : 'input', render);
  $('clear-filters').addEventListener('click', () => {
    category = 'all';
    for (const id of ['event-search', 'source-filter', 'session-filter']) $(id).value = '';
    for (const button of document.querySelectorAll('[data-kind]')) button.setAttribute('aria-pressed', String(button.dataset.kind === 'all'));
    render();
  });
  bindTabs('[data-detail]', button => { detailView = button.dataset.detail; $('detail-content').setAttribute('aria-labelledby', button.id); renderDetail(events.map(normalizeEvent)); });
  bindTabs('[data-activity]', button => { activityView = button.dataset.activity; $('activity-content').setAttribute('aria-labelledby', button.id); renderActivities(collectActivities(events)); });
  for (const anchor of document.querySelectorAll('[data-nav-tab]')) anchor.addEventListener('click', () => $('tab-' + anchor.dataset.navTab).click());
  render();
  void poll();
  // This timer queries local observations only. It never resumes the Worker.
  setInterval(() => { if (!document.hidden) void poll(); }, 1000);
  document.addEventListener('visibilitychange', () => { if (!document.hidden) void poll(); });
}
