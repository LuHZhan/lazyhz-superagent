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
const moduleKey = id => `${selectionKey}-module-${id}`;
const lastTaskModule = id => sessionStorage.getItem(moduleKey(id)) || 'chat';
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
const usesRealWorker = () => runtimeMode === 'worker' || runtimeMode === 'live';
let localProjects = [];
let codingProject = null;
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
let taskModule = selected ? lastTaskModule(selected) : 'chat';
let settingsTab = '';
function setSettingsTab(tab) {
  settingsTab = tab;
  $('test-settings').hidden = !tab;
  $('settings-crumb').textContent = tab === 'plans' ? '测试配置' : '测试资源';
  $('rail-plans').setAttribute('aria-pressed', String(tab === 'plans'));
  $('rail-resources').setAttribute('aria-pressed', String(tab === 'resources'));
}
async function openSettings(tab, origin) {
  if (origin && displayedTask === origin.taskId) {
    // 从 Test 临时进入配置，保留未保存的验收清单。
    $('detail').hidden = true;
  } else {
    showHome();
  }
  setSettingsTab(tab);
  $('start-page').hidden = true;
  $('go-home').setAttribute('aria-pressed', 'false');
  const content = $('settings-content');
  content.textContent = '正在加载仓库与测试资源…';
  try {
    const { mountPlans } = await import('/repository-plans.js');
    if (settingsTab === tab) await mountPlans(content, tab, { api, setSettingsTab, openTask, tasks: () => tasks, origin });
  } catch (error) {
    content.textContent = error.message;
  }
}
for (const tab of ['plans', 'resources']) {
  $('rail-' + tab).onclick = $('home-' + tab).onclick = () => openSettings(tab);
}
$('settings-menu').onclick = () => browseTasks();
let traceMount;
let verificationMount;
const taskModules = ['chat', 'verification', 'trace'];

function visibleTaskModules() {
  if (preview || !displayedTask) return ['chat'];
  return traceAvailable ? taskModules : ['chat', 'verification'];
}

function clearVerificationMount() {
  verificationMount?.controller.abort();
  verificationMount = null;
  $('task-verification-content').replaceChildren();
}

async function loadTaskVerification(taskId, target) {
  if (verificationMount?.taskId === taskId) {
    if (target) verificationMount.target = target;
    verificationMount.page?.refresh(target);
    return;
  }
  clearVerificationMount();
  const mount = { taskId, target, controller: new AbortController() };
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
    const initialTarget = mount.target;
    mount.page = await mountVerification($('task-verification-content'), task, mount.controller.signal,
      origin => openSettings('plans', origin), initialTarget);
    if (verificationMount === mount) {
      status.hidden = true;
      if (mount.target !== initialTarget) mount.page.refresh(mount.target);
    }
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
      onOpenTest: target => showTaskModule('verification', { verificationTarget: target }),
    });
    if (traceMount === mount) status.hidden = true;
  } catch {
    if (traceMount !== mount) return;
    status.textContent = '执行轨迹暂时无法加载。';
    $('task-trace-fallback').hidden = false;
  }
}

function showTaskModule(module, { focusPanel = true, verificationTarget } = {}) {
  taskModule = visibleTaskModules().includes(module) ? module : 'chat';
  // 离开任务时工作台会切回 Chat，此时保留原任务的标签。
  if (displayedTask) sessionStorage.setItem(moduleKey(displayedTask), taskModule);
  const traceOpen = taskModule === 'trace';
  const detail = $('detail');
  detail.dataset.module = taskModule;
  detail.hidden = !!settingsTab || (!traceOpen && !displayedTask);
  $('start-page').hidden = !!settingsTab || traceOpen || Boolean(displayedTask);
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
  if (taskModule === 'verification') void loadTaskVerification(displayedTask, verificationTarget);
}

function updateRailNavigation() {
  const currentTask = $('rail-current-task');
  currentTask.disabled = tasks.length === 0;
  currentTask.setAttribute('aria-pressed', String(!settingsTab && Boolean(displayedTask)));
  $('go-home').setAttribute('aria-pressed', String(!settingsTab && !displayedTask && taskModule !== 'trace'));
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
  if (event.key === 'Escape') hideTaskTooltip();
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
    return { ...state, inboxSources: ['demo'] };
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

function renderProjectRepositories(prefix) {
  const selectedId = $(prefix + '-project').value;
  renderRepositoryList($(prefix + '-repositories'), localProjects.find(project => project.id === selectedId));
}

function renderRepositoryList(panel, project, showProject = false) {
  const repos = project?.repositories ?? [];
  panel.hidden = !repos.length;
  panel.replaceChildren();
  if (!repos.length) return;
  const list = node('ul', '');
  list.setAttribute('aria-label', '项目仓库及职责');
  for (const repo of repos) {
    const row = node('li', '');
    row.append(node('code', repo.id), node('span', repo.role), node('p', repo.description));
    list.append(row);
  }
  const heading = showProject ? `项目 ${project.id} · ${repos.length} 个仓库` : `项目仓库 · ${repos.length}`;
  panel.append(node('strong', heading), list,
    node('p', 'Worker 按需申请仓库，额外权限会在任务内询问。', 'muted'));
}

function renderLocalProjects(projects) {
  localProjects = projects.filter(project => typeof project.id === 'string' && project.id);
  const signature = JSON.stringify(localProjects);
  if (signature === projectsSnapshot) return;
  projectsSnapshot = signature;
  for (const prefix of ['start', 'create']) {
    const select = $(prefix + '-project');
    const previous = select.value;
    const options = localProjects.map(project => {
      const option = node('option', project.id);
      option.value = project.id;
      return option;
    });
    if (!options.length) {
      const option = node('option', '尚未配置可用的仓库项目');
      option.value = '';
      options.push(option);
    }
    select.replaceChildren(...options);
    select.value = localProjects.some(project => project.id === previous) ? previous : options[0].value;
    select.onchange = () => renderProjectRepositories(prefix);
    renderProjectRepositories(prefix);
  }
}

const workerForms = ['start', 'create', 'coding', 'coding-batch'];
let workerTypes = null;
let defaultWorkerTypeId;
let workerTypesSnapshot;

function workerIssue(prefix) {
  if (!workerTypes) return '';
  const id = $(prefix + '-worker').value;
  const type = workerTypes.find(item => item.id === id);
  if (type?.available) return '';
  const reason = type ? type.reason || `${type.name} 当前不可用，请检查配置` : `Worker 类型 ${id} 已从配置中移除`;
  return reason + (workerTypes.some(item => item.available) ? '。可选择其他可用类型。' : '。');
}

function renderWorkerPicker(prefix, id = defaultWorkerTypeId) {
  const select = $(prefix + '-worker');
  $(prefix + '-worker-field').hidden = !workerTypes;
  if (!workerTypes) {
    select.replaceChildren();
    return;
  }
  // 轮询或重载时保留失效的选择，避免浏览器默认选中另一项。
  const options = workerTypes.map(type => {
    const label = type.name + (type.id === defaultWorkerTypeId ? '（默认）' : '');
    const option = node('option', type.available ? label : label + ' · ' + (type.reason || '不可用'));
    option.value = type.id;
    option.disabled = !type.available;
    return option;
  });
  if (!workerTypes.some(type => type.id === id)) {
    const missing = node('option', id + '（已移除）');
    missing.value = id;
    missing.disabled = true;
    options.push(missing);
  }
  select.replaceChildren(...options);
  select.value = id;
  select.onchange = () => {
    if (prefix === 'start') $('create-worker').value = select.value;
    if (prefix === 'create') $('start-worker').value = select.value;
    updateWorkerControls();
  };
}

function updateWorkerControls() {
  for (const prefix of workerForms) {
    const hint = $(prefix + '-worker-error');
    const issue = workerIssue(prefix);
    if (hint.textContent !== issue) hint.textContent = issue;
    hint.hidden = !issue;
  }
  $('coding-worker').disabled = approvingDefect;
  $('coding-batch-worker').disabled = approvingBatch;
  $('coding-approve').disabled = approvingDefect || !!workerIssue('coding');
  $('coding-batch-approve').disabled = approvingBatch || !!workerIssue('coding-batch');
  if (usesRealWorker()) {
    const codex = !workerTypes || $('start-worker').value === 'codex';
    $('start-mode').textContent = codex ? '本地任务 · Codex 使用订阅额度' : '本地任务';
    $('create-hint').textContent = (codex ? 'Codex 使用订阅额度。' : '') + '此任务不会关联 CODING 缺陷。';
  }
  updateStartSend();
}

function renderWorkerTypes(data) {
  // 旧版状态没有目录。已加载过目录后，缺失的目录不能让草稿改用默认类型提交。
  let types = null;
  if (usesRealWorker()) types = data.workerTypes ?? (workerTypes ? [] : null);
  const signature = JSON.stringify([types, data.defaultWorkerTypeId]);
  if (signature !== workerTypesSnapshot) {
    workerTypesSnapshot = signature;
    workerTypes = types;
    defaultWorkerTypeId = data.defaultWorkerTypeId ?? 'codex';
    $('worker-settings').hidden = !workerTypes;
    for (const prefix of workerForms) {
      renderWorkerPicker(prefix, $(prefix + '-worker').value || defaultWorkerTypeId);
    }
  }
  updateWorkerControls();
}

$('reload-worker-types').onclick = async () => {
  const button = $('reload-worker-types');
  const status = $('worker-settings-status');
  button.disabled = true;
  status.textContent = '正在加载…';
  try {
    const data = await api('/api/worker-types/reload', {});
    renderWorkerTypes(data);
    status.textContent = `已加载 ${data.workerTypes.length} 种 Worker 类型。`;
    await refresh();
  } catch (error) {
    status.textContent = error.message;
  } finally {
    button.disabled = false;
  }
};

async function createTask(input, formKey) {
  const realWorker = usesRealWorker();
  if (realWorker && !localProjects.some(project => project.id === input.project)) {
    throw new Error('请先选择已配置的仓库项目。');
  }
  const body = { title: input.title, instruction: input.instruction, description: input.description ?? '' };
  if (realWorker) body.project = input.project;
  if (realWorker && workerTypes) {
    const prefix = formKey === 'detail' ? 'create' : 'start';
    const issue = workerIssue(prefix);
    if (issue) throw new Error(issue);
    body.workerTypeId = $(prefix + '-worker').value;
  }
  const criteriaBox = $(formKey === 'detail' ? 'task-criteria' : 'start-criteria');
  if (criteriaBox?.value?.trim()) body.criteria = criteriaBox.value.trim();
  const path = realWorker ? '/api/tasks' : '/api/demo';
  const signature = JSON.stringify([path, body]);
  const attemptKey = realWorker ? 'local' : formKey;
  let attempt = creationAttempts.get(attemptKey);
  if (attempt?.signature !== signature) {
    const eventId = crypto.randomUUID();
    attempt = { signature, body: { ...body, eventId } };
    if (!realWorker) attempt.body.issue = 'DEMO-' + eventId.slice(0, 8);
    creationAttempts.set(attemptKey, attempt);
  }
  // A connection error does not prove that task creation failed. Reuse its event ID on retry.
  const result = await api(path, attempt.body);
  creationAttempts.delete(attemptKey);
  return result;
}

function openTask(id, module = 'chat') {
  setSettingsTab('');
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

async function approveCodingDefect(defect, { instruction, workspaceKind, mergeMode, criteria, workerTypeId }) {
  return api(`/api/coding/defects/${encodeURIComponent(defect.issue)}/approve`,
    { draftId: defect.draftId, instruction, workspaceKind, mergeMode, workerTypeId, ...(criteria ? {criteria} : {}) });
}

function batchSelectionStatus() {
  const count = visiblePendingDefects.length;
  const all = $('coding-select-all');
  all.disabled = !count;
  all.checked = count > 0 && count === selectedDefects.size;
  all.indeterminate = selectedDefects.size > 0 && selectedDefects.size < count;
  $('coding-batch-count').textContent = `已选 ${selectedDefects.size} 项`;
  $('coding-batch-review-open').disabled = !selectedDefects.size;
}

function reviewDefect(defect) {
  reviewedDefect = defect;
  const actionable = !defect.closed && !defect.taskId;
  $('coding-review-title').textContent = `#${defect.issue} ${defect.title}`;
  const meta = [`处理人 ID ${defect.assigneeId}`, ...defect.labels.map(label => label.name)];
  if (defect.closed) meta.unshift('CODING 已关闭');
  const worker = defect.taskId && taskWorkerName(tasks.find(task => task.id === defect.taskId));
  if (worker) meta.push(worker);
  $('coding-review-meta').textContent = meta.join(' · ');
  $('coding-review-close').textContent = actionable ? '取消' : '返回';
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
  if (actionable) {
    renderRepositoryList($('coding-repositories'), codingProject, true);
    renderWorkerPicker('coding');
    updateWorkerControls();
  }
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

function renderCodingDefects(defects, lastScan, sourceError, sources = []) {
  codingState = [defects, lastScan, sourceError, sources];
  const channels = new Set(sources.map(sourceKey));
  const codingEnabled = channels.has('coding');
  const entries = (codingEnabled ? defects : []).map(defect => ({
    source: 'coding', ref: '#' + defect.issue, title: defect.title,
    description: defect.suggestedInstruction || defect.description || `处理人 ID ${defect.assigneeId}`,
    status: defect.closed ? 'closed' : defect.taskId ? 'accepted' : 'pending', defect,
  }));
  for (const task of [...tasks].reverse()) {
    const source = sourceKey(task.source);
    if (source === 'coding' || !channels.has(source)) continue;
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
  if (!visiblePendingDefects.length) selectingDefects = false;
  const visibleIssues = new Set(visiblePendingDefects.map(defect => defect.issue));
  for (const issue of selectedDefects) {
    if (!visibleIssues.has(issue)) selectedDefects.delete(issue);
  }
  $('coding-multiselect').hidden = !visiblePendingDefects.length;
  $('coding-multiselect').textContent = selectingDefects ? '退出多选' : '多选';
  $('coding-multiselect').setAttribute('aria-pressed', String(selectingDefects));
  $('coding-batch-bar').hidden = !selectingDefects;
  batchSelectionStatus();
  const tally = new Map();
  for (const entry of candidates) tally.set(entry.source, (tally.get(entry.source) ?? 0) + 1);
  const scanError = codingEnabled && (!inboxChannel || inboxChannel === 'coding') ? sourceError : '';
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
$('coding-select-all').onclick = () => {
  if (selectedDefects.size === visiblePendingDefects.length) selectedDefects.clear();
  else for (const defect of visiblePendingDefects) selectedDefects.add(defect.issue);
  defectSnapshot = null;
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
    const extra = node('details');
    const criteria = node('textarea');
    criteria.maxLength = 12000;
    criteria.rows = 2;
    criteria.placeholder = '每行一条，测试前再确认';
    criteria.setAttribute('aria-label', `#${defect.issue} 验收条件`);
    extra.append(node('summary', '验收条件（可选）'), criteria);
    item.append(label, error, extra);
    return { defect, item, instruction, criteria, error };
  });
  $('coding-batch-title').textContent = `批量审批 ${defects.length} 项 CODING 缺陷`;
  renderWorkerPicker('coding-batch');
  updateWorkerControls();
  renderRepositoryList($('coding-batch-repositories'), codingProject, true);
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
  if (approvingBatch || !batchReviews.length || workerIssue('coding-batch')) return;
  const blank = batchReviews.find(review => !review.instruction.value.trim());
  if (blank) {
    $('coding-batch-dialog-status').textContent = `请填写 #${blank.defect.issue} 的任务指令。`;
    blank.instruction.focus();
    return;
  }
  const controls = [$('coding-batch-close'), $('coding-batch-workspace'),
    ...batchReviews.flatMap(review => [review.instruction, review.criteria])];
  approvingBatch = true;
  updateWorkerControls();
  for (const control of controls) control.disabled = true;
  $('coding-batch-dialog-status').textContent = `正在提交 ${batchReviews.length} 项审批…`;
  const workspaceKind = $('coding-batch-workspace').value;
  const workerTypeId = workerTypes ? $('coding-batch-worker').value : undefined;
  const results = await Promise.allSettled(batchReviews.map(({ defect, instruction, criteria, error }) => {
    error.textContent = '';
    return approveCodingDefect(defect, {
      instruction: instruction.value.trim(), workspaceKind, mergeMode: 'review', criteria: criteria.value.trim(), workerTypeId,
    });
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
  updateWorkerControls();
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
  if (!defect || defect.closed || defect.taskId || approvingDefect || !instruction || workerIssue('coding')) return;
  approvingDefect = true;
  updateWorkerControls();
  $('coding-review-close').disabled = $('coding-instruction').disabled = true;
  $('coding-review-error').textContent = '';
  try {
    const result = await approveCodingDefect(defect, {
      instruction, workspaceKind: $('coding-workspace-mode').value, mergeMode: $('coding-merge-mode').value,
      criteria: $('coding-criteria').value.trim(), workerTypeId: workerTypes ? $('coding-worker').value : undefined,
    });
    $('coding-review').close();
    await refresh();
    openTask(result.taskId);
  } catch (error) {
    $('coding-review-error').textContent = error.message;
  } finally {
    approvingDefect = false;
    updateWorkerControls();
    $('coding-review-close').disabled = $('coding-instruction').disabled = false;
  }
};

let recentSnapshot, recentView = '';
function taskWorkerName(task) {
  if (!task || task.workerTypeId === 'demo') return '';
  return task.workerTypeName || task.workerTypeId || '';
}

function taskSummary(task) {
  const status=task.status;
  const base={status, label:labels[status] ?? status, group:status};
  const p=task.verification;
  if(status!=='completed'||!p) return base;
  const code=p.steps.some(step=>step.status==='waiting_human')?'waiting_human':p.status;
  const group=({verified:'completed', failed:'failed', blocked_uncovered:'failed', running:'running'})[code] ?? 'active';
  return {status:group==='active'?'waiting':group, label:testLabels[code] ?? code, group};
}

function lastActivity(task) {
  return Math.max(messageTime(task.messages?.at(-1)), messageTime({at:task.verification?.updatedAt}));
}

function latestProblem() {
  return tasks.filter(t=>t.retryable || t.reconcilable || taskSummary(t).group==='failed')
    .reverse().sort((a,b)=>lastActivity(b)-lastActivity(a))[0];
}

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
  const grouped = key => key==='all' ? tasks : !key ? tasks.slice(0,5) : tasks.filter(t=>taskSummary(t).group===key);
  $('recent-count').textContent = String(tasks.length);
  $('choose-task').hidden=recentView==='all';
  for(const button of document.querySelectorAll('[data-view]')){
    const key=button.dataset.view;
    if(key==='all') button.hidden=recentView!=='all';
    button.dataset.count=String(grouped(key).length);
  }
  const matching = recentView ? grouped(recentView) : tasks;
  const recent = matching.map(task => {
    const last = task.messages.at(-1);
    const p=task.status==='completed' && task.verification;
    let summary = '';
    if (p?.id) {
      const result = p.status === 'blocked_uncovered' ? '节点全部通过，仍有未覆盖项' :
        `${p.steps.filter(s=>s.status==='pass').length}/${p.steps.length} 已通过`;
      summary = `${Object.keys(p.commits).join(' + ')} · ${result}`;
    } else if (p?.status === 'planned') {
      const repositories = new Set(p.steps.map(step => step.repository).filter(Boolean));
      summary = repositories.size ? `已选 ${repositories.size} 个仓库方案` : `已选 ${p.steps.length} 个测试节点`;
    } else if (p?.status === 'skipped') {
      summary = '本次未测试';
    }
    return {
      id: task.id, source: sourceKey(task.source), title: task.title, issue: task.issue, ...taskSummary(task),
      at: lastActivity(task), worker: taskWorkerName(task),
      excerpt: summary || last?.text?.slice(0, 160).replace(/\s+/g, ' ').trim() || '',
    };
  }).reverse().sort((a, b) => b.at - a.at);
  if (!recentView) recent.splice(5);
  $('card-check').hidden = !latestProblem();
  const signature = JSON.stringify([traceAvailable, recentView, recent]);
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
    if (task.worker) meta.append(node('span', task.worker, 'inbox-ref'));
    if (task.issue) meta.append(node('span', task.issue, 'inbox-ref'));
    if (task.excerpt && task.excerpt !== task.title) meta.append(node('span', task.excerpt, 'recent-excerpt'));
    copy.append(meta);
    const trailing = node('span', '', 'recent-status');
    trailing.append(node('span', task.label, 'badge ' + task.status), time);
    row.append(copy, trailing);
    const entry = node('div', '', 'recent-entry');
    entry.append(row);
    if (!preview) {
      for (const module of traceAvailable ? ['verification', 'trace'] : ['verification']) {
        const name = module === 'verification' ? 'Test' : 'Trace';
        const button = node('button', name, 'recent-link');
        button.type = 'button';
        button.setAttribute('aria-label', `${task.title} · ${name}`);
        button.onclick = () => openTask(task.id, module);
        entry.append(button);
      }
    }
    list.append(entry);
  }
  if (!recent.length) list.append(node('p', recentView === 'waiting' ? '没有等待回复的任务' : recentView === 'running' ? '没有正在执行的任务' : '还没有任务', 'list-empty'));
  $('recent-tasks').replaceChildren(list);
}

const taskTooltip = $('task-tooltip');
let tooltipCard, tooltipTimer;

function hideTaskTooltip() {
  clearTimeout(tooltipTimer);
  if (!tooltipCard) return;
  tooltipCard.removeAttribute('aria-describedby');
  tooltipCard = null;
  taskTooltip.hidden = true;
}

function positionTaskTooltip() {
  const row = tooltipCard.getBoundingClientRect();
  const list = $('tasks').getBoundingClientRect();
  if (row.bottom <= list.top || row.top >= list.bottom) return hideTaskTooltip();
  const left = $('task-sidebar').getBoundingClientRect().right + 16;
  const { innerWidth: width, innerHeight: height } = window;
  const style = taskTooltip.style;
  style.removeProperty('--tip-height');
  if (left + taskTooltip.offsetWidth <= width - 12) {
    const center = (row.top + row.bottom) / 2;
    const h = taskTooltip.offsetHeight;
    const top = Math.max(12, Math.min(center - h / 2, height - h - 12));
    taskTooltip.dataset.side = 'right';
    style.left = left + 'px';
    style.top = top + 'px';
    style.setProperty('--arrow-y', (center - top - 1) + 'px');
  } else {
    const below = height - row.bottom;
    const above = below < taskTooltip.offsetHeight + 24 && row.top > below;
    taskTooltip.dataset.side = above ? 'above' : 'below';
    style.setProperty('--tip-height', ((above ? row.top : below) - 26) + 'px');
    style.left = (width - taskTooltip.offsetWidth) / 2 + 'px';
    style.top = (above ? row.top - 12 - taskTooltip.offsetHeight : row.bottom + 12) + 'px';
  }
}

function showTaskTooltip(card, task) {
  hideTaskTooltip();
  tooltipCard = card;
  $('task-tooltip-title').textContent = task.title;
  $('task-tooltip-source').textContent = sourceName(task.source);
  $('task-tooltip-issue').textContent = String(task.issue ?? '').replace(/^\d+$/, '#$&');
  $('task-tooltip-status').className = 'badge ' + task.status;
  $('task-tooltip-status').textContent = task.label;
  taskTooltip.hidden = false;
  card.setAttribute('aria-describedby', taskTooltip.id);
  positionTaskTooltip();
}

function leaveTaskTooltip() {
  clearTimeout(tooltipTimer);
  // 留出从任务行移入提示卡的时间。
  if (tooltipCard && !tooltipCard.matches(':focus-visible')) {
    tooltipTimer = setTimeout(hideTaskTooltip, 160);
  }
}

taskTooltip.onpointerenter = () => clearTimeout(tooltipTimer);
taskTooltip.onpointerleave = leaveTaskTooltip;
$('tasks').onscroll = () => {
  // 浏览器可能在 pointerenter 或键盘聚焦后才派发自动滚动事件。
  if (!tooltipCard) return;
  if (tooltipCard.matches(':focus-visible')) positionTaskTooltip();
  else hideTaskTooltip();
};
window.addEventListener('resize', hideTaskTooltip);
window.addEventListener('blur', hideTaskTooltip);
document.addEventListener('pointerdown', event => {
  if (!taskTooltip.contains(event.target)) hideTaskTooltip();
});

function renderList() {
  updateRailNavigation();
  const query = $('task-search').value.trim().toLowerCase().replace(/^#\s*/, '');
  const matching = [...tasks].reverse().filter(task =>
    [task.title, task.issue, sourceName(sourceKey(task.source))].some(value => String(value ?? '').toLowerCase().includes(query))
  ).sort((a,b)=>lastActivity(b)-lastActivity(a))
    .map(task => ({ id:task.id, source: sourceKey(task.source), issue:task.issue, title:task.title,
      worker: taskWorkerName(task), ...taskSummary(task) }));
  const matches = (status, filter) => !filter || (filter === 'active'
    ? ['queued', 'running', 'waiting', 'active'].includes(status) : status === filter);
  const rows = matching.filter(task => matches(task.group, taskFilter));
  const counts = Object.fromEntries(['', 'active', 'failed', 'completed'].map(filter =>
    [filter, matching.filter(task => matches(task.group, filter)).length]));
  const signature = JSON.stringify([selected, taskFilter, counts, tasks.length, rows]);
  if (signature === listSnapshot) return;
  hideTaskTooltip();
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
    const badge = node('span', task.label, 'badge ' + task.status);
    card.append(node('b', task.title));
    if (task.worker) {
      const meta = node('span', '', 'task-meta');
      meta.append(badge, node('small', task.worker));
      card.append(meta);
    } else card.append(badge);
    card.onpointerenter = event => {
      if (event.pointerType === 'touch') return;
      if (tooltipCard === card) return clearTimeout(tooltipTimer);
      hideTaskTooltip();
      tooltipTimer = setTimeout(() => showTaskTooltip(card, task), 250);
    };
    card.onpointerleave = leaveTaskTooltip;
    card.onfocus = () => {
      if (card.matches(':focus-visible')) showTaskTooltip(card, task);
    };
    card.onblur = hideTaskTooltip;
    card.onclick = () => {
      hideTaskTooltip();
      openTask(task.id, lastTaskModule(task.id));
    };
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

function imageFile(file) {
  return file.kind === 'image' && /^image\/(png|jpeg|gif|webp)$/i.test(file.mimeType);
}

function previewImage(url, name) {
  const image = $('preview-image');
  $('image-name').textContent = image.alt = name;
  $('preview-error').textContent = '';
  image.onerror = () => { $('preview-error').textContent = '图片预览失败，请尝试保存后查看。'; };
  image.src = $('download-image').href = url;
  $('download-image').download = name;
  $('image-viewer').showModal();
}

$('image-viewer').onclose = () => {
  $('preview-image').removeAttribute('src');
  $('download-image').removeAttribute('href');
};

function openImage(event, url, name) {
  if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
  event.preventDefault();
  previewImage(url, name);
}

let materialSnapshot;
function renderMaterials(task, switched) {
  const files = Array.isArray(task?.attachments) ? task.attachments : [];
  const snapshot = JSON.stringify([task?.id, files]);
  if (snapshot === materialSnapshot) return;
  materialSnapshot = snapshot;
  $('materials').hidden = $('show-materials').hidden = !files.length;
  if ((switched || !files.length) && $('materials').open) $('materials').close();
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
      const image = imageFile(file);
      const link = node('a', image ? '查看原图' : '下载附件');
      link.href = url;
      if (image) {
        link.onclick = event => openImage(event, url, name);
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

$('show-materials').onclick = () => $('materials').showModal();

function messageFiles(task, ids) {
  const files = node('div', '', 'message-files');
  for (const id of ids) {
    const file = task.attachments.find(f => f.id === id);
    if (!file) continue;
    const url = materialPath(task.id, file);
    const name = file.name || '未命名附件';
    if (!url) {
      const status = node('button', name + ' · ' + (file.status === 'pending' ? '准备中' : '查看状态'));
      status.onclick = $('show-materials').onclick;
      files.append(status);
      continue;
    }
    const link = node('a');
    link.href = url;
    if (imageFile(file)) {
      const img = node('img');
      img.alt = '';
      img.src = url;
      link.onclick = event => openImage(event, url, name);
      link.append(img);
    } else link.download = name;
    link.append(node('span', name));
    files.append(link);
  }
  return files;
}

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

function updateLatest() {
  const log = $('transcript');
  $('latest-message').hidden = !previousMessages.length || log.scrollHeight - log.scrollTop - log.clientHeight < 48;
}
$('transcript').onscroll = updateLatest;
$('latest-message').onclick = () => {
  $('transcript').scrollTop = $('transcript').scrollHeight;
  updateLatest();
};

let renderedMaterials;
function chatHandoff({ runId, commits }) {
  const button = node('button', '', 'chat-handoff');
  button.type = 'button';
  button.title = '查看这条回复对应的最近一次验证，版本为启动验证时的提交';
  button.append(chatIcon('nodes'), node('span', '已交接测试'));
  for (const [repo, commit] of Object.entries(commits)) {
    const version = node('code', repo + ' · ' + commit.slice(0, 8));
    version.title = commit;
    button.append(version);
  }
  button.append(chatIcon('next'));
  button.onclick = () => showTaskModule('verification', { verificationTarget: { runId } });
  return button;
}

function renderMessages(task, switched) {
  const messages = task?.messages ?? [];
  const messageList = $('messages');
  messageList.dataset.canFollowUp = String(draftAction === 'follow-up' && !pending.has(selected));
  const appendOnly = !switched && renderedMaterials === materialSnapshot && previousMessages.length <= messages.length &&
    previousMessages.every((old, index) => {
      const current = messages[index];
      return old.id === current.id && old.role === current.role && old.at === current.at && old.text === current.text &&
        JSON.stringify(old.attachmentIds) === JSON.stringify(current.attachmentIds) &&
        old.handoff?.runId === current.handoff?.runId;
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
      if (message.attachmentIds?.length) item.append(messageFiles(task, message.attachmentIds));
      const edit = messageAction('edit', '编辑为后续指令', () => stageMessageFollowUp(message.text));
      edit.classList.add('message-follow-up');
      byline.append(edit);
      item.append(body, byline);
    } else {
      item.append(byline, body);
    }
    if (message.role === 'assistant') {
      if (!preview && message.handoff) item.append(chatHandoff(message.handoff));
      const actions = node('div', '', 'message-actions');
      const copy = messageAction('copy', '复制回复', async () => {
        try {
          await navigator.clipboard.writeText(message.text);
          showMessageStatus('已复制回复。');
        } catch {
          showMessageStatus('复制失败，可选中文字手动复制。');
        }
      });
      actions.append(copy);
      item.append(actions);
    }
    fragment.append(item);
  }
  if (appendOnly) messageList.append(fragment);
  else messageList.replaceChildren(fragment);
  previousMessages = messages;
  renderedMaterials = materialSnapshot;
  if (follow) log.scrollTop = log.scrollHeight;
  updateLatest();
}

function renderRepositories(task, switched) {
  const repositories = task?.repositories ?? [];
  const list = $('repository-list');
  list.hidden = !repositories.length;
  if (switched) list.open = true;
  const signature = JSON.stringify([repositories, task?.permissions, task?.permissionsPending,task?.verification?.commits]);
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
      ['受测版本', task.verification?.commits?.[repo.repoId], 'code'],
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
    thumbnail.tabIndex = 0;
    thumbnail.setAttribute('role', 'button');
    thumbnail.setAttribute('aria-label', '预览 ' + file.name);
    thumbnail.onclick = () => previewImage(url,file.name);
    thumbnail.onkeydown = event => {
      if (event.key === 'Enter' || event.key === ' ') {
        event.preventDefault();
        thumbnail.click();
      }
    };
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

const testLabels = {
  pass: '已通过', verified: '验证完成', fail: '未通过', failed: '验证失败', idle: '待执行',
  running: '执行中', waiting_human: '待验收', pending: '排队中', failed_execution: '执行异常',
  inconclusive: '待定', blocked_uncovered: '存在未覆盖项', cancelled: '已中止', invalidated: '已失效',
  planned: '待验证', skipped: '未测试', waiting_device: '等待设备',
};
let chatProgressSnapshot;
function renderTestProgress(task) {
  $('chat-progress').hidden = !task || preview;
  if (!task || preview) return;
  const progress = task.verification;
  const signature = JSON.stringify([task.id,task.status,progress]);
  if (signature === chatProgressSnapshot) return;
  chatProgressSnapshot = signature;
  const steps = progress?.steps ?? [];
  const passed = steps.filter(step => step.status === 'pass').length;
  const waiting = steps.some(step => step.status === 'waiting_human');
  const run = progress?.id;
  const skipped = progress?.status === 'skipped';
  const note = $('chat-plan-note');
  const uncovered = progress?.status === 'blocked_uncovered';
  note.hidden = !!run && !uncovered;
  note.textContent = uncovered ? '测试节点均已通过，仍有验收项缺少证据。' :
    skipped ? '本次任务已选择跳过测试。' :
    task.status !== 'completed' ? '等待开发交接，完成后可开始验证。' :
    steps.length ? '确认测试方案与验收条件后即可开始验证。' : '尚未选择测试方案。';
  $('chat-test-status').textContent = uncovered ? '验证未完成' :
    run ? `${passed} / ${steps.length} 已通过` : skipped ? '未测试' : '未开始';
  $('chat-segments').replaceChildren(...steps.map(step => node('span','',step.status)));
  const rows = [];
  let repository;
  for (const step of steps) {
    if (step.repository && step.repository !== repository) {
      repository = step.repository;
      const commit = progress.commits?.[repository];
      const group = node('li', repository, 'chat-step-group');
      if (commit) {
        const sha = node('code', commit.slice(0,8));
        sha.title = commit;
        group.append(sha);
      }
      rows.push(group);
    }
    const row = node('li', '', step.status);
    row.append(node('span', step.name), node('span', testLabels[step.status] || step.status));
    rows.push(row);
  }
  $('chat-steps').replaceChildren(...rows);
  $('chat-test-open').textContent = uncovered ? '查看未覆盖项' :
    waiting ? '前往验收' : run ? '查看测试' : steps.length ? '配置测试' : '选择测试方案';
}
$('chat-test-open').onclick = $('session-test').onclick = () => {
  $('thread-info').open = false;
  showTaskModule('verification', { verificationTarget: { current: true } });
};

function renderSession(task) {
  $('thread-info').hidden = !task;
  if (!task) return;
  $('session-title').textContent = task.title;
  $('thread-id').hidden = !task.threadId;
  $('thread-id').textContent = task.threadId ?? '';
  $('session-test').hidden = preview;
  const router = runtimeMode === 'live' && ({ local: '程序分派', coding: 'DeepSeek Router' })[task.source];
  const worker = taskWorkerName(task);
  const legacyMode = router ? router + ' · Codex Worker' : $('mode').textContent;
  const fields = [
    ['任务来源', [sourceName(sourceKey(task.source)),task.issue].filter(Boolean).join(' · ')],
    ['任务状态', $('status').textContent],
    ['对话轮数', task.messages.filter(m => m.role === 'user').length + ' 轮'],
    ['Worker 类型', worker],
    ['执行方式', worker ? router : legacyMode],
    ['任务仓库', task.repositories?.map(r=>r.repoId).join('、')],
    ['测试进度', !preview && $('chat-test-status').textContent],
  ];
  $('session-details').replaceChildren(...fields.filter(([,value])=>value)
    .flatMap(([key,value])=>[node('dt',key),node('dd',value)]));
}

function render() {
  const task = tasks.find(item => item.id === selected);
  const switched = displayedTask !== task?.id;
  if (switched) {
    if ($('image-viewer').open) $('image-viewer').close();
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
  $('issue').title = $('issue').textContent;
  $('chat-title').textContent = task?.title ?? '任务对话';
  $('chat-title').title = task?.title ?? '';
  renderTestProgress(task);
  $('status').hidden = !task;
  const summary = task && taskSummary(task);
  $('status').className = `badge ${summary?.status ?? ''}`;
  const waitingWorkspace = task?.status === 'running' &&
    task.repositories?.some(repo => repo.status === 'waiting_workspace');
  $('status').textContent = waitingWorkspace ? '等待工作区' : summary?.label ?? '';
  $('empty').hidden = Boolean(task?.messages.length);
  $('empty-title').textContent = task ? '等待第一条消息' : '还没有任务对话';
  $('empty-description').textContent = task ? '' : !canCreate ? '接入的任务会显示在任务列表中。' : usesRealWorker() ? '选择仓库项目，创建本地任务。' : '创建一项演示任务，开始与 SA 对话。';
  $('empty-create').textContent = usesRealWorker() ? '＋ 创建本地任务' : '＋ 创建演示任务';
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
  renderSession(task);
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
  if (switched || $('detail').dataset.module !== taskModule || (task && !settingsTab && $('detail').hidden)) showTaskModule(taskModule);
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
    codingProject = data.codingProject ?? null;
    renderCodingDefects(data.codingDefects, data.lastScan, data.sourceError, data.inboxSources);
    traceAvailable = data.trace?.enabled === true && data.trace?.state !== 'unavailable';
    const modeChanged = runtimeMode !== data.mode;
    runtimeMode = data.mode;
    const realWorker = usesRealWorker();
    for (const tab of ['plans', 'resources']) {
      $('rail-' + tab).hidden = $('home-' + tab).hidden = !realWorker;
    }
    renderLocalProjects(data.localProjects ?? []);
    $('mode').textContent = { preview: '本地模拟 · 示例信源', demo: '演示模式 · 模拟 Agent', worker: '本地任务 · Worker 设置', live: 'live · 按来源分派 · Worker 设置', codex: 'Node.js 原型 · Codex' }[data.mode] ?? data.mode;
    canCreate = ['preview', 'demo'].includes(runtimeMode) || (realWorker && data.canCreateLocalTask === true && localProjects.length > 0);
    if (!realWorker) $('start-mode').textContent = canCreate ? '演示任务' : '信源任务';
    $('start-form').hidden = !canCreate;
    $('new-task').hidden = $('create-shortcut').hidden = !canCreate;
    $('start-notice').hidden = canCreate || Array.isArray(data.codingDefects) || (!realWorker && tasks.length > 0);
    $('start-hint').textContent = realWorker
      ? (data.workspaceExecution === 'docker' ? '请在 repositories.toml 配置项目和仓库后创建任务。' : '本地新建任务需要启用 Docker 工作区。')
      : '当前工作区从信源接收任务。选择一项任务查看进展或回复。';
    $('hint-action').textContent = '选择任务';
    $('start-text').disabled = !canCreate || creating;
    $('start-text').placeholder = realWorker ? canCreate ? '描述要处理的问题、预期结果和允许修改的范围…' : '请先配置可用的仓库项目' : canCreate ? '描述任务、复现步骤或预期结果…' : '请选择已有任务，进入对话后回复 SA';
    $('start-details').hidden = !canCreate;
    $('start-project-field').hidden = $('create-project-field').hidden = !realWorker;
    $('start-project').disabled = $('create-project').disabled = !realWorker || !canCreate || creating;
    $('create-project').required = realWorker;
    $('create-title').textContent = realWorker ? '创建本地任务' : '创建演示任务';
    if (!realWorker) $('create-hint').textContent = '使用本地模拟数据验证问答流程。';
    if (modeChanged && realWorker) {
      $('create-form').elements.title.defaultValue = '';
      $('create-form').elements.title.placeholder = '简述本次任务目标';
      $('task-instruction').defaultValue = '';
      $('task-instruction').placeholder = '描述问题、预期结果和允许修改的范围';
    }
    renderWorkerTypes(data);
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
      taskModule = selected ? lastTaskModule(selected) : 'chat';
    }
    if (selected && sessionStorage.getItem(selectionKey) !== selected) sessionStorage.setItem(selectionKey, selected);
    render();
    if (query.has('configureTests') && !$('rail-plans').hidden) {
      const origin = {taskId: query.get('configureTests'), project: query.get('project'), repoId: query.get('repository'), planId: query.get('configurePlan')};
      for (const name of ['configureTests', 'project', 'repository', 'configurePlan']) query.delete(name);
      history.replaceState(null, '', location.pathname + (query.size ? '?' + query : '') + location.hash);
      if (tasks.some(t => t.id === origin.taskId)) await openSettings('plans', origin);
    }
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
function quickTitle(text) {
  return Array.from(text.trim().split('\n')[0]).slice(0, 60).join('');
}
function openCreateForm() {
  if (!canCreate || creating) return;
  $('create-error').textContent = '';
  const form = $('create-form');
  form.reset();
  const text = $('start-text').value.trim();
  if (text) {
    form.elements.title.value = quickTitle(text);
    $('task-instruction').value = text;
  }
  $('task-criteria').value = $('start-criteria').value;
  $('task-criteria-details').open = !!$('task-criteria').value.trim();
  if (usesRealWorker()) {
    $('create-project').value = $('start-project').value;
    renderProjectRepositories('create');
    renderWorkerPicker('create', $('start-worker').value);
    updateWorkerControls();
  }
  $('create').showModal();
}
for (const id of ['new-task', 'create-shortcut', 'empty-create', 'start-details']) $(id).onclick = openCreateForm;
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
  setSettingsTab('');
  $('start-page').hidden = false;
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
  $('start-worker').disabled = $('create-worker').disabled = !canCreate || creating;
  $('create-submit').disabled = !canCreate || creating || !!workerIssue('create');
  $('start-send').disabled = !canCreate || creating || !$('start-text').value.trim() || !!workerIssue('start');
  $('start-criteria').disabled = !canCreate || creating;
}
$('go-home').onclick = $('thread-home').onclick = showHome;
$('rail-current-task').onclick = () => {
  const id = selected ?? sessionStorage.getItem(selectionKey);
  const task = tasks.find(item => item.id === id || item.mergedTaskIds?.includes(id))
    ?? tasks.reduce((latest, item) => !latest || messageTime(item.messages.at(-1)) >= messageTime(latest.messages.at(-1)) ? item : latest, null);
  if (task) openTask(task.id, lastTaskModule(task.id));
};
$('browse-tasks').onclick = () => collapseList(false);
$('home-list').onclick = () => browseTasks();
$('choose-task').onclick = () => document.querySelector('[data-view="all"]').click();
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
function showStartCriteria(open) {
  $('start-criteria').hidden = !open;
  $('start-criteria-toggle').setAttribute('aria-expanded', String(open));
  if (open) $('start-criteria').focus();
}
function clearStartDraft() {
  if (workerTypes) {
    renderWorkerPicker('start');
    renderWorkerPicker('create');
    updateWorkerControls();
  }
  $('start-text').value = '';
  $('start-criteria').value = '';
  $('ac-count').textContent = '';
  showStartCriteria(false);
}
$('start-criteria-toggle').onclick = () => showStartCriteria($('start-criteria').hidden);
$('start-criteria').oninput = () => {
  $('ac-count').textContent = $('start-criteria').value.split('\n').filter(line => line.trim()).length || '';
};
$('card-check').onclick = () => {
  const task = latestProblem();
  if (task) openTask(task.id, task.status==='completed'?'verification':'chat');
  else browseTasks();
};
$('start-text').oninput = updateStartSend;
$('start-form').onkeydown = event => {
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
    const result = await createTask({ project: $('start-project').value, title: quickTitle(instruction), instruction }, 'start');
    clearStartDraft();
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
  creating = true;
  updateStartSend();
  try {
    const input = Object.fromEntries(new FormData(form));
    input.project = $('create-project').value;
    const result = await createTask(input, 'detail');
    $('create').close();
    form.reset();
    clearStartDraft();
    $('workbench').classList.remove('list-open');
    await refresh();
    if (result.taskId) openTask(result.taskId);
  } catch (error) {
    $('create-error').textContent = error.message;
  } finally {
    creating = false;
    updateStartSend();
  }
};
async function poll() {
  await refresh();
  setTimeout(poll, 2000);
}
void poll();
