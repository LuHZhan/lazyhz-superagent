// Trace remains an optional extension and inherits the workbench appearance when embedded.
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
bindAppearance();

const $ = id => document.getElementById(id);
const query = new URLSearchParams(location.search);
const preview = query.get('preview') === '1';
$('preview-bar').hidden = !preview;
$('preview-link').hidden = preview;
if (preview) document.querySelector('.strip-mark').href = '/?preview=1';
const hash = location.hash.slice(1);
// Remove obsolete access credentials without treating ordinary page anchors as secrets.
try { sessionStorage.removeItem('sac-token'); } catch { /* Storage may be disabled. */ }
if (/^[a-f0-9]{64}$/i.test(hash)) {
  history.replaceState(null, '', location.pathname + location.search);
}
const labels = { queued: '排队中', running: '执行中', waiting: '等待回复', completed: '本轮完成', paused: '已暂停', uncertain: '待核对', failed: '失败' };
const sourceNames = new Map(Object.entries({ coding: 'CODING', localhost: 'localhost', github: 'GitHub', slack: 'Slack', email: '邮件', demo: '演示' }));
function sourceKey(source) {
  const key = typeof source === 'string' ? source.trim().toLowerCase() : '';
  return key === 'local' ? 'localhost' : key === 'mail' ? 'email' : key;
}
const sourceName = source => sourceNames.get(source) ?? (source || '未知信道');
let taskFilter = '';
const outcomes = { queued: '任务正在排队。', running: 'SA 正在处理这项任务。', paused: '任务已暂停。', uncertain: '需要核对原会话的执行结果。', failed: '本次执行失败。' };
const roles = { user: '你', assistant: 'SuperAgent', system: '系统' };
let tasks = [];
const selectionKey = preview ? 'sa-preview-selected-task' : 'sa-selected-task';
const viewKey = selectionKey + '-view';
if (query.get('home') === '1') {
  sessionStorage.setItem(viewKey, 'home');
  query.delete('home');
  history.replaceState(null, '', location.pathname + (query.size ? '?' + query.toString() : '') + location.hash);
}
let selected = sessionStorage.getItem(viewKey) === 'thread' ? sessionStorage.getItem(selectionKey) : null;
let canCreate = false;
let traceAvailable = false;
let creating = false;
let runtimeMode;
let localProjects = [];
let projectsSnapshot;
const creationAttempts = new Map();
let listSnapshot;
let previousMessages = [];
let repositorySnapshot;
let repositoryRows = new Map();
let displayedTask;
let draftKey;
let draftAction;
let refreshVersion = 0;
let savingRouterThinking = false;
const pending = new Set();
let taskModule = 'chat';
let traceMount;
let verificationMount;
const taskModules = ['chat', 'trace', 'verification'];

function visibleTaskModules() {
  if (preview || !displayedTask) return ['chat'];
  return traceAvailable ? taskModules : ['chat', 'verification'];
}

function clearVerificationMount() {
  verificationMount?.controller.abort();
  verificationMount = null;
  $('task-verification-content').replaceChildren();
}

async function loadTaskVerification(taskId) {
  if (verificationMount?.taskId === taskId) {
    verificationMount.page?.refresh();
    return;
  }
  clearVerificationMount();
  const mount = { taskId, controller: new AbortController() };
  verificationMount = mount;
  const status = $('task-verification-status');
  const fallback = $('task-verification-fallback');
  fallback.hidden = true;
  status.textContent = '正在加载测试计划…';
  status.hidden = false;
  try {
    const { mountVerification } = await import('/verification.js');
    if (mount.controller.signal.aborted) return;
    const task = tasks.find(item => item.id === taskId);
    mount.page = await mountVerification($('task-verification-content'), task, mount.controller.signal);
    if (verificationMount === mount) status.hidden = true;
  } catch {
    if (verificationMount !== mount) return;
    clearVerificationMount();
    status.textContent = '暂时无法加载测试计划，请重新切换到「测试」或独立打开。';
    fallback.href = '/verification?task=' + encodeURIComponent(taskId);
    fallback.hidden = false;
  }
}

function clearTraceMount() {
  traceMount?.controller.abort();
  traceMount = null;
  $('task-trace-content').replaceChildren();
}

async function loadTaskTrace(taskId) {
  if (traceMount?.taskId === taskId) {
    traceMount.page?.refresh();
    return;
  }
  clearTraceMount();
  const mount = { taskId, controller: new AbortController() };
  traceMount = mount;
  const status = $('task-trace-status');
  status.textContent = '正在加载执行轨迹…';
  status.hidden = false;
  $('task-trace-fallback').hidden = true;
  try {
    const { mountTrace } = await import('/trace.js');
    if (mount.controller.signal.aborted) return;
    mount.page = await mountTrace($('task-trace-content'), taskId, mount.controller.signal, {
      onReturnToChat: returnToTaskChat, onBrowseTasks: showTaskList,
    });
    if (traceMount === mount) status.hidden = true;
  } catch {
    if (traceMount !== mount) return;
    status.textContent = '执行轨迹暂时无法加载。';
    $('task-trace-fallback').hidden = false;
  }
}

function showTaskModule(module, { focusPanel = true } = {}) {
  taskModule = visibleTaskModules().includes(module) ? module : 'chat';
  const traceOpen = taskModule === 'trace';
  const detail = $('detail');
  detail.dataset.module = taskModule;
  detail.hidden = !traceOpen && !displayedTask;
  $('start-page').hidden = traceOpen || Boolean(displayedTask);
  updateRailNavigation();
  for (const name of taskModules) {
    const active = taskModule === name;
    const panel = $('task-' + name + '-panel');
    panel.inert = !active;
    panel.hidden = !active;
    const tab = $('task-' + name + '-tab');
    tab.setAttribute('aria-selected', String(active));
    tab.tabIndex = active ? 0 : -1;
  }
  if (focusPanel && taskModule !== 'chat') $(`task-${taskModule}-panel`).focus({ preventScroll: true });
  if (traceOpen) void loadTaskTrace(displayedTask);
  if (taskModule === 'verification') void loadTaskVerification(displayedTask);
}

function updateRailNavigation() {
  const currentTask = $('rail-current-task');
  currentTask.disabled = tasks.length === 0;
  currentTask.setAttribute('aria-pressed', String(Boolean(displayedTask)));
  $('go-home').setAttribute('aria-pressed', String(!displayedTask && taskModule !== 'trace'));
}

async function returnToTaskChat(taskId) {
  if (taskId && taskId !== displayedTask) {
    const mount = traceMount;
    const matches = task => task.id === taskId || task.mergedTaskIds?.includes(taskId);
    if (!tasks.some(matches)) await refresh();
    if (traceMount !== mount || taskModule !== 'trace') return;
    const task = tasks.find(matches);
    if (task) {
      openTask(task.id);
      return;
    }
    $('action-feedback').textContent = '所选任务已不可用，已返回原任务。';
  }
  showTaskModule('chat');
  $(displayedTask ? 'task-chat-tab' : 'go-home').focus({ preventScroll: true });
}

const taskTabs = $('task-tabs');
let tabSwipeStart;
let tabSwipeHandled = false;
function selectTaskTab(module) {
  if (module !== taskModule) showTaskModule(module, { focusPanel: false });
  $(`task-${taskModule}-tab`).focus({ preventScroll: true });
}

function adjacentTaskTab(direction) {
  const visible = visibleTaskModules();
  return visible[visible.indexOf(taskModule) + direction] ?? taskModule;
}

taskTabs.onpointerdown = event => {
  tabSwipeStart = event.isPrimary && event.button === 0 ? { x: event.clientX, y: event.clientY } : null;
  tabSwipeHandled = false;
};
taskTabs.onpointerup = event => {
  if (!tabSwipeStart || !event.isPrimary) return;
  const distance = event.clientX - tabSwipeStart.x;
  const verticalDistance = event.clientY - tabSwipeStart.y;
  tabSwipeStart = null;
  if (Math.abs(distance) < 24 || Math.abs(distance) <= Math.abs(verticalDistance)) return;
  tabSwipeHandled = true;
  selectTaskTab(adjacentTaskTab(distance > 0 ? 1 : -1));
};
taskTabs.onpointercancel = () => { tabSwipeStart = null; };

for (const name of taskModules) {
  const tab = $('task-' + name + '-tab');
  tab.onclick = event => {
    if (!tabSwipeHandled || event.detail === 0) selectTaskTab(name);
  };
}

document.addEventListener('keydown', event => {
  if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key) || event.defaultPrevented ||
      event.isComposing || event.keyCode === 229 || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey ||
      !displayedTask || !taskTabs.getClientRects().length) return;

  const path = event.composedPath();
  const inTaskTabs = path.includes(taskTabs);
  if (!inTaskTabs) {
    if (event.key === 'Home' || event.key === 'End' || window.getSelection()?.isCollapsed === false) return;
    const localControl = 'input, textarea, select, dialog, [role="textbox"], [role="combobox"], [role="listbox"], [role="slider"], [role="spinbutton"], [role="menu"], [role="menubar"], [role="tree"], [role="radiogroup"], [role="grid"], [role="tablist"]';
    if (path.some(target => target.isContentEditable || target.matches?.(localControl))) return;
  }
  const next = event.key === 'Home' ? 'chat' : event.key === 'End' ? visibleTaskModules().at(-1)
    : adjacentTaskTab(event.key === 'ArrowLeft' ? -1 : 1);
  if (!inTaskTabs && next === taskModule) return;
  event.preventDefault();
  selectTaskTab(next);
});

$('task-trace-retry').onclick = () => {
  clearTraceMount();
  if (taskModule === 'trace') void loadTaskTrace(displayedTask ?? '');
};
$('task-trace-back').onclick = () => void returnToTaskChat();

// Keep fixtures and simulated actions on this side of the API boundary.
const previewKey = 'sa-workbench-preview-v1';
function previewMessage(role, text, at = Date.now()) {
  return { id: crypto.randomUUID(), at, role, text };
}

function loadPreview() {
  const saved = sessionStorage.getItem(previewKey);
  if (saved) return JSON.parse(saved);
  const now = Date.now();
  const examples = JSON.parse($('preview-examples').textContent);
  const tasks = examples.map((sample, index) => {
    const id = 'preview-' + sample.issue;
    const start = now - (examples.length - index) * 600000;
    return {
      ...sample, id, source: 'coding', threadId: 'session-' + id,
      questionId: sample.status === 'waiting' ? id + '-question' : null,
      retryable: sample.status === 'failed', reconcilable: sample.status === 'uncertain',
      finishAt: sample.status === 'running' ? now + 60000 : null,
      messages: sample.messages.map(([role, text], n) => previewMessage(role, text, start + n * 40000)),
    };
  });
  const state = { mode: 'preview', source: 'CODING · 模拟接入', lastScan: now, tasks };
  sessionStorage.setItem(previewKey, JSON.stringify(state));
  return state;
}

function previewApi(path, body) {
  const state = loadPreview();
  const save = () => sessionStorage.setItem(previewKey, JSON.stringify(state));
  if (path === '/api/state') {
    let changed = false;
    for (const task of state.tasks) {
      if (task.status !== 'running' || task.finishAt > Date.now()) continue;
      task.status = 'completed';
      task.messages.push(previewMessage('assistant', task.resultText ?? '样例检查已完成。两次动画由同一切换事件触发，建议合并重复订阅。', task.finishAt));
      changed = true;
    }
    if (changed) save();
    return state;
  }
  if (path === '/api/demo') {
    const id = 'preview-' + crypto.randomUUID();
    state.tasks.push({
      id, source: 'demo', issue: body.issue, title: body.title, status: 'waiting',
      threadId: 'session-' + id, questionId: id + '-question',
      messages: [previewMessage('user', body.instruction), previewMessage('assistant', '收到。请补充出现问题的操作步骤，以及你预期看到的结果。')],
    });
    save();
    return { taskId: id };
  }
  const match = /^\/api\/tasks\/([^/]+)\/(reply|retry|reconcile)$/.exec(path);
  const task = match && state.tasks.find(item => item.id === match[1]);
  if (!task) throw new Error('预览任务不存在。');
  const action = match[2];
  if (action === 'reconcile' && task.reconcilable) {
    task.status = 'completed';
    task.reconcilable = false;
    task.messages.push(previewMessage('system', '已核对样例构建记录，最后一步执行成功。'));
  } else if (action === 'retry' && task.retryable) {
    task.retryable = false;
    task.error = '';
    task.status = 'running';
    task.messages.push(previewMessage('system', '已重新开始生成资源清单。'));
    task.resultText = '样例资源目录读取成功，资源清单已生成。';
  } else if (action === 'reply' && task.status === 'waiting' && body.questionId === task.questionId) {
    task.messages.push(previewMessage('user', body.text));
    task.status = 'running';
    task.questionId = null;
    task.resultText = '已记录你补充的信息，本轮模拟处理完成。';
  } else {
    throw new Error('任务状态已更新，请查看当前可用的操作。');
  }
  if (task.status === 'running') task.finishAt = Date.now() + 1800;
  save();
  return { taskId: task.id, confirmed: action === 'reconcile' };
}

async function api(path, body) {
  if (preview) return previewApi(path, body);
  const response = await fetch(path, {
    method: body ? 'POST' : 'GET',
    headers: { 'Content-Type': 'application/json' },
    body: body ? JSON.stringify(body) : undefined,
  });
  if (response.status === 403) throw new Error('请求来源被拒绝，请从本机工作台地址直接打开页面。');
  const result = await response.json();
  if (!response.ok) throw new Error(result.error ?? '请求失败');
  return result;
}

function node(tag, text, className) {
  const element = document.createElement(tag);
  element.textContent = text;
  if (className) element.className = className;
  return element;
}

function renderLocalProjects(projects) {
  localProjects = projects.filter(project => typeof project.id === 'string' && project.id);
  const signature = JSON.stringify(localProjects);
  if (signature === projectsSnapshot) return;
  projectsSnapshot = signature;
  for (const id of ['start-project', 'create-project']) {
    const select = $(id);
    const previous = select.value;
    const options = localProjects.map(project => {
      const option = node('option', project.description ? `${project.id} · ${project.description}` : project.id);
      option.value = project.id;
      return option;
    });
    if (!options.length) {
      const option = node('option', '尚未配置可用的仓库项目');
      option.value = '';
      options.push(option);
    }
    select.replaceChildren(...options);
    if (localProjects.some(project => project.id === previous)) select.value = previous;
  }
}

async function createTask(input, formKey) {
  const realWorker = runtimeMode === 'worker';
  if (realWorker && !localProjects.some(project => project.id === input.project)) {
    throw new Error('请先选择已配置的仓库项目。');
  }
  const body = realWorker
    ? { project: input.project, title: input.title, instruction: input.instruction, description: input.description ?? '' }
    : { title: input.title, instruction: input.instruction, description: input.description ?? '', issue: input.issue };
  const criteriaBox = $(formKey === 'detail' ? 'task-criteria' : 'start-criteria');
  if (criteriaBox?.value?.trim()) body.criteria = criteriaBox.value.trim();
  const path = realWorker ? '/api/tasks' : '/api/demo';
  const signature = JSON.stringify([path, body]);
  let attempt = creationAttempts.get(formKey);
  if (attempt?.signature !== signature) {
    const eventId = crypto.randomUUID();
    attempt = { signature, body: { ...body, eventId } };
    if (!realWorker && !attempt.body.issue) attempt.body.issue = 'DEMO-' + eventId.slice(0, 8);
    creationAttempts.set(formKey, attempt);
  }
  // A connection error does not prove that task creation failed. Reuse its event ID on retry.
  const result = await api(path, attempt.body);
  if (criteriaBox) criteriaBox.value = '';
  creationAttempts.delete(formKey);
  return result;
}

function openTask(id, module = 'chat') {
  taskModule = module;
  selected = id;
  sessionStorage.setItem(selectionKey, id);
  sessionStorage.setItem(viewKey, 'thread');
  $('workbench').classList.remove('list-open');
  render();
  $(taskModule === 'chat' ? 'chat-title' : `task-${taskModule}-panel`).focus({ preventScroll: true });
}

let defectSnapshot;
let codingState = [];
let inboxChannel = '';
let inboxInitialized = false;
let reviewedDefect;
let approvingDefect = false;
let worktreeAvailable = false;
let selectingDefects = false;
let visiblePendingDefects = [];
const selectedDefects = new Set();
let batchReviews = [];
let batchApproved = 0;
let approvingBatch = false;

function defectInstruction(defect) {
  return defect.suggestedInstruction || '排查此缺陷，核对复现步骤和预期结果。';
}

async function approveCodingDefect(defect, instruction, workspaceKind, mergeMode, criteria = '') {
  return api(`/api/coding/defects/${encodeURIComponent(defect.issue)}/approve`,
    { draftId: defect.draftId, instruction, workspaceKind, mergeMode, ...(criteria ? {criteria} : {}) });
}

function batchSelectionStatus() {
  $('coding-batch-count').textContent = `已选 ${selectedDefects.size} 项`;
  $('coding-batch-review-open').disabled = !selectedDefects.size;
}

function reviewDefect(defect) {
  reviewedDefect = defect;
  const actionable = !defect.closed && !defect.taskId;
  $('coding-review-title').textContent = `#${defect.issue} ${defect.title}`;
  $('coding-review-meta').textContent = [`处理人 ID ${defect.assigneeId}`, ...defect.labels.map(label => label.name)].join(' · ');
  $('coding-review-description').textContent = defect.description || '暂无描述';
  $('coding-review-link').href = defect.url;
  $('coding-instruction').value = defectInstruction(defect);
  $('coding-criteria').value = '';
  $('coding-criteria').disabled = !actionable;
  $('coding-worktree-option').disabled = !worktreeAvailable;
  $('coding-workspace-mode').value = worktreeAvailable ? 'worktree' : 'clone';
  $('coding-workspace-hint').textContent = worktreeAvailable
    ? '两种模式都根据远端基线创建任务分支。需要在容器内直接运行 Git 时，请选独立 clone。'
    : '此后台尚未启用 Docker worktree，当前可选独立 clone。';
  $('coding-merge-mode').value = 'review';
  $('coding-review-input').hidden = !actionable;
  $('coding-instruction').disabled = !actionable;
  $('coding-approve').hidden = !actionable;
  $('coding-open-task').hidden = !defect.taskId;
  $('coding-review-error').textContent = '';
  $('coding-review').showModal();
}

function inboxExcerpt(description) {
  let attachments = 0;
  const summary = description
    .replace(/!\[[^\]\n]*\]\([^)]+\)/g, () => { attachments += 1; return ' '; })
    .replace(/\[([^\]\n]+)\]\([^)]+\)/g, (_, label) => /^https?:\/\//i.test(label) ? '参考链接' : label)
    .replace(/\s+/g, ' ').trim();
  return attachments ? [summary, `${attachments} 个附件`].filter(Boolean).join(' · ') : summary;
}

function renderCodingDefects(defects, lastScan, sourceError, localEnabled = false) {
  codingState = [defects, lastScan, sourceError, localEnabled];
  const channels = new Set();
  const codingEnabled = Array.isArray(defects);
  const entries = (codingEnabled ? defects : []).map(defect => ({
    source: 'coding', ref: '#' + defect.issue, title: defect.title,
    description: defect.suggestedInstruction || defect.description || `处理人 ID ${defect.assigneeId}`,
    status: defect.closed ? 'closed' : defect.taskId ? 'accepted' : 'pending', defect,
  }));
  if (codingEnabled) channels.add('coding');
  if (localEnabled) channels.add('localhost');
  for (const task of [...tasks].reverse()) {
    const source = sourceKey(task.source);
    if (!source || source === 'coding') continue;
    channels.add(source);
    entries.push({ source, ref: task.issue, title: task.title, status: 'accepted', taskId: task.id,
      description: task.description || task.instruction || '' });
  }
  $('coding-inbox').hidden = false;
  if (!inboxInitialized) {
    inboxInitialized = true;
    if (!codingEnabled && channels.size) $('coding-filter').value = 'accepted';
  }
  if (inboxChannel && !channels.has(inboxChannel)) inboxChannel = '';
  const filter = $('coding-filter').value;
  const query = $('inbox-search').value.trim().toLowerCase();
  const candidates = entries.filter(entry => (filter === 'all' || entry.status === filter) &&
    (!query || [entry.ref, entry.title, entry.description, sourceName(entry.source)].some(value => String(value ?? '').toLowerCase().includes(query))));
  const visible = candidates.filter(entry => !inboxChannel || entry.source === inboxChannel);
  visiblePendingDefects = filter === 'pending' ? visible.map(entry => entry.defect) : [];
  if (filter !== 'pending') selectingDefects = false;
  const visibleIssues = new Set(visiblePendingDefects.map(defect => defect.issue));
  for (const issue of selectedDefects) {
    if (!visibleIssues.has(issue)) selectedDefects.delete(issue);
  }
  $('coding-multiselect').hidden = !visiblePendingDefects.length && !selectingDefects;
  $('coding-multiselect').textContent = selectingDefects ? '退出多选' : '多选';
  $('coding-multiselect').setAttribute('aria-pressed', String(selectingDefects));
  $('coding-batch-bar').hidden = !selectingDefects;
  batchSelectionStatus();
  const tally = new Map();
  for (const entry of candidates) tally.set(entry.source, (tally.get(entry.source) ?? 0) + 1);
  const scanError = !inboxChannel || inboxChannel === 'coding' ? sourceError : '';
  const signature = JSON.stringify([filter, query, inboxChannel, visible, [...channels], [...tally], Boolean(lastScan), scanError, selectingDefects]);
  if (signature === defectSnapshot) return;
  defectSnapshot = signature;
  const focusedChannel = document.activeElement?.dataset.channel;
  const buttons = ['', ...channels].map(channel => {
    const button = node('button', channel ? sourceName(channel) : '全部信道', 'inbox-channel');
    button.type = 'button';
    button.dataset.channel = channel;
    button.append(node('span', channel ? tally.get(channel) ?? 0 : candidates.length, 'workbench-count'));
    button.setAttribute('aria-pressed', String(channel === inboxChannel));
    button.onclick = () => { inboxChannel = channel; renderCodingDefects(...codingState); };
    return button;
  });
  $('inbox-channels').replaceChildren(...buttons);
  if (focusedChannel !== undefined) buttons.find(button => button.dataset.channel === focusedChannel)?.focus({ preventScroll: true });
  $('coding-count').textContent = `${visible.length} 条`;
  $('coding-empty').hidden = Boolean(visible.length) && !scanError;
  const empty = { pending: '暂无待审批事项。', accepted: '暂无已受理事项。', closed: '暂无已关闭事项。', all: '当前没有事项。' };
  $('coding-empty').textContent = scanError ? `最近扫描异常 · ${scanError}`
    : !channels.size ? '暂无已接入的信道。'
    : query ? '没有匹配的事项。'
    : codingEnabled && !lastScan && !defects.length && filter === 'pending' && (!inboxChannel || inboxChannel === 'coding')
      ? '等待首次扫描 CODING。' : empty[filter];
  const focusedEntry = document.activeElement?.dataset.inboxEntry;
  const focusedCheckbox = document.activeElement?.dataset.batchIssue;
  const focusable = [];
  const rows = visible.map(entry => {
    const row = node('button', '', 'recent-row defect-row');
    row.type = 'button';
    row.dataset.inboxEntry = entry.defect ? 'coding:' + entry.defect.issue : entry.taskId;
    const copy = node('span', '', 'recent-copy');
    const meta = node('span', '', 'inbox-row-meta');
    meta.append(node('span', sourceName(entry.source), 'channel-label'), node('span', entry.ref ?? '', 'inbox-ref'));
    const excerpt = inboxExcerpt(entry.description);
    if (excerpt) meta.append(node('span', excerpt, 'recent-excerpt'));
    copy.append(node('span', entry.title, 'recent-title'), meta);
    row.append(copy, node('span', { closed: '已关闭', accepted: '已受理', pending: '待审批' }[entry.status], 'badge ' + (entry.status === 'accepted' ? 'completed' : '')));
    row.onclick = () => entry.defect ? reviewDefect(entry.defect) : openTask(entry.taskId);
    focusable.push(row);
    if (!selectingDefects) return row;
    const issue = entry.defect.issue;
    const checkbox = node('input', '');
    checkbox.type = 'checkbox';
    checkbox.checked = selectedDefects.has(issue);
    checkbox.dataset.batchIssue = issue;
    checkbox.setAttribute('aria-label', `选择 #${issue} ${entry.title}`);
    checkbox.onchange = () => {
      if (checkbox.checked) selectedDefects.add(issue);
      else selectedDefects.delete(issue);
      batchSelectionStatus();
    };
    row.onclick = () => {
      checkbox.checked = !checkbox.checked;
      checkbox.onchange();
    };
    const wrapper = node('div', '', 'defect-batch-row');
    wrapper.append(checkbox, row);
    focusable.push(checkbox);
    return wrapper;
  });
  $('coding-defects').replaceChildren(...rows);
  if (focusedEntry) focusable.find(row => row.dataset.inboxEntry === focusedEntry)?.focus({ preventScroll: true });
  if (focusedCheckbox) focusable.find(row => row.dataset.batchIssue === focusedCheckbox)?.focus({ preventScroll: true });
}

$('coding-filter').value = 'pending';
$('coding-filter').onchange = () => renderCodingDefects(...codingState);
$('inbox-search').oninput = () => renderCodingDefects(...codingState);
$('coding-multiselect').onclick = () => {
  selectingDefects = !selectingDefects;
  selectedDefects.clear();
  $('coding-batch-status').textContent = '';
  renderCodingDefects(...codingState);
};
$('coding-batch-review-open').onclick = () => {
  const defects = visiblePendingDefects.filter(defect => selectedDefects.has(defect.issue));
  if (!defects.length || approvingBatch) return;
  batchApproved = 0;
  batchReviews = defects.map(defect => {
    const item = node('div', '', 'coding-batch-item');
    const label = node('label', `#${defect.issue} ${defect.title}`);
    const instruction = node('textarea', '');
    instruction.value = defectInstruction(defect);
    instruction.maxLength = 12000;
    instruction.rows = 2;
    instruction.required = true;
    const error = node('p', '', 'error');
    label.append(instruction);
    item.append(label, error);
    return { defect, item, instruction, error };
  });
  $('coding-batch-title').textContent = `批量审批 ${defects.length} 项 CODING 缺陷`;
  $('coding-batch-items').replaceChildren(...batchReviews.map(review => review.item));
  $('coding-batch-worktree-option').disabled = !worktreeAvailable;
  $('coding-batch-workspace').value = worktreeAvailable ? 'worktree' : 'clone';
  $('coding-batch-dialog-status').textContent = '';
  $('coding-batch-status').textContent = '';
  $('coding-batch-approve').textContent = '批量批准并启动 Worker';
  $('coding-batch-review').showModal();
};
$('coding-batch-close').onclick = () => $('coding-batch-review').close();
$('coding-batch-review').addEventListener('cancel', event => {
  if (approvingBatch) event.preventDefault();
});
$('coding-batch-form').onsubmit = async event => {
  event.preventDefault();
  if (approvingBatch || !batchReviews.length) return;
  const blank = batchReviews.find(review => !review.instruction.value.trim());
  if (blank) {
    $('coding-batch-dialog-status').textContent = `请填写 #${blank.defect.issue} 的任务指令。`;
    blank.instruction.focus();
    return;
  }
  const controls = [$('coding-batch-approve'), $('coding-batch-close'), $('coding-batch-workspace'),
    ...batchReviews.map(review => review.instruction)];
  approvingBatch = true;
  for (const control of controls) control.disabled = true;
  $('coding-batch-dialog-status').textContent = `正在提交 ${batchReviews.length} 项审批…`;
  const workspaceKind = $('coding-batch-workspace').value;
  const results = await Promise.allSettled(batchReviews.map(({ defect, instruction, error }) => {
    error.textContent = '';
    return approveCodingDefect(defect, instruction.value.trim(), workspaceKind, 'review');
  }));
  batchReviews = batchReviews.filter(({ defect, error }, index) => {
    const result = results[index];
    if (result.status === 'rejected') {
      error.textContent = result.reason?.message || '审批失败，请稍后重试。';
      return true;
    }
    selectedDefects.delete(defect.issue);
    batchApproved++;
    return false;
  });
  const summary = `已提交 ${batchApproved} 项` + (batchReviews.length ? `，失败 ${batchReviews.length} 项。` : '。');
  $('coding-batch-status').textContent = summary;
  if (batchReviews.length) {
    $('coding-batch-items').replaceChildren(...batchReviews.map(review => review.item));
    $('coding-batch-dialog-status').textContent = summary;
    $('coding-batch-approve').textContent = '重试失败项';
  } else {
    selectingDefects = false;
    selectedDefects.clear();
    $('coding-batch-review').close();
  }
  await refresh();
  renderCodingDefects(...codingState);
  approvingBatch = false;
  for (const control of controls) control.disabled = false;
};
$('coding-review-close').onclick = () => $('coding-review').close();
$('coding-review').addEventListener('cancel', event => {
  if (approvingDefect) event.preventDefault();
});
$('coding-open-task').onclick = () => {
  $('coding-review').close();
  openTask(reviewedDefect.taskId);
};
$('coding-review-form').onsubmit = async event => {
  event.preventDefault();
  const defect = reviewedDefect;
  const instruction = $('coding-instruction').value.trim();
  if (!defect || defect.closed || defect.taskId || approvingDefect || !instruction) return;
  approvingDefect = true;
  $('coding-approve').disabled = $('coding-review-close').disabled = $('coding-instruction').disabled = true;
  $('coding-review-error').textContent = '';
  try {
    const result = await approveCodingDefect(defect, instruction, $('coding-workspace-mode').value, $('coding-merge-mode').value,
      $('coding-criteria').value.trim());
    $('coding-review').close();
    await refresh();
    openTask(result.taskId);
  } catch (error) {
    $('coding-review-error').textContent = error.message;
  } finally {
    approvingDefect = false;
    $('coding-approve').disabled = $('coding-review-close').disabled = $('coding-instruction').disabled = false;
  }
};

let recentSnapshot, recentView = '';
function messageTime(message) {
  const stamp = new Date(message?.at).getTime();
  return Number.isFinite(stamp) ? stamp : 0;
}

for (const button of document.querySelectorAll('[data-view]')) {
  button.onclick = () => {
    recentView = button.dataset.view;
    for (const view of document.querySelectorAll('[data-view]')) view.setAttribute('aria-pressed', String(view === button));
    renderRecent();
  };
}
function renderRecent() {
  const matching = recentView ? tasks.filter(task => task.status === recentView) : tasks;
  const recent = matching.map(task => {
    const last = task.messages.at(-1);
    return {
      id: task.id, source: sourceKey(task.source), title: task.title, issue: task.issue, status: task.status,
      at: messageTime(last),
      excerpt: last?.text?.slice(0, 160).replace(/\s+/g, ' ').trim() || '',
    };
  }).reverse().sort((a, b) => b.at - a.at);
  if (!recentView) recent.splice(5);
  $('card-check').hidden = !tasks.some(t => t.reconcilable || t.retryable);
  const signature = JSON.stringify([recentView, recent]);
  if (signature === recentSnapshot) return;
  recentSnapshot = signature;
  const list = document.createDocumentFragment();
  for (const task of recent) {
    const row = node('button', '', 'recent-row');
    row.type = 'button';
    row.onclick = () => openTask(task.id);
    row.title = task.title;
    const date = task.at ? new Date(task.at) : null;
    const time = node('time', date ? date.toLocaleString('zh-CN', { month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit' }) : '');
    if (date) time.dateTime = date.toISOString();
    const copy = node('span', '', 'recent-copy');
    copy.append(node('span', task.title, 'recent-title'));
    const meta = node('span', '', 'inbox-row-meta');
    if (task.source) meta.append(node('span', sourceName(task.source), 'channel-label'));
    if (task.issue) meta.append(node('span', task.issue, 'inbox-ref'));
    if (task.excerpt && task.excerpt !== task.title) meta.append(node('span', task.excerpt, 'recent-excerpt'));
    copy.append(meta);
    const trailing = node('span', '', 'recent-status');
    trailing.append(node('span', labels[task.status] ?? task.status, 'badge ' + task.status), time);
    row.append(copy, trailing);
    list.append(row);
  }
  if (!recent.length) list.append(node('p', recentView === 'waiting' ? '没有等待回复的任务' : recentView === 'running' ? '没有正在执行的任务' : '还没有任务', 'list-empty'));
  $('recent-tasks').replaceChildren(list);
}

function renderList() {
  updateRailNavigation();
  const query = $('task-search').value.trim().toLowerCase().replace(/^#\s*/, '');
  const matching = [...tasks].reverse().filter(task =>
    [task.title, task.issue, sourceName(sourceKey(task.source))].some(value => String(value ?? '').toLowerCase().includes(query))
  ).map(({ id, source, issue, title, status }) => ({ id, source: sourceKey(source), issue, title, status }));
  const matches = (status, filter) => !filter || (filter === 'active'
    ? ['queued', 'running', 'waiting'].includes(status) : status === filter);
  const rows = matching.filter(task => matches(task.status, taskFilter));
  const counts = Object.fromEntries(['', 'active', 'failed', 'completed'].map(filter =>
    [filter, matching.filter(task => matches(task.status, filter)).length]));
  const signature = JSON.stringify([selected, taskFilter, counts, tasks.length, rows]);
  if (signature === listSnapshot) return;
  listSnapshot = signature;
  $('total').textContent = `${rows.length} 项`;
  for (const button of document.querySelectorAll('[data-task-filter]')) {
    const filter = button.dataset.taskFilter;
    button.setAttribute('aria-pressed', String(filter === taskFilter));
    const count = counts[filter];
    const tally = button.querySelector('[data-task-tally]');
    tally.textContent = count > 99 ? '99+' : count;
    tally.title = String(count);
  }
  const focused = document.activeElement?.dataset.task;
  const fragment = document.createDocumentFragment();
  for (const task of rows) {
    const card = node('button', '', 'task');
    card.type = 'button';
    card.dataset.task = task.id;
    if (task.id === selected) card.setAttribute('aria-current', 'true');
    const metadata = node('span', '', 'task-meta');
    metadata.append(node('small', `${sourceName(task.source)} · ${task.issue}`), node('span', labels[task.status] ?? task.status, `badge ${task.status}`));
    const chevron = node('span', '', 'task-chevron');
    chevron.setAttribute('aria-hidden', 'true');
    card.append(node('b', task.title), metadata, chevron);
    card.title = task.title;
    card.onclick = () => openTask(task.id, taskModule);
    fragment.append(card);
  }
  if (!rows.length) {
    fragment.append(node('p', tasks.length ? '没有匹配的任务' : '还没有会话', 'list-empty'));
    if (tasks.length) {
      const reset = node('button', '显示全部任务', 'secondary list-empty');
      reset.type = 'button';
      reset.onclick = () => browseTasks();
      fragment.append(reset);
    }
  }
  $('tasks').replaceChildren(fragment);
  if (focused) Array.from($('tasks').children).find(row => row.dataset.task === focused)?.focus({ preventScroll: true });
}

// The server supplies local material handles. Never navigate to links embedded in issue text.
function materialPath(taskId, file) {
  if (file.status !== 'ready' || ![taskId, file.id].every(id =>
    typeof id === 'string' && id && !/[\\/]/.test(id) && id !== '.' && id !== '..')) return null;
  const expected = '/api/tasks/' + encodeURIComponent(taskId) + '/attachments/' + encodeURIComponent(file.id);
  return file.url === expected ? expected : null;
}

let materialSnapshot;
function renderMaterials(task, switched) {
  const files = Array.isArray(task?.attachments) ? task.attachments : [];
  const snapshot = JSON.stringify([task?.id, files]);
  if (snapshot === materialSnapshot) return;
  materialSnapshot = snapshot;
  $('materials').hidden = $('show-materials').hidden = !files.length;
  if (switched) $('materials').open = false;
  $('material-label').textContent = $('material-count').textContent = '任务材料 · ' + files.length;
  const states = { pending: '准备中', ready: '可用', failed: '获取失败', unsupported: '暂不支持' };
  const fragment = document.createDocumentFragment();
  for (const file of files) {
    const row = node('li');
    const name = file.name || '未命名附件';
    const url = materialPath(task.id, file);
    const state = file.status === 'ready' && !url ? '本地文件不可用' : states[file.status] || '状态未知';
    const size = Number.isFinite(file.size) && file.size >= 0 ? file.size.toLocaleString('zh-CN') + ' B' : '';
    row.append(node('strong', name), node('span', [state, file.mimeType, size].filter(Boolean).join(' · '), 'material-state'));
    if (file.error) row.append(node('p', file.error, 'error'));
    if (url) {
      const image = file.kind === 'image' && /^image\/(png|jpeg|gif|webp)$/i.test(file.mimeType);
      const link = node('a', image ? '查看原图' : '下载附件');
      link.href = url;
      if (image) {
        link.target = '_blank';
        link.rel = 'noopener noreferrer';
        const previewImage = node('img');
        previewImage.alt = name;
        previewImage.loading = 'lazy';
        previewImage.onerror = () => previewImage.replaceWith(node('span', '图片预览失败，可尝试打开原图。'));
        previewImage.src = url;
        link.append(previewImage);
      } else link.download = name;
      row.append(link);
    }
    fragment.append(row);
  }
  $('material-entries').replaceChildren(fragment);
}

$('show-materials').onclick = () => {
  if (taskModule !== 'chat') showTaskModule('chat');
  $('materials').open = true;
  $('material-count').focus();
  $('materials').scrollIntoView({ block: 'start' });
};

let messageStatusTimer;
function showMessageStatus(text) {
  const status = $('message-action-status');
  status.textContent = text;
  clearTimeout(messageStatusTimer);
  messageStatusTimer = setTimeout(() => { status.textContent = ''; }, 2600);
}

function stageMessageFollowUp(text) {
  if (draftAction !== 'follow-up' || !draftKey || pending.has(selected)) return;
  const input = $('reply-text');
  input.focus();
  if (input.value.trim() && input.value !== text) {
    showMessageStatus('输入框有草稿，已保留。');
    return;
  }
  input.value = text;
  input.oninput({ target: input });
  showMessageStatus('已填入输入框，可修改后发送。');
}

function chatIcon(icon) {
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  const use = document.createElementNS('http://www.w3.org/2000/svg', 'use');
  svg.setAttribute('class', 'ui-icon');
  svg.setAttribute('aria-hidden', 'true');
  use.setAttribute('href', `#i-${icon}`);
  svg.append(use);
  return svg;
}

function messageAction(icon, label, run) {
  const button = node('button', '', 'icon-btn message-action');
  button.type = 'button';
  button.title = label;
  button.setAttribute('aria-label', label);
  button.append(chatIcon(icon));
  button.onclick = run;
  return button;
}

function assistantMessageBody(text) {
  const body = node('div', text, 'message-body');
  if (/^\s*(?:`{3,}|~{3,})/m.test(text)) return body;
  const label = /^ {0,3}(?:[-*][ \t]+)?(?:\*\*)?(结论|原因|改动|验证|复现路径|预期结果|实际结果|下一步)(?:\*\*)?[：:](?:\*\*)?[ \t]*(\S.*)$/u;
  const paragraphs = text.split(/\r?\n[ \t]*\r?\n/);
  const groups = paragraphs.map(paragraph => paragraph.split(/\r?\n/).map(line => line.match(label)));
  if (!groups.some(group => group.every(Boolean))) return body;

  body.textContent = '';
  body.classList.add('structured-reply');
  for (const [index, paragraph] of paragraphs.entries()) {
    const fields = groups[index];
    if (fields.every(Boolean)) {
      const list = node('dl', '', 'reply-fields');
      for (const [, key, value] of fields) list.append(node('dt', key), node('dd', value));
      body.append(list);
    } else {
      const lead = index === 0 && paragraph.match(/^[^\r\n。！？!?]{1,64}?[。！？!?]/u)?.[0];
      const prose = node('p', lead ? '' : paragraph);
      if (lead) prose.append(node('strong', lead, 'reply-lead'), paragraph.slice(lead.length));
      body.append(prose);
    }
  }
  return body;
}

function renderMessages(task, switched) {
  const messages = task?.messages ?? [];
  const messageList = $('messages');
  messageList.dataset.canFollowUp = String(draftAction === 'follow-up' && !pending.has(selected));
  const appendOnly = !switched && previousMessages.length <= messages.length &&
    previousMessages.every((old, index) => {
      const current = messages[index];
      return old.id === current.id && old.role === current.role && old.at === current.at && old.text === current.text;
    });
  if (appendOnly && previousMessages.length === messages.length) return;
  const log = $('transcript');
  const follow = switched || log.scrollHeight - log.clientHeight - log.scrollTop < 48;
  const fragment = document.createDocumentFragment();
  const additions = appendOnly ? messages.slice(previousMessages.length) : messages;
  for (const message of additions) {
    const item = node('div', '', `message ${message.role}`);
    const byline = node('div', '', 'byline');
    const date = new Date(message.at);
    const time = node('time', date.toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' }));
    time.title = date.toLocaleString('zh-CN');
    if (message.role === 'assistant') byline.append($('assistant-mark').content.cloneNode(true));
    byline.append(node('span', roles[message.role] ?? message.role), time);
    const body = message.role === 'assistant' ? assistantMessageBody(message.text) : node('div', message.text, 'message-body');
    if (message.role === 'user') {
      const edit = messageAction('edit', '编辑为后续指令', () => stageMessageFollowUp(message.text));
      edit.classList.add('message-follow-up');
      byline.append(edit);
      item.append(body, byline);
    } else {
      item.append(byline, body);
    }
    if (message.role === 'assistant') {
      const actions = node('div', '', 'message-actions');
      const copy = messageAction('copy', '复制回复', async () => {
        try {
          await navigator.clipboard.writeText(message.text);
          showMessageStatus('已复制回复。');
        } catch {
          showMessageStatus('复制失败，可选中文字手动复制。');
        }
      });
      const replyAgain = messageAction('reply-again', '请求重新回复', () => stageMessageFollowUp(
        '请只根据现有任务记录重新组织上一条回复，说明结论和验证结果。'
      ));
      replyAgain.classList.add('message-follow-up');
      actions.append(copy, replyAgain);
      item.append(actions);
    }
    fragment.append(item);
  }
  if (appendOnly) messageList.append(fragment);
  else messageList.replaceChildren(fragment);
  previousMessages = messages;
  if (follow) log.scrollTop = log.scrollHeight;
}

function renderRepositories(task, switched) {
  const repositories = task?.repositories ?? [];
  const list = $('repository-list');
  list.hidden = !repositories.length;
  if (switched) list.open = true;
  const signature = JSON.stringify([repositories, task?.permissions, task?.permissionsPending]);
  if (!switched && signature === repositorySnapshot) return;
  repositorySnapshot = signature;
  $('repository-count').textContent = `任务仓库（${repositories.length}）`;
  const statusNames = {
    ready: '工作区已就绪', pending: '等待授权', waiting_workspace: '等待工作区',
    denied: '保留原范围', failed: '准备失败', preparing: '正在准备',
  };
  const requestLabels = { read: '读取', write: '修改' };
  const grantLabels = { read: '只读', write: '读写', none: '无' };
  const workspaceNames = { worktree: 'worktree', clone: '独立 clone' };
  const effects = { allow: '允许', deny: '禁止', ask: '需确认' };
  const nextRows = new Map();
  const fragment = document.createDocumentFragment();
  let restoreFocus;
  for (const repo of repositories) {
    const previous = switched ? null : repositoryRows.get(repo.repoId);
    const details = node('details', '', 'repository-entry');
    details.open = previous?.details.open ?? false;
    const summary = node('summary', '', 'repository-heading');
    const status = node('span', statusNames[repo.status] ?? repo.status, 'repository-status');
    status.dataset.state = repo.status;
    summary.append(chatIcon('folder'), node('strong', repo.repoId), status);
    if (previous && previous.summary === document.activeElement) restoreFocus = summary;

    const permission = task?.permissions?.find(value => value.repositoryId === repo.repoId);
    const scope = task?.permissionsPending ? '待核对，工作区操作暂停' : permission
      ? [`读取${effects[permission.read] ?? '未记录'}`, `修改${effects[permission.write] ?? '未记录'}`].join(' · ')
      : '';
    const metadata = node('dl', '', 'repository-fields');
    for (const [key, value, style] of [
      ['申请权限', requestLabels[repo.access]], ['原授权', grantLabels[repo.grantedAccess] ?? (repo.access ? '无' : '')],
      ['当前指令范围', scope], ['工作区类型', workspaceNames[repo.workspaceKind]],
      ['工作分支', repo.branch, 'code'], ['MR 目标分支', repo.baseBranch, 'code'],
      ['基线', repo.baseSha?.slice(0, 12), 'code'], ['工作区路径', repo.worktreePath, 'path'],
      ['申请原因', repo.reason, 'wide'], ['准备失败原因', repo.error, 'error'],
    ]) {
      if (!value) continue;
      const field = node('div', '', style ? `repository-field-${style}` : '');
      const definition = node('dd');
      if (style === 'code' || style === 'path') definition.append(node('code', value));
      else definition.textContent = value;
      field.append(node('dt', key), definition);
      metadata.append(field);
    }
    details.append(summary, metadata.children.length ? metadata : node('p', '暂无仓库明细', 'repository-empty'));
    const item = node('li');
    item.append(details);
    fragment.append(item);
    nextRows.set(repo.repoId, { details, summary });
  }
  $('repository-entries').replaceChildren(fragment);
  repositoryRows = nextRows;
  restoreFocus?.focus({ preventScroll: true });
}

let operationSnapshot = '';
function renderWorkspaceOperations(task) {
  const operations = task?.workspaceOperations ?? [];
  $('workspace-operations').hidden = !operations.length;
  $('stop-workspace').hidden = !operations.some(op => op.state === 'running');
  const signature = JSON.stringify([task?.id, operations]);
  if (signature === operationSnapshot) return;
  operationSnapshot = signature;
  const statuses = { pending: '等待工作区准备或授权', running: '执行中', completed: '完成', failed: '失败', uncertain: '需要核对', cancelled: '已停止', timed_out: '超时' };
  const fragment = document.createDocumentFragment();
  for (const op of operations) {
    const row = node('li', '');
    const detail = node('details', '');
    detail.append(node('summary', `${op.tool} · ${statuses[op.state] ?? op.state}`));
    detail.append(node('small', op.id), node('pre', op.result ? JSON.stringify(op.result, null, 2) : '等待实际返回'));
    row.append(detail);
    fragment.append(row);
  }
  $('workspace-operation-entries').replaceChildren(fragment);
}

const replyImageDrafts = new Map();
const replyImageTypes = new Set(['image/png', 'image/jpeg', 'image/gif', 'image/webp']);
const replyImageLimit = 8 * 1024 * 1024;
let replyImageSnapshot;

function updateReplyControls() {
  const images = replyImageDrafts.get(draftKey) ?? [];
  const locked = pending.has(selected);
  $('send').disabled = locked || (!$('reply-text').value.trim() && !images.length);
  $('reply-image-picker').hidden = preview;
  $('reply-image-picker').disabled = locked;
  const key = draftKey;
  const signature = JSON.stringify([key, locked, images.map(image => image.url)]);
  if (signature === replyImageSnapshot) return;
  replyImageSnapshot = signature;
  const strip = $('reply-images');
  strip.hidden = !images.length;
  strip.replaceChildren(...images.map(({ file, url }) => {
    const tile = node('div', '', 'reply-image');
    const thumbnail = node('img');
    thumbnail.alt = file.name;
    thumbnail.src = url;
    const remove = node('button', '×');
    remove.type = 'button';
    remove.disabled = locked;
    remove.setAttribute('aria-label', `移除 ${file.name}`);
    remove.onclick = () => {
      if (pending.has(selected) || draftKey !== key) return;
      replyImageDrafts.set(key, images.filter(image => image.url !== url));
      URL.revokeObjectURL(url);
      $('action-feedback').textContent = '';
      updateReplyControls();
      $('reply-image-picker').focus();
    };
    tile.append(thumbnail, remove);
    return tile;
  }));
}

function addReplyImages(files) {
  if (!draftKey || !draftAction || pending.has(selected) || preview || !files.length) return;
  const previous = replyImageDrafts.get(draftKey) ?? [];
  const feedback = $('action-feedback');
  if (files.some(file => !replyImageTypes.has(file.type))) {
    feedback.textContent = '请选择 PNG、JPEG、GIF 或 WebP 图片。';
    return;
  }
  if (files.some(file => !file.size || file.size > replyImageLimit)) {
    feedback.textContent = '图片不能为空，每张最大 8 MB。';
    return;
  }
  const sizes = [...previous.map(image => image.file), ...files].reduce((sum, file) => sum + file.size, 0);
  if (previous.length + files.length > 8 || sizes > 4 * replyImageLimit) {
    feedback.textContent = '最多添加 8 张图片，合计最大 32 MB。';
    return;
  }
  replyImageDrafts.set(draftKey, [...previous, ...files.map(file => ({ file, url: URL.createObjectURL(file) }))]);
  feedback.textContent = '';
  updateReplyControls();
}

function readReplyImage(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve({ name: file.name, data: reader.result.split(',', 2)[1] });
    reader.onerror = () => reject(new Error(`无法读取图片 ${file.name}，请重新选择。`));
    reader.readAsDataURL(file);
  });
}

function render() {
  const task = tasks.find(item => item.id === selected);
  const switched = displayedTask !== task?.id;
  if (switched) {
    $('action-feedback').textContent = '';
    $('message-action-status').textContent = '';
  }
  displayedTask = task?.id;
  if (switched && verificationMount) clearVerificationMount();
  verificationMount?.page?.updateTask(task);
  renderList();
  if (!task) renderRecent();
  $('task-heading').hidden = !task;
  $('issue').textContent = task ? `${sourceName(sourceKey(task.source))} / ${task.issue}` : '';
  $('chat-title').textContent = task?.title ?? '任务对话';
  $('chat-title').title = task?.title ?? '';
  $('status').hidden = !task;
  $('status').className = `badge ${task?.status ?? ''}`;
  const waitingWorkspace = task?.status === 'running' &&
    task.repositories?.some(repo => repo.status === 'waiting_workspace');
  $('status').textContent = waitingWorkspace ? '等待工作区' : labels[task?.status] ?? task?.status ?? '';
  $('empty').hidden = Boolean(task?.messages.length);
  $('empty-title').textContent = task ? '等待第一条消息' : '还没有任务对话';
  $('empty-description').textContent = task ? '' : !canCreate ? '接入的任务会显示在任务列表中。' : runtimeMode === 'worker' ? '选择仓库项目，创建真实 Codex 任务。' : '创建一项演示任务，开始与 SA 对话。';
  $('empty-create').textContent = runtimeMode === 'worker' ? '＋ 创建真实任务' : '＋ 创建演示任务';
  $('empty-create').hidden = Boolean(task) || !canCreate;
  const pausedQuestion = task?.status === 'paused' && task.questionId;
  const awaiting = task?.status === 'waiting' || pausedQuestion;
  const repoQuestion = awaiting && task.questionKind === 'repository';
  const canReply = awaiting && !repoQuestion;
  const canFollowUp = task?.canFollowUp === true;
  draftAction = canReply ? 'reply' : canFollowUp ? 'follow-up' : null;
  const key = canReply ? `draft-${task.id}-${task.questionId ?? 'legacy'}`
    : canFollowUp ? `draft-follow-up-${task.id}` : null;
  if (key !== draftKey) {
    breakEditing();
    draftKey = key;
    $('reply-text').value = key ? sessionStorage.getItem(key) ?? '' : '';
  }
  $('reply-form').hidden = !draftAction;
  $('reply-text').readOnly = pending.has(task?.id);
  $('reply-text').placeholder = canFollowUp ? '告诉 Worker 接下来要做什么，例如：请修复这张缺陷…'
    : pausedQuestion ? '任务恢复后，SA 会收到你的答复…' : '补充信息，继续这项任务…';
  $('reply-text').setAttribute('aria-label', canFollowUp ? '继续处理任务' : '回复 SA');
  const sendLabel = canFollowUp ? '继续处理' : pausedQuestion ? '保存答复' : '发送并继续';
  $('send').setAttribute('aria-label', sendLabel);
  $('send').title = sendLabel + '（Ctrl / ⌘ + Enter）';
  updateReplyControls();
  const requestedRepo = repoQuestion && task.repositories?.find(repo => repo.questionId === task.questionId);
  $('repository-decision').hidden = !repoQuestion;
  $('repository-prompt').textContent = requestedRepo ? `允许这张任务${requestedRepo.access === 'read' ? '读取' : '修改'} ${requestedRepo.repoId}？` : '';
  $('approve-repository').textContent = requestedRepo?.access === 'read' ? '允许本任务读取' : '允许本任务修改';
  for (const id of ['approve-repository', 'deny-repository']) {
    $(id).disabled = !requestedRepo || pending.has(task?.id);
  }
  const outcome = task?.status === 'uncertain' && task.pendingInputs > 0
    ? `${task.pendingInputs} 条后续输入已保存，核对原回合后继续。` : outcomes[task?.status] ?? '';
  $('outcome').hidden = Boolean(awaiting) || !outcome;
  $('outcome-text').textContent = outcome;
  const retry = task?.status === 'failed' && task.retryable;
  const reconcile = task?.status === 'uncertain' && task.reconcilable;
  $('recovery').hidden = !(retry || reconcile);
  $('recovery').disabled = pending.has(task?.id);
  $('recovery').textContent = retry ? '重新执行' : '核对原会话';
  $('task-error').textContent = task?.error ?? '';
  $('thread-info').hidden = !task?.threadId;
  $('thread-id').textContent = task?.threadId ?? '';
  $('task-delivery-mode').hidden = !task?.workspaceKind;
  $('task-delivery-mode').textContent = task?.workspaceKind
    ? `${task.workspaceKind === 'worktree' ? '基础仓库 worktree' : '独立 clone'} · ${task.mergeMode === 'auto' ? '条件满足后自动合并' : '人工 Review'}`
    : '';
  $('task-trace').href = task ? `/trace?task=${encodeURIComponent(task.id)}` : '/trace';
  const traceEnabled = !preview && traceAvailable;
  $('task-tabs').hidden = !task || preview;
  $('task-trace-tab').hidden = !traceEnabled;
  if (switched || !traceEnabled) {
    if (traceMount) clearTraceMount();
  }
  if (!visibleTaskModules().includes(taskModule)) taskModule = 'chat';
  if (switched || $('detail').dataset.module !== taskModule) showTaskModule(taskModule);
  if (switched) $('thread-info').open = false;
  renderMaterials(task, switched);
  renderRepositories(task, switched);
  renderWorkspaceOperations(task);
  renderMessages(task, switched);
}

async function refresh() {
  const version = ++refreshVersion;
  try {
    const data = await api('/api/state');
    if (version !== refreshVersion) return;
    tasks = data.tasks;
    worktreeAvailable = data.worktreeAvailable === true;
    renderCodingDefects(data.codingDefects, data.lastScan, data.sourceError, data.mode === 'worker');
    traceAvailable = data.trace?.enabled === true && data.trace?.state !== 'unavailable';
    const modeChanged = runtimeMode !== data.mode;
    runtimeMode = data.mode;
    const realWorker = runtimeMode === 'worker';
    renderLocalProjects(data.localProjects ?? []);
    $('mode').textContent = { preview: '本地模拟 · 示例信源', demo: '演示模式 · 模拟 Agent', worker: '真实 Codex Worker · 使用已授权订阅', live: 'DeepSeek Router · Codex Worker', codex: 'Node.js 原型 · Codex' }[data.mode] ?? data.mode;
    canCreate = ['preview', 'demo'].includes(runtimeMode) || (realWorker && data.canCreateLocalTask === true && localProjects.length > 0);
    $('start-mode').textContent = realWorker ? '真实 Codex · 使用订阅额度' : canCreate ? '演示任务' : '信源任务';
    $('start-form').hidden = !canCreate;
    $('new-task').hidden = $('create-shortcut').hidden = !canCreate;
    $('start-notice').hidden = canCreate || Array.isArray(data.codingDefects) || (!realWorker && tasks.length > 0);
    $('start-hint').textContent = realWorker
      ? '请在 repositories.toml 配置项目和仓库后创建任务。'
      : '当前工作区从信源接收任务。选择一项任务查看进展或回复。';
    $('hint-action').textContent = '选择任务';
    $('start-text').disabled = !canCreate || creating;
    $('start-text').placeholder = realWorker ? canCreate ? '描述要处理的问题、预期结果和允许修改的范围…' : '请先配置可用的仓库项目' : canCreate ? '描述任务、复现步骤或预期结果…' : '请选择已有任务，进入对话后回复 SA';
    $('start-details').hidden = !canCreate;
    $('start-project-field').hidden = $('project-hint').hidden = $('create-project-field').hidden = !realWorker;
    $('start-project').disabled = $('create-project').disabled = !realWorker || !canCreate || creating;
    $('create-project').required = realWorker;
    $('create-issue-field').hidden = realWorker;
    $('create-form').elements.issue.disabled = realWorker;
    $('create-title').textContent = realWorker ? '创建真实 Codex 任务' : '创建演示任务';
    $('create-hint').textContent = realWorker ? '任务由真实 Codex Worker 执行并使用订阅额度。请明确目标和允许修改的范围。' : '使用本地模拟数据验证问答流程。';
    if (modeChanged && realWorker) {
      $('create-form').elements.title.value = '';
      $('create-form').elements.title.placeholder = '简述本次任务目标';
      $('task-instruction').value = '';
      $('task-instruction').placeholder = '描述问题、预期结果和允许修改的范围';
    }
    $('create-form').querySelector('[type=submit]').disabled = !canCreate || creating;
    updateStartSend();
    $('source').textContent = data.source;
    $('scan').textContent = data.lastScan ? `最近扫描 · ${new Date(data.lastScan).toLocaleString()}` : '';
    $('router-settings').hidden = typeof data.routerThinking !== 'boolean';
    if (!savingRouterThinking) $('router-thinking').checked = data.routerThinking === true;
    const auth = data.authentication;
    const hasSiwc = auth?.mode === 'siwc';
    $('account-status').hidden = !hasSiwc;
    $('account-usage').hidden = !hasSiwc;
    if (hasSiwc) {
      const reasons = {
        auth_required: '授权已失效，请重新登录', access_denied: '账号或权限受限，请检查官方授权',
        rate_limited: '订阅请求已暂停，请查看应用用量', credential_store_error: '凭据存储无法读取，请检查本机状态',
      };
      const state = auth.suspended ? (reasons[auth.reason] ?? '授权使用已暂停，请在本机核对状态')
        : auth.restartRequired ? '授权状态已变化，请重启 SA 后手动继续任务'
        : !auth.authenticated ? '尚未登录，请在本机运行 python -m sa --login'
        : !auth.planAuthorized ? '已登录，但未授权使用订阅额度' : '订阅已授权';
      $('account-status').textContent = `ChatGPT · ${auth.email ? auth.email + ' · ' : ''}${state}`;
    }
    $('notice').textContent = data.sourceError || '';
    if (selected && !tasks.some(task => task.id === selected)) {
      selected = tasks.find(task => task.mergedTaskIds?.includes(selected))?.id
        ?? [...tasks].reverse().find(task => task.status === 'waiting')?.id ?? tasks.at(-1)?.id;
    }
    if (selected && sessionStorage.getItem(selectionKey) !== selected) sessionStorage.setItem(selectionKey, selected);
    render();
  } catch (error) {
    if (version !== refreshVersion) return;
    $('notice').textContent = `${error.message} 工作台暂时无法获取最新状态。`;
    if (!tasks.length) {
      $('start-hint').textContent = '工作区暂时未连接';
      $('start-notice').hidden = false;
      $('empty-title').textContent = '暂时无法读取任务';
      $('empty-description').textContent = '';
    }
  }
}

async function taskAction(action, decision) {
  const id = selected;
  const task = tasks.find(item => item.id === id);
  if (!task || pending.has(id)) return;
  const key = draftKey;
  const sendingMessage = action === 'reply' || action === 'follow-up';
  const images = sendingMessage ? replyImageDrafts.get(key) ?? [] : [];
  const text = sendingMessage ? $('reply-text').value : '';
  if (sendingMessage && !text.trim() && !images.length) return;
  let body = {};
  let attemptKey;
  if (action === 'reply') {
    body = { text, questionId: task.questionId };
    const intervals = readEditing(key);
    if (!preview && traceAvailable && intervals.length) body.editing = { intervals };
    breakEditing();
  }
  if (action === 'follow-up') {
    if (!task.canFollowUp) return;
    attemptKey = 'attempt-' + key;
    let attempt;
    try { attempt = JSON.parse(sessionStorage.getItem(attemptKey)); } catch { /* Recreate invalid state. */ }
    const imageKey = images.map(image => image.url).join(' ');
    if (attempt?.text !== text.trim() || typeof attempt.eventId !== 'string' || (attempt.imageKey ?? '') !== imageKey) {
      attempt = { text: text.trim(), eventId: crypto.randomUUID(), imageKey };
      sessionStorage.setItem(attemptKey, JSON.stringify(attempt));
    }
    body = { text: attempt.text, eventId: attempt.eventId };
  }
  if (action === 'repository-decision') body = { questionId: task.questionId, decision };
  pending.add(id);
  $('action-feedback').textContent = '';
  render();
  try {
    if (images.length) body.images = await Promise.all(images.map(({ file }) => readReplyImage(file)));
    const result = await api(`/api/tasks/${id}/${action}`, body);
    if (sendingMessage && key) {
      sessionStorage.removeItem(key);
      sessionStorage.removeItem('editing-' + key);
      if (attemptKey) sessionStorage.removeItem(attemptKey);
      for (const { url } of images) URL.revokeObjectURL(url);
      replyImageDrafts.delete(key);
      if (draftKey === key) {
        $('reply-text').value = '';
        updateReplyControls();
      }
    }
    if (selected === id && result.taskId) selected = result.taskId;
    if (action === 'reconcile' && !result.confirmed && selected === id) {
      $('action-feedback').textContent = '暂时没有可确认的结果，已保留待核对状态。';
    }
    await refresh();
  } catch (error) {
    if (selected === id) $('action-feedback').textContent = error.message;
  } finally {
    pending.delete(id);
    render();
  }
}

// Only adjacent input observations contribute elapsed time. A paste alone takes zero
// observed time. Never extend to submit, across blur, or across a restored draft.
let editingKey = null;
function breakEditing() { editingKey = null; }
function readEditing(key) {
  try {
    const intervals = JSON.parse(sessionStorage.getItem('editing-' + key) || '[]');
    return Array.isArray(intervals) && intervals.every((v, i) =>
      Number.isSafeInteger(v?.startAt) && Number.isSafeInteger(v.endAt) && v.startAt >= 0 &&
      v.endAt >= v.startAt && (!i || intervals[i - 1].endAt <= v.startAt)) ? intervals.slice(-128) : [];
  } catch { return []; }
}
function observeEditing(key, now) {
  const intervals = readEditing(key);
  const previous = intervals.at(-1);
  if (previous && now < previous.endAt) return;
  if (editingKey === key && previous && now - previous.endAt <= 5000) previous.endAt = now;
  else intervals.push({ startAt: now, endAt: now });
  try {
    sessionStorage.setItem('editing-' + key, JSON.stringify(intervals.slice(-128)));
    editingKey = key;
  } catch { breakEditing(); }
}
$('reply-text').addEventListener('blur', breakEditing);
$('reply-image-picker').onclick = () => $('reply-image-input').click();
$('reply-image-input').onchange = () => {
  const input = $('reply-image-input');
  addReplyImages(Array.from(input.files));
  input.value = '';
};
$('reply-text').addEventListener('paste', event => {
  const files = Array.from(event.clipboardData?.files ?? []).filter(file => file.type.startsWith('image/'));
  if (!files.length || preview || !draftAction || pending.has(selected)) return;
  event.preventDefault();
  addReplyImages(files);
});
window.addEventListener('blur', breakEditing);
document.addEventListener('visibilitychange', breakEditing);
$('reply-text').oninput = event => {
  if (draftAction === 'reply' && draftKey && traceAvailable && !preview) observeEditing(draftKey, Date.now());
  if (draftKey) sessionStorage.setItem(draftKey, event.target.value);
  updateReplyControls();
};
$('reply-text').onkeydown = event => {
  if (!event.isComposing && event.key === 'Enter' && (event.ctrlKey || event.metaKey) && !$('send').disabled) {
    event.preventDefault();
    $('reply-form').requestSubmit();
  }
};
$('reply-form').onsubmit = event => {
  event.preventDefault();
  if (draftAction && draftKey && !$('send').disabled) void taskAction(draftAction);
};
$('approve-repository').onclick = () => taskAction('repository-decision', 'approve');
$('stop-workspace').onclick = () => taskAction('workspace-stop');
$('deny-repository').onclick = () => taskAction('repository-decision', 'deny');
$('recovery').onclick = () => {
  const task = tasks.find(item => item.id === selected);
  if (task) void taskAction(task.status === 'failed' ? 'retry' : 'reconcile');
};
function showTaskList() {
  $('workbench').classList.add('list-open');
  ($('tasks').querySelector('[aria-current]') ?? $('back-chat')).focus();
}
$('show-list').onclick = showTaskList;
$('back-chat').onclick = () => {
  $('workbench').classList.remove('list-open');
  $(taskModule !== 'chat' ? `task-${taskModule}-panel` : displayedTask ? 'chat-title' : 'home-list').focus({ preventScroll: true });
};
function openCreateForm() {
  if (!canCreate) return;
  $('create-error').textContent = '';
  if (runtimeMode === 'worker') $('create-project').value = $('start-project').value;
  $('create').showModal();
}
$('new-task').onclick = showHome;
$('create-shortcut').onclick = openCreateForm;
$('empty-create').onclick = openCreateForm;
function collapseList(collapsed) {
  $('workbench').classList.toggle('list-collapsed', collapsed);
  const label = collapsed ? '展开任务列表' : '收起任务列表';
  $('toggle-list').setAttribute('aria-expanded', String(!collapsed));
  $('toggle-list').setAttribute('aria-label', label);
  $('toggle-list').title = label;
  (collapsed ? $('browse-tasks') : $('toggle-list')).focus({ preventScroll: true });
}
$('toggle-list').onclick = () => collapseList(true);
function showHome() {
  taskModule = 'chat';
  selected = null;
  sessionStorage.setItem(viewKey, 'home');
  $('workbench').classList.remove('list-open');
  render();
  (canCreate ? $('start-text') : $('choose-task')).focus({ preventScroll: true });
}
function browseTasks() {
  collapseList(false);
  $('task-search').value = '';
  taskFilter = '';
  $('workbench').classList.toggle('list-open', matchMedia('(max-width: 760px)').matches);
  renderList();
  ($('tasks').querySelector('button') ?? $('new-task')).focus({ preventScroll: true });
}
function updateStartSend() {
  $('start-send').disabled = !canCreate || creating || !$('start-text').value.trim();
}
$('go-home').onclick = $('thread-home').onclick = showHome;
$('rail-current-task').onclick = () => {
  const id = selected ?? sessionStorage.getItem(selectionKey);
  const task = tasks.find(item => item.id === id || item.mergedTaskIds?.includes(id))
    ?? tasks.reduce((latest, item) => !latest || messageTime(item.messages.at(-1)) >= messageTime(latest.messages.at(-1)) ? item : latest, null);
  if (task) openTask(task.id);
};
$('browse-tasks').onclick = () => collapseList(false);
$('home-list').onclick = $('choose-task').onclick = () => browseTasks();
$('connection-info').onclick = () => {
  $('mode').parentElement.open = true;
  $('mode').focus();
};
$('router-thinking').onchange = async event => {
  const control = event.currentTarget;
  const enabled = control.checked;
  savingRouterThinking = control.disabled = true;
  ++refreshVersion;
  $('router-settings-status').textContent = '';
  try {
    await api('/api/settings/router', { thinking: enabled });
    $('router-settings-status').textContent = '已保存';
  } catch (error) {
    control.checked = !enabled;
    $('router-settings-status').textContent = error.message;
  } finally {
    savingRouterThinking = control.disabled = false;
    void refresh();
  }
};
for (const button of document.querySelectorAll('[data-task-filter]')) {
  button.onclick = () => {
    taskFilter = button.dataset.taskFilter;
    renderList();
  };
}
$('task-search').oninput = renderList;
$('hint-action').onclick = () => browseTasks();
$('start-details').onclick = openCreateForm;
$('card-check').onclick = () => {
  const task = tasks.findLast(t => t.reconcilable || t.retryable);
  if (task) openTask(task.id);
  else browseTasks();
};
$('start-text').oninput = updateStartSend;
$('start-text').onkeydown = event => {
  if (!event.isComposing && event.key === 'Enter' && (event.ctrlKey || event.metaKey)) {
    event.preventDefault();
    if (!$('start-send').disabled) $('start-form').requestSubmit();
  }
};
$('start-form').onsubmit = async event => {
  event.preventDefault();
  const instruction = $('start-text').value.trim();
  if (!instruction || !canCreate || creating) return;
  creating = true;
  $('start-text').disabled = true;
  updateStartSend();
  $('start-error').textContent = '';
  try {
    const result = await createTask({ project: $('start-project').value, title: Array.from(instruction).slice(0, 60).join(''), instruction }, 'start');
    $('start-text').value = '';
    await refresh();
    openTask(result.taskId);
  } catch (error) {
    $('start-error').textContent = error.message;
  } finally {
    creating = false;
    $('start-text').disabled = !canCreate;
    updateStartSend();
  }
};
$('cancel').onclick = () => $('create').close();
$('create-form').onsubmit = async event => {
  event.preventDefault();
  if (!canCreate || creating) return;
  const form = event.target;
  const submit = form.querySelector('[type=submit]');
  creating = true;
  submit.disabled = true;
  updateStartSend();
  try {
    const input = Object.fromEntries(new FormData(form));
    input.project = $('create-project').value;
    const result = await createTask(input, 'detail');
    $('create').close();
    $('workbench').classList.remove('list-open');
    await refresh();
    if (result.taskId) openTask(result.taskId);
  } catch (error) {
    $('create-error').textContent = error.message;
  } finally {
    creating = false;
    submit.disabled = !canCreate;
    updateStartSend();
  }
};
async function poll() {
  await refresh();
  setTimeout(poll, 2000);
}
void poll();
