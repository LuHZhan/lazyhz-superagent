'use strict';

const $ = id => document.getElementById(id);
const layout = $('mock-layout');
const historyPane = $('history');
const input = $('reply-text');
const dialog = $('task-dialog');
const viewTabs = $('mock-view-tabs');
const viewStage = $('mock-chat-panel').parentElement;
const taskPane = viewStage.parentElement;
const narrow = matchMedia('(max-width: 760px)');
const statusLabels = { completed: '本轮完成', waiting: '等待回复', running: '执行中' };
const sampleFile = {
  name: '复现步骤.txt',
  text: '入口：分支社区 → From Others → Play Branch\n\n实际：付费弹窗显示分支正文。\n预期：弹窗保留分支标题、价格和 Get Access 按钮。',
};

const tasks = [
  {
    id: '4721', title: '付费弹窗隐藏分支正文', state: 'completed', repo: 'castloop-app', materials: [sampleFile],
    turns: [{
      request: '帮我复现这张缺陷。如果付费弹窗确实显示了整段分支正文，就移除这段文字，保留原来的购买流程。',
      files: [sampleFile], time: '15:46',
      reply: [
        '已复现并修复。',
        ['原因', '付费弹窗把分支正文当作描述传入，导致标题下方显示了整段内容。'],
        ['改动', '移除弹窗描述，保留分支标题、价格和 Get Access 按钮。'],
        ['验证', '更新回归测试断言，并通过静态检查。真机验证待完成。'],
      ], repliedAt: '16:14',
    }],
  },
  {
    id: '4723', title: '分支社区付费弹窗的 Banner 无法打开会员中心', state: 'waiting', repo: 'castloop-app', materials: [],
    turns: [{ request: '点击付费弹窗里的会员 Banner 没有反应，先确认是哪个入口的问题。', time: '16:08',
      reply: ['我需要确认复现范围。是在分支社区打开付费弹窗后点击 Banner，还是在小说阅读页打开同一个弹窗后点击？'], repliedAt: '16:09' }],
  },
  {
    id: '4729', title: '分支社区的章节详情应支持点击空白处或下划关闭', state: 'running', repo: 'castloop-app', materials: [],
    turns: [{ request: '检查分支社区的章节详情关闭手势。只调整这个入口。', time: '16:44',
      reply: ['正在核对分支社区的入口和关闭手势。会保留其他入口的行为。'], repliedAt: '16:45' }],
  },
  {
    id: '4737', title: '小说阅读页的会员 Banner 点击后未出现会员中心', state: 'completed', repo: 'castloop-app', materials: [],
    turns: [{ request: '确认小说页面的会员入口和分支社区的差异。', time: '15:20',
      reply: ['样例检查已完成。两个入口的弹窗共用展示组件，会员跳转由各自的页面处理。'], repliedAt: '15:28' }],
  },
  {
    id: '4617', title: '影游 Tab 恢复多张 Banner 的轮播与左右滑动', state: 'completed', repo: 'castloop-app', materials: [],
    turns: [{ request: '影游 Tab 只剩一张 Banner，请核对原有的轮播行为。', time: '10:58',
      reply: ['样例检查已完成。多张 Banner 时恢复轮播和手动滑动，单张时保留静态展示。'], repliedAt: '11:05' }],
  },
];

let current = tasks[0];
let filter = 'all';
let previewUrl;
const drafts = new Map();

function node(tag, value, cssClass) {
  const element = document.createElement(tag);
  if (value) element.textContent = value;
  if (cssClass) element.className = cssClass;
  return element;
}

function icon(name) {
  const namespace = 'http://www.w3.org/2000/svg';
  const svg = document.createElementNS(namespace, 'svg');
  const use = document.createElementNS(namespace, 'use');
  svg.setAttribute('class', 'ui-icon');
  svg.setAttribute('aria-hidden', 'true');
  use.setAttribute('href', '#i-' + name);
  svg.append(use);
  return svg;
}

function action(label, symbol, run) {
  const button = node('button', '', 'icon-btn');
  button.type = 'button';
  button.title = label;
  button.setAttribute('aria-label', label);
  button.append(icon(symbol));
  button.onclick = run;
  return button;
}

function draft() {
  if (!drafts.has(current.id)) drafts.set(current.id, { text: '', files: [], editing: false });
  return drafts.get(current.id);
}

function renderTasks() {
  const term = $('task-search').value.trim().replace(/^#/, '').toLowerCase();
  const matching = tasks.filter(task => `${task.id} ${task.title}`.toLowerCase().includes(term));
  for (const button of document.querySelectorAll('[data-filter]')) {
    const key = button.dataset.filter;
    button.setAttribute('aria-pressed', String(key === filter));
    button.firstElementChild.textContent = matching.filter(task => key === 'all' || key === task.state).length;
  }
  const visible = matching.filter(task => filter === 'all' || filter === task.state);
  $('total').textContent = `${visible.length} 项`;
  const rows = visible.map(task => {
    const button = node('button', '', 'task');
    button.type = 'button';
    button.title = task.title;
    if (task === current) button.setAttribute('aria-current', 'true');
    const meta = node('span', '', 'task-meta');
    meta.append(node('small', 'CODING · ' + task.id), node('span', statusLabels[task.state], 'badge ' + task.state));
    button.append(node('b', task.title), meta, node('span', '', 'task-chevron'));
    button.onclick = () => {
      current = task;
      if (narrow.matches) setSidebar(false);
      sync();
      historyPane.scrollTop = 0;
      $('mock-trace-panel').scrollTop = 0;
      const panel = taskPane.dataset.view === 'trace' ? $('mock-trace-panel') : historyPane;
      panel.focus({ preventScroll: true });
    };
    return button;
  });
  $('tasks').replaceChildren(...(rows.length ? rows : [node('p', '没有匹配的任务', 'list-empty')]));
}

function setSidebar(open) {
  layout.classList.toggle(narrow.matches ? 'list-open' : 'list-collapsed', narrow.matches ? open : !open);
  $('show-tasks').setAttribute('aria-expanded', String(open));
}

function showView(view) {
  if (taskPane.dataset.view === view) return;
  viewStage.classList.add('is-switching');
  taskPane.dataset.view = view;
  for (const name of ['chat', 'trace']) {
    const active = name === view;
    const tab = $(`mock-${name}-tab`);
    tab.setAttribute('aria-selected', String(active));
    tab.tabIndex = active ? 0 : -1;
    $(`mock-${name}-panel`).hidden = !active;
  }
  $('mock-rail-trace').setAttribute('aria-current', view === 'trace' ? 'page' : 'false');
}

function renderTrace() {
  $('mock-trace-title').textContent = current.title;
  const stats = [['任务状态', statusLabels[current.state]], ['对话轮次', String(current.turns.length)], ['任务仓库', current.repo]];
  $('mock-trace-stats').replaceChildren(...stats.map(([label, value]) => {
    const field = node('div');
    field.append(node('dt', label), node('dd', value));
    return field;
  }));

  const events = current.turns.flatMap(turn => [
    [turn.time, '收到任务输入', turn.request || turn.files?.map(file => file.name).join('、')],
    [turn.repliedAt, 'Worker 回复', turn.reply[0]],
  ]);
  $('mock-trace-events').replaceChildren(...events.map(([time, title, text]) => {
    const row = node('li');
    const details = node('details');
    details.append(node('summary', title), node('p', text));
    row.append(node('time', time), details);
    return row;
  }));
}

function showDialog(title, ...content) {
  $('dialog-title').textContent = title;
  $('dialog-body').replaceChildren(...content);
  if (!dialog.open) dialog.showModal();
}

function releasePreview() {
  if (previewUrl) URL.revokeObjectURL(previewUrl);
  previewUrl = undefined;
}

async function previewFile(asset) {
  releasePreview();
  if (asset.text) {
    showDialog(asset.name, node('pre', asset.text, 'mock-file-preview'));
  } else if (/^image\/(?:png|jpeg|gif|webp)$/.test(asset.file.type)) {
    previewUrl = URL.createObjectURL(asset.file);
    const image = node('img', '', 'mock-dialog-image');
    image.alt = asset.name;
    image.src = previewUrl;
    showDialog(asset.name, image);
  } else if (asset.file.type === 'text/plain' && asset.file.size <= 65536) {
    const box = node('pre', '正在读取…', 'mock-file-preview');
    showDialog(asset.name, box);
    try { box.textContent = await asset.file.text(); } catch { box.textContent = '文件暂时无法读取。'; }
  } else {
    showDialog(asset.name, node('p', '已添加文件。此格式暂不支持预览。'));
  }
}

function fileButton(asset) {
  const button = node('button', '', 'mock-control mock-file');
  button.type = 'button';
  button.title = asset.name;
  button.append(icon('file'), node('span', asset.name));
  button.onclick = () => void previewFile(asset);
  return button;
}

function renderReply(turn) {
  const body = node('div', '', 'mock-response');
  const summary = turn.reply.filter(line => typeof line === 'string');
  const details = turn.reply.filter(Array.isArray);
  body.append(...summary.map(line => node('p', line, details.length ? 'mock-response-lead' : '')));
  if (details.length) {
    const list = node('dl', '', 'mock-response-details');
    for (const [label, value] of details) {
      list.append(node('dt', label), node('dd', value));
    }
    body.append(list);
  }
  return body;
}

function renderRepository(task) {
  const readOnly = task.id !== '4721';
  const ready = task.state !== 'running';
  const repository = node('details', '', 'mock-repository');
  const summary = node('summary', '', 'mock-repository-summary');
  const status = node('span', ready ? '工作区已就绪' : '准备中', 'mock-repository-status');
  status.dataset.ready = String(ready);
  const mark = node('span', '', 'mock-repository-mark');
  mark.append(icon('folder'));
  const chevron = icon('chevron');
  chevron.classList.add('mock-repository-chevron');
  summary.append(mark, node('strong', task.repo), status, chevron);

  const metadata = node('dl', '', 'mock-repository-meta');
  const branch = `sa/bug-${task.id}`;
  for (const [label, value, glyph] of [
    ['权限', readOnly ? '只读' : '读写'],
    ['工作区类型', 'worktree'],
    ['工作分支', ready ? branch : '待创建', ready ? 'branch' : ''],
    ['MR 目标分支', 'dev/1.12_branches', 'branch'],
    ['工作区路径', ready ? `E:\\SA-Mock\\worktrees\\bug-${task.id}` : '待创建', ready ? 'folder' : ''],
  ]) {
    const field = node('div', '', label === '工作区路径' ? 'mock-repository-path' : '');
    const definition = node('dd');
    if (glyph) definition.append(icon(glyph), node('code', value));
    else definition.textContent = value;
    field.append(node('dt', label), definition);
    metadata.append(field);
  }
  repository.append(summary, metadata);
  $('repositories').replaceChildren(repository);
}

function messages() {
  const rows = [];
  for (const turn of current.turns) {
    const newest = turn === current.turns.at(-1);
    const user = node('article', '', 'mock-message user-turn');
    user.setAttribute('aria-label', '你的消息');
    if (turn.files?.length) {
      const attachments = node('div', '', 'mock-file-row');
      attachments.append(...turn.files.map(fileButton));
      user.append(attachments);
    }
    if (turn.request) user.append(node('div', turn.request, 'mock-user-copy'));
    const userTools = node('div', '', 'mock-message-tools');
    userTools.append(node('time', turn.time, 'mock-meta'));
    if (newest) userTools.append(action('编辑上一条消息', 'edit', () => startEditing(turn)));
    user.append(userTools);

    const reply = node('article', '', 'mock-message');
    reply.setAttribute('aria-label', 'SuperAgent 回复');
    const byline = node('div', '', 'mock-agent');
    const mark = node('img');
    mark.src = '../../favicon.svg';
    mark.alt = '';
    byline.append(mark, node('strong', 'SuperAgent'), node('time', turn.repliedAt, 'mock-meta'));
    const body = renderReply(turn);
    const controls = node('div', '', 'mock-message-tools');
    let copyFeedbackTimer;
    controls.append(action('复制回复', 'copy', async event => {
      const button = event.currentTarget;
      try {
        await navigator.clipboard.writeText(body.innerText);
        $('feedback').textContent = '已复制回复';
        button.title = '复制回复';
        button.replaceChildren(icon('check'));
        button.dataset.copied = 'true';
        clearTimeout(copyFeedbackTimer);
        copyFeedbackTimer = setTimeout(() => {
          button.replaceChildren(icon('copy'));
          delete button.dataset.copied;
        }, 1500);
      } catch {
        const message = '复制不可用，可选中回复手动复制。';
        $('feedback').textContent = message;
        button.title = message;
      }
    }));
    if (newest) controls.append(action('重新生成回复', 'retry', () => {
      turn.revision = (turn.revision ?? 0) + 1;
      turn.reply = simulatedReply(turn.revision);
      turn.repliedAt = clock();
      messages();
      jumpToLatest();
      $('feedback').textContent = '已生成示例回复';
      $('messages').lastElementChild.querySelector('[aria-label="重新生成回复"]').focus({ preventScroll: true });
    }));
    reply.append(byline, body, controls);
    rows.push(user, reply);
  }
  $('messages').replaceChildren(...rows);
  renderTrace();
}

function composer() {
  const value = draft();
  input.value = value.text;
  $('editing').hidden = !value.editing;
  const files = $('pending-files');
  files.hidden = !value.files.length;
  files.replaceChildren(...value.files.map((asset, index) => {
    const button = node('button', '', 'mock-control mock-file');
    button.type = 'button';
    button.setAttribute('aria-label', '移除 ' + asset.name);
    button.append(node('span', asset.name), icon('close'));
    button.onclick = () => { value.files.splice(index, 1); composer(); input.focus(); };
    return button;
  }));
  updateSend();
}

function updateSend() { $('send').disabled = !input.value.trim() && !draft().files.length; }

function startEditing(turn) {
  const old = draft();
  drafts.set(current.id, { text: turn.request, files: [...(turn.files ?? [])], editing: true, previous: old.editing ? old.previous : old });
  composer();
  input.focus();
  input.setSelectionRange(input.value.length, input.value.length);
}

function sync() {
  renderTasks();
  $('task-title').textContent = current.title;
  $('task-ref').textContent = 'CODING / ' + current.id;
  $('task-state').className = 'badge ' + current.state;
  $('task-state').textContent = statusLabels[current.state];
  $('material-count').textContent = String(current.materials.length);
  $('feedback').textContent = '';
  messages();
  renderRepository(current);
  composer();
  updateLatest();
}

function clock() { return new Date().toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' }); }
function simulatedReply(revision = 0) {
  return revision % 2
    ? ['已按刚才的补充信息重整核对步骤。', ['下一步', '先确认复现入口和预期结果，再列出相关文件及验证项。']]
    : ['收到。我会把这条补充加到当前任务的验证范围。', ['下一步', '按复现路径核对当前行为，并记录实际结果。']];
}

function updateLatest() {
  $('latest').hidden = historyPane.scrollHeight - historyPane.clientHeight - historyPane.scrollTop < 110;
}
function jumpToLatest() { historyPane.scrollTop = historyPane.scrollHeight; updateLatest(); }

$('task-search').oninput = renderTasks;
for (const button of document.querySelectorAll('[data-filter]')) {
  button.onclick = () => { filter = button.dataset.filter; renderTasks(); };
}
$('show-tasks').onclick = () => { setSidebar(true); $('task-search').focus(); };
$('hide-tasks').onclick = () => { setSidebar(false); $('show-tasks').focus(); };
$('mock-rail-trace').onclick = event => {
  event.preventDefault();
  if (narrow.matches) setSidebar(false);
  showView('trace');
  $('mock-trace-tab').focus({ preventScroll: true });
};
let swipeStart;
let swipeHandled = false;
viewTabs.onpointerdown = event => {
  swipeStart = event.isPrimary && event.button === 0 ? { x: event.clientX, y: event.clientY } : null;
  swipeHandled = false;
};
viewTabs.onpointerup = event => {
  if (!swipeStart || !event.isPrimary) return;
  const distance = event.clientX - swipeStart.x;
  const height = event.clientY - swipeStart.y;
  swipeStart = null;
  if (Math.abs(distance) < 24 || Math.abs(distance) <= Math.abs(height)) return;
  swipeHandled = true;
  const view = distance > 0 ? 'trace' : 'chat';
  showView(view);
  $(`mock-${view}-tab`).focus({ preventScroll: true });
};
viewTabs.onpointercancel = () => { swipeStart = null; };
for (const view of ['chat', 'trace']) {
  $(`mock-${view}-tab`).onclick = event => {
    if (!swipeHandled || event.detail === 0) showView(view);
  };
}
viewTabs.onkeydown = event => {
  const direction = { ArrowLeft: 'chat', Home: 'chat', ArrowRight: 'trace', End: 'trace' }[event.key];
  if (!direction) return;
  event.preventDefault();
  showView(direction);
  $(`mock-${direction}-tab`).focus();
};
$('latest').onclick = jumpToLatest;
historyPane.addEventListener('scroll', updateLatest, { passive: true });
new ResizeObserver(updateLatest).observe(historyPane);
dialog.addEventListener('close', releasePreview);
$('open-materials').onclick = () => {
  const group = node('div', '', 'mock-file-row');
  group.append(...current.materials.map(fileButton));
  showDialog('任务材料', current.materials.length ? group : node('p', '此任务暂无材料。'));
};
$('open-context').onclick = () => {
  const context = node('dl', '', 'mock-context');
  for (const [key, value] of [['任务', 'CODING / ' + current.id], ['状态', statusLabels[current.state]], ['仓库', current.repo], ['执行方式', 'DeepSeek Router · Codex Worker']]) {
    context.append(node('dt', key), node('dd', value));
  }
  showDialog('任务详情', context);
};
$('add-files').onclick = () => $('file-input').click();
$('file-input').onchange = event => {
  draft().files.push(...Array.from(event.target.files, file => ({ name: file.name, file })));
  event.target.value = '';
  composer();
};
$('cancel-edit').onclick = () => { drafts.set(current.id, draft().previous); composer(); input.focus(); };
input.oninput = () => { draft().text = input.value; updateSend(); };
input.onkeydown = event => {
  if (event.key !== 'Enter' || event.shiftKey || event.isComposing || event.keyCode === 229) return;
  event.preventDefault();
  if (!$('send').disabled) $('reply').requestSubmit();
};
$('reply').onsubmit = event => {
  event.preventDefault();
  const value = draft();
  const request = input.value.trim();
  if (!request && !value.files.length) return;
  const turn = { request, files: value.files, time: clock(), reply: simulatedReply(), repliedAt: clock() };
  if (value.editing) current.turns.splice(-1, 1, turn);
  else current.turns.push(turn);
  if (value.previous) drafts.set(current.id, value.previous);
  else drafts.delete(current.id);
  messages();
  composer();
  $('feedback').textContent = '已收到示例回复';
  jumpToLatest();
  input.focus({ preventScroll: true });
};

setSidebar(!narrow.matches);
sync();
