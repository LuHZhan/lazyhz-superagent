// Trace is independently installable. Both pages share only this local appearance preference.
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
const preview = new URLSearchParams(location.search).get('preview') === '1';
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
const outcomes = { queued: '任务正在排队。', running: 'SA 正在处理这项任务。', completed: '本轮已完成，可在上方查看对话记录。', paused: '任务已暂停。', uncertain: '需要核对原会话的执行结果。', failed: '本次执行失败。' };
const roles = { user: '你', assistant: 'SuperAgent', system: '系统' };
let tasks = [];
const selectionKey = preview ? 'sa-preview-selected-task' : 'sa-selected-task';
const viewKey = selectionKey + '-view';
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
let displayedTask;
let draftKey;
let refreshVersion = 0;
const pending = new Set();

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
  creationAttempts.delete(formKey);
  return result;
}

function openTask(id) {
  selected = id;
  sessionStorage.setItem(selectionKey, id);
  sessionStorage.setItem(viewKey, 'thread');
  $('workbench').classList.remove('list-open');
  render();
  $('chat-title').focus({ preventScroll: true });
}

let recentSnapshot, recentView = '';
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
    const stamp = new Date(last?.at).getTime();
    return {
      id: task.id, title: task.title, issue: task.issue, status: task.status,
      at: Number.isFinite(stamp) ? stamp : 0,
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
    if (task.excerpt && task.excerpt !== task.title) copy.append(node('span', task.excerpt, 'recent-excerpt'));
    row.append(copy, node('small', task.issue), node('span', labels[task.status] ?? task.status, 'badge ' + task.status), time);
    list.append(row);
  }
  if (!recent.length) list.append(node('p', recentView === 'waiting' ? '没有等待回复的任务' : recentView === 'running' ? '没有正在执行的任务' : '还没有任务', 'list-empty'));
  $('recent-tasks').replaceChildren(list);
}

function renderList() {
  const query = $('task-search').value.trim().toLowerCase();
  const filter = $('task-filter').value;
  const rows = [...tasks].reverse().filter(task =>
    (!filter || task.status === filter) && (task.title + ' ' + task.issue).toLowerCase().includes(query)
  ).map(({ id, source, issue, title, status }) => ({ id, source, issue, title, status }));
  const signature = JSON.stringify([selected, rows]);
  if (signature === listSnapshot) return;
  listSnapshot = signature;
  const focused = document.activeElement?.dataset.task;
  const fragment = document.createDocumentFragment();
  for (const task of rows) {
    const card = node('button', '', 'task');
    card.type = 'button';
    card.dataset.task = task.id;
    if (task.id === selected) card.setAttribute('aria-current', 'true');
    const metadata = node('span', '', 'task-meta');
    metadata.append(node('small', `${task.source.toUpperCase()} · ${task.issue}`), node('span', labels[task.status] ?? task.status, `badge ${task.status}`));
    card.append(node('b', task.title), metadata);
    card.title = task.title;
    card.onclick = () => openTask(task.id);
    fragment.append(card);
  }
  if (!rows.length) fragment.append(node('p', tasks.length ? '没有匹配的任务' : '还没有会话', 'list-empty'));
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
  if (switched) $('materials').open = true;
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
  $('materials').open = true;
  $('material-count').focus();
  $('materials').scrollIntoView({ block: 'start' });
};

function renderMessages(task, switched) {
  const messages = task?.messages ?? [];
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
    const body = node('div', message.text, 'message-body');
    if (message.role === 'user') item.append(body, byline);
    else item.append(byline, body);
    fragment.append(item);
  }
  if (appendOnly) $('messages').append(fragment);
  else $('messages').replaceChildren(fragment);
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
  const statusNames = { ready: '工作区已就绪', pending: '等待授权', denied: '保留原范围', failed: '准备失败', preparing: '正在准备' };
  const fragment = document.createDocumentFragment();
  for (const repo of repositories) {
    const item = node('li', '');
    const heading = node('div', '', 'repository-heading');
    heading.append(node('strong', repo.repoId), node('span', statusNames[repo.status] ?? repo.status, 'badge'));
    item.append(heading, node('p', repo.reason));
    if (repo.access) item.append(node('p', `申请：${repo.access === 'read' ? '读取' : '修改'} · 原授权：${repo.grantedAccess === 'write' ? '读写' : repo.grantedAccess === 'read' ? '只读' : '无'} · ${repo.workspaceKind === 'clone' ? '独立 clone' : 'worktree'}`));
    const permission = task?.permissions?.find(value => value.repositoryId === repo.repoId);
    const effects = { allow: '允许', deny: '禁止', ask: '需确认' };
    if (task?.permissionsPending) item.append(node('p', '新指令权限待核对，工作区操作暂停'));
    else if (permission) item.append(node('p', `当前指令范围：读取${effects[permission.read]} · 修改${effects[permission.write]}；操作还须满足仓库配置和授权`));
    if (repo.branch) {
      const branch = repo.baseSha ? `${repo.branch} · 基线 ${repo.baseSha.slice(0, 12)}` : repo.branch;
      item.append(node('code', branch));
    }
    if (repo.worktreePath) item.append(node('code', repo.worktreePath));
    if (repo.error) item.append(node('p', repo.error, 'error'));
    fragment.append(item);
  }
  $('repository-entries').replaceChildren(fragment);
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

function render() {
  const task = tasks.find(item => item.id === selected);
  const switched = displayedTask !== task?.id;
  if (switched) $('action-feedback').textContent = '';
  displayedTask = task?.id;
  renderList();
  if (!task) renderRecent();
  $('start-page').hidden = Boolean(task);
  $('detail').hidden = !task;
  $('go-home').setAttribute('aria-pressed', String(!task));
  $('task-heading').hidden = !task;
  $('issue').textContent = task ? `${task.source.toUpperCase()} / ${task.issue}` : '';
  $('chat-title').textContent = task?.title ?? '任务对话';
  $('chat-title').title = task?.title ?? '';
  $('current-title').textContent = task?.title ?? '';
  $('status').hidden = !task;
  $('status').className = `badge ${task?.status ?? ''}`;
  $('status').textContent = labels[task?.status] ?? task?.status ?? '';
  $('empty').hidden = Boolean(task?.messages.length);
  $('empty-title').textContent = task ? '等待第一条消息' : '还没有任务对话';
  $('empty-description').textContent = task ? '' : !canCreate ? '接入的任务会显示在任务列表中。' : runtimeMode === 'worker' ? '选择仓库项目，创建真实 Codex 任务。' : '创建一项演示任务，开始与 SA 对话。';
  $('empty-create').textContent = runtimeMode === 'worker' ? '＋ 创建真实任务' : '＋ 创建演示任务';
  $('empty-create').hidden = Boolean(task) || !canCreate;
  const pausedQuestion = task?.status === 'paused' && task.questionId;
  const awaiting = task?.status === 'waiting' || pausedQuestion;
  const repoQuestion = awaiting && task.questionKind === 'repository';
  const canReply = awaiting && !repoQuestion;
  const key = canReply ? `draft-${task.id}-${task.questionId ?? 'legacy'}` : null;
  if (key !== draftKey) {
    breakEditing();
    draftKey = key;
    $('reply-text').value = key ? sessionStorage.getItem(key) ?? '' : '';
  }
  $('reply-form').hidden = !canReply;
  $('editing-note').hidden = !canReply || !traceAvailable || preview;
  $('reply-text').readOnly = pending.has(task?.id);
  $('reply-text').placeholder = pausedQuestion ? '任务恢复后，SA 会收到你的答复…' : '补充信息，继续这项任务…';
  const sendLabel = pausedQuestion ? '保存答复' : '发送并继续';
  $('send').setAttribute('aria-label', sendLabel);
  $('send').title = sendLabel + '（Ctrl / ⌘ + Enter）';
  $('send').disabled = pending.has(task?.id) || !$('reply-text').value.trim();
  const requestedRepo = repoQuestion && task.repositories?.find(repo => repo.questionId === task.questionId);
  $('repository-decision').hidden = !repoQuestion;
  $('repository-prompt').textContent = requestedRepo ? `允许这张任务${requestedRepo.access === 'read' ? '读取' : '修改'} ${requestedRepo.repoId}？` : '';
  $('approve-repository').textContent = requestedRepo?.access === 'read' ? '允许本任务读取' : '允许本任务修改';
  for (const id of ['approve-repository', 'deny-repository']) {
    $(id).disabled = !requestedRepo || pending.has(task?.id);
  }
  $('outcome').hidden = !task || Boolean(awaiting);
  $('outcome-text').textContent = task?.status === 'uncertain' && task.pendingInputs > 0
    ? `${task.pendingInputs} 条后续输入已保存，核对原回合后继续。` : outcomes[task?.status] ?? '';
  const retry = task?.status === 'failed' && task.retryable;
  const reconcile = task?.status === 'uncertain' && task.reconcilable;
  $('recovery').hidden = !(retry || reconcile);
  $('recovery').disabled = pending.has(task?.id);
  $('recovery').textContent = retry ? '重新执行' : '核对原会话';
  $('task-error').textContent = task?.error ?? '';
  $('thread-info').hidden = !task?.threadId;
  $('thread-id').textContent = task?.threadId ?? '';
  $('task-trace').hidden = !task || preview || !traceAvailable;
  $('task-trace').href = task ? `/trace?task=${encodeURIComponent(task.id)}` : '/trace';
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
    $('start-notice').hidden = canCreate || (!realWorker && tasks.length > 0);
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
    $('total').textContent = tasks.length;
    $('waiting-count').textContent = tasks.filter(t => t.status === 'waiting').length || '';
    const running = tasks.filter(t => t.status === 'running').length;
    $('counts').textContent = running ? running + ' 执行中' : '';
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
  let body = {};
  if (action === 'reply') {
    body = { text: $('reply-text').value, questionId: task.questionId };
    const intervals = readEditing(key);
    if (!preview && traceAvailable && intervals.length) body.editing = { intervals };
    breakEditing();
  }
  if (action === 'repository-decision') body = { questionId: task.questionId, decision };
  pending.add(id);
  $('action-feedback').textContent = '';
  render();
  try {
    const result = await api(`/api/tasks/${id}/${action}`, body);
    if (action === 'reply' && key) {
      sessionStorage.removeItem(key);
      sessionStorage.removeItem('editing-' + key);
      if (draftKey === key) $('reply-text').value = '';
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
window.addEventListener('blur', breakEditing);
document.addEventListener('visibilitychange', breakEditing);
$('reply-text').oninput = event => {
  if (draftKey && traceAvailable && !preview) observeEditing(draftKey, Date.now());
  if (draftKey) sessionStorage.setItem(draftKey, event.target.value);
  $('send').disabled = pending.has(selected) || !event.target.value.trim();
};
$('reply-text').onkeydown = event => {
  if (!event.isComposing && event.key === 'Enter' && (event.ctrlKey || event.metaKey) && !$('send').disabled) {
    event.preventDefault();
    $('reply-form').requestSubmit();
  }
};
$('reply-form').onsubmit = event => {
  event.preventDefault();
  if (draftKey && !$('send').disabled) void taskAction('reply');
};
$('approve-repository').onclick = () => taskAction('repository-decision', 'approve');
$('stop-workspace').onclick = () => taskAction('workspace-stop');
$('deny-repository').onclick = () => taskAction('repository-decision', 'deny');
$('recovery').onclick = () => {
  const task = tasks.find(item => item.id === selected);
  if (task) void taskAction(task.status === 'failed' ? 'retry' : 'reconcile');
};
$('show-list').onclick = () => {
  $('workbench').classList.add('list-open');
  ($('tasks').querySelector('[aria-current]') ?? $('back-chat')).focus();
};
$('back-chat').onclick = () => {
  $('workbench').classList.remove('list-open');
  ($('detail').hidden ? $('home-list') : $('chat-title')).focus({ preventScroll: true });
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
  selected = null;
  sessionStorage.setItem(viewKey, 'home');
  sessionStorage.removeItem(selectionKey);
  $('workbench').classList.remove('list-open');
  render();
  (canCreate ? $('start-text') : $('choose-task')).focus({ preventScroll: true });
}
function browseTasks(filter = '') {
  collapseList(false);
  $('task-search').value = '';
  $('task-filter').value = filter;
  $('task-filter').hidden = !filter;
  $('workbench').classList.toggle('list-open', matchMedia('(max-width: 760px)').matches);
  renderList();
  ($('tasks').querySelector('button') ?? $('new-task')).focus({ preventScroll: true });
}
function updateStartSend() {
  $('start-send').disabled = !canCreate || creating || !$('start-text').value.trim();
}
$('go-home').onclick = $('thread-home').onclick = showHome;
$('browse-tasks').onclick = () => collapseList(false);
$('home-list').onclick = $('choose-task').onclick = () => browseTasks();
$('waiting-tasks').onclick = () => browseTasks('waiting');
$('connection-info').onclick = () => {
  $('mode').parentElement.open = true;
  $('mode').focus();
};
$('search-tasks').onclick = () => {
  $('task-search').hidden = !$('task-search').hidden;
  $('task-search').value = '';
  if (!$('task-search').hidden) $('task-search').focus();
  renderList();
};
$('filter-tasks').onclick = () => {
  $('task-filter').hidden = !$('task-filter').hidden;
  if ($('task-filter').hidden) $('task-filter').value = '';
  else $('task-filter').focus();
  renderList();
};
$('task-search').oninput = $('task-filter').onchange = renderList;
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
