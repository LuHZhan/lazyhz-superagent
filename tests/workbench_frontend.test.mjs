import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import test from 'node:test';
import { runInNewContext } from 'node:vm';

const script = await readFile(new URL('../public/app.js', import.meta.url), 'utf8');

// Run the shipped module with a pending initial state read. No server, credentials or model.
function workbench() {
  const storage = new Map(), elements = new Map(), handlers = {};
  const element = tag => ({
    tag, dataset: {}, setAttribute(key, value) { this[key] = value; }, children: [], value: '', append(...children) { this.children.push(...children); },
    replaceChildren(...children) { this.children = children; },
    focus() { document.activeElement = this; },
    classList: { add() {}, remove() {} },
    showModal() { this.open = true; }, close() { this.open = false; },
    addEventListener(type, fn) { handlers[type] = fn; },
  });
  const get = id => {
    if (!elements.has(id)) elements.set(id, element(id));
    return elements.get(id);
  };
  const views = ['', 'waiting', 'running'].map(view => Object.assign(get('view-' + view), { dataset: { view } }));
  const taskFilters = ['', 'active', 'failed', 'completed'].map(filter => {
    const tally = element('span');
    return Object.assign(get('filter-' + filter), { dataset: { taskFilter: filter }, querySelector: () => tally });
  });
  const groups = { '[data-view]': views, '[data-task-filter]': taskFilters };
  const document = { ...element(), documentElement: element('html'), querySelectorAll: selector => groups[selector] ?? [], getElementById: get, createElement: element, createElementNS: (_namespace, tag) => element(tag), createDocumentFragment: () => element('fragment') };
  let imageId = 0;
  const context = {
    document, window: element(), localStorage: { getItem: k => storage.get(k), setItem: (k,v) => storage.set(k,v) }, location: { search: '', hash: '' }, URLSearchParams, AbortController,
    sessionStorage: { getItem: k => storage.get(k), setItem: (k, v) => storage.set(k, v), removeItem: k => storage.delete(k) },
    fetch: () => new Promise(() => {}), setTimeout() {}, clearTimeout() {},
    crypto: { randomUUID: () => 'test-event' },
    URL: { createObjectURL: () => 'blob:image-' + ++imageId, revokeObjectURL() {} },
    FileReader: class {
      readAsDataURL(file) {
        this.result = 'data:' + file.type + ';base64,' + file.encoded;
        this.onload();
      }
    },
  };
  runInNewContext(script, context);
  return { get, handlers, storage, run: code => runInNewContext(code, context) };
}

test('the Router thinking checkbox saves its value and restores it on failure', async () => {
  const { get, run } = workbench();
  const control = get('router-thinking');
  run(`let settingsRequests = []; let saveFails = false;
    api = async (path, body) => {
      settingsRequests.push({ path, body });
      if (saveFails) throw new Error('保存失败');
    };
    refresh = async () => {};
  `);
  control.checked = false;
  await control.onchange({ currentTarget: control });
  assert.deepEqual(JSON.parse(run('JSON.stringify(settingsRequests[0])')), {
    path: '/api/settings/router', body: { thinking: false },
  });
  assert.equal(control.disabled, false);
  assert.equal(get('router-settings-status').textContent, '已保存');
  run('saveFails = true');
  control.checked = true;
  await control.onchange({ currentTarget: control });
  assert.equal(control.checked, false);
  assert.equal(control.disabled, false);
  assert.equal(get('router-settings-status').textContent, '保存失败');
});

test('appearance persists and follows changes made in another tab', () => {
  const { run, get, handlers, storage } = workbench();
  assert.equal(run('document.documentElement.dataset.theme'), 'light');
  get('appearance').onclick();
  assert.equal(storage.get('sa-appearance'), 'dark');
  assert.equal(get('appearance')['aria-pressed'], 'true');
  handlers.storage({key: 'sa-appearance', newValue: 'light'});
  assert.equal(run('document.documentElement.dataset.theme'), 'light');
  assert.equal(get('appearance')['aria-pressed'], 'false');
});

test('the current task shortcut opens Chat and remembers the last task from the workbench', () => {
  const { get, run, storage } = workbench();
  run(`traceAvailable = true; taskFilter = 'completed'; const opened = [];
    tasks = [{id: 'task-a', messages: [{at: '2026-12-09T09:00:00Z'}]},
      {id: 'task-b', messages: [{at: '2026-12-09T08:00:00Z'}]}];
    loadTaskTrace = id => opened.push(id);
    render = () => { displayedTask = selected; showTaskModule(taskModule); };`);
  get('task-search').value = '标题';
  get('rail-current-task').onclick();
  assert.equal(run('displayedTask'), 'task-a');
  assert.equal(get('detail').dataset.module, 'chat');
  assert.equal(get('rail-current-task')['aria-pressed'], 'true');
  get('task-trace-tab').onclick({ detail: 0 });
  assert.equal(get('detail').dataset.module, 'trace');
  assert.equal(get('start-page').hidden, true);
  assert.equal(get('task-trace-panel').hidden, false);
  assert.equal(get('task-trace-panel').inert, false);
  assert.equal(get('task-chat-panel').inert, true);
  assert.equal(run('opened[0]'), 'task-a');
  get('rail-current-task').onclick();
  assert.equal(get('detail').dataset.module, 'chat');
  assert.equal(get('task-trace-panel').inert, true);
  assert.equal(get('task-chat-panel').inert, false);
  run("openTask('task-b')");
  get('go-home').onclick();
  assert.equal(get('start-page').hidden, false);
  assert.equal(get('rail-current-task')['aria-pressed'], 'false');
  assert.equal(storage.get('sa-selected-task'), 'task-b');
  get('rail-current-task').onclick();
  assert.equal(run('displayedTask'), 'task-b');
  assert.equal(get('task-search').value, '标题');
  assert.equal(run('taskFilter'), 'completed');
});

test('returning from Trace opens the selected task conversation', async () => {
  const { get, run, storage } = workbench();
  get('workbench').classList = { remove() {} };
  get('chat-title').focus = () => {};
  get('task-chat-tab').focus = () => {};
  run(`selected = displayedTask = 'task-a'; taskModule = 'trace';
    tasks = [{ id: 'task-a' }];
    refresh = async () => { tasks.push({ id: 'task-b', mergedTaskIds: ['draft-b'] }); };
    render = () => { displayedTask = selected; };`);
  await run("returnToTaskChat('draft-b')");
  assert.equal(run('displayedTask'), 'task-b');
  assert.equal(run('taskModule'), 'chat');
  assert.equal(storage.get('sa-selected-task'), 'task-b');
});

test('task arrows move across Chat, Trace and verification without swallowing editor keys', () => {
  const { get, handlers, run } = workbench();
  const tabs = get('task-tabs');
  tabs.getClientRects = () => [{}];
  run(`traceAvailable = true; displayedTask = 'task-a';
    loadTaskTrace = loadTaskVerification = () => {}; window.getSelection = () => ({isCollapsed: true});`);

  const press = (key, path = [], options = {}) => {
    let prevented = false;
    handlers.keydown({key, composedPath: () => path, preventDefault() { prevented = true; }, ...options});
    return prevented;
  };
  const editor = { matches: selector => selector.includes('textarea') };
  const localTabs = { matches: selector => selector.includes('[role="tablist"]') };

  assert.equal(press('ArrowRight', [editor]), false);
  assert.equal(press('ArrowRight', [], {isComposing: true}), false);
  assert.equal(press('ArrowRight', [], {shiftKey: true}), false);
  assert.equal(press('ArrowRight'), true);
  assert.equal(run('taskModule'), 'trace');
  press('ArrowRight', [tabs]);
  assert.equal(run('taskModule'), 'verification');
  assert.equal(press('ArrowRight'), false);
  assert.equal(press('ArrowLeft', [localTabs]), false);
  assert.equal(press('ArrowLeft', [tabs]), true);
  assert.equal(run('taskModule'), 'trace');
  press('End', [tabs]);
  assert.equal(run('taskModule'), 'verification');
  press('Home', [tabs]);
  assert.equal(run('taskModule'), 'chat');
  run("displayedTask = undefined;");
  assert.equal(press('ArrowRight'), false);
});

test('verification opens the selected task without Trace and never starts work on tab entry', () => {
  const { get, run } = workbench();
  run(`const opened = [], requests = [];
    api = async (url, body) => requests.push([url,body]);
    loadTaskVerification = id => opened.push(id);
    displayedTask = 'task-a'; showTaskModule('chat');`);
  get('task-verification-tab').onclick({ detail: 0 });
  assert.equal(run('opened[0]'), 'task-a');
  assert.equal(get('task-verification-tab')['aria-selected'], 'true');
  assert.equal(get('task-verification-panel').inert, false);
  assert.equal(get('task-chat-panel').hidden, true);
  assert.equal(run('adjacentTaskTab(-1)'), 'chat');
  run("displayedTask = 'task-b'; showTaskModule(taskModule)");
  assert.equal(run('opened[1]'), 'task-b');
  get('task-chat-tab').onclick({ detail: 0 });
  assert.equal(get('task-verification-panel').hidden, true);
  assert.equal(run('requests.length'), 0);
});

test('CODING defects are listed without starting work until the approval form is submitted', async () => {
  const { run, get } = workbench();
  run(`let calls = []; let opened;
    api = async (path, body) => { calls.push({path, body}); return {taskId:'t1'}; };
    refresh = async () => {}; openTask = id => { opened = id; };
    const defect = {issue:'21', title:'复现问题', description:'<img>', labels:[], assigneeId:'7',
      url:'https://example.coding.net/p/novel/bug-tracking/issues/21', suggestedInstruction:'排查', draftId:'321'};
    const defects = [defect, {...defect, issue:'22', closed:true}, {...defect, issue:'23', taskId:'existing'}];
    worktreeAvailable = true;
    renderCodingDefects(defects, 'now', '');
  `);
  const statuses = () => get('coding-defects').children.map(row => row.children[1].textContent);
  const filter = value => {
    get('coding-filter').value = value;
    get('coding-filter').onchange();
  };
  assert.deepEqual(statuses(), ['待审批']);
  filter('closed');
  assert.deepEqual(statuses(), ['已关闭']);
  run("renderCodingDefects(defects, 'later', '')");
  assert.deepEqual(statuses(), ['已关闭']);
  get('coding-defects').children[0].onclick();
  assert.equal(get('coding-approve').hidden, true);
  filter('all');
  assert.deepEqual(statuses(), ['待审批', '已关闭', '已受理']);
  filter('pending');
  get('coding-defects').children[0].onclick();
  assert.equal(get('coding-review-description').textContent, '<img>');
  assert.equal(get('coding-instruction').value, '排查');
  assert.equal(get('coding-workspace-mode').value, 'worktree');
  assert.equal(get('coding-merge-mode').value, 'review');
  assert.equal(run('calls.length'), 0);
  await get('coding-review-form').onsubmit({ preventDefault() {} });
  assert.deepEqual(JSON.parse(run('JSON.stringify(calls)')), [{
    path: '/api/coding/defects/21/approve',
    body: { draftId: '321', instruction: '排查', workspaceKind: 'worktree', mergeMode: 'review' },
  }]);
  assert.equal(run('opened'), 't1');
});

test('batch approval starts every confirmed defect concurrently and retries only failures', async () => {
  const { run, get } = workbench();
  run(`const requests = [];
    api = (path, body) => new Promise((resolve, reject) => requests.push({path, body, resolve, reject}));
    refresh = async () => {};
    const first = {issue:'21', title:'第一项', suggestedInstruction:'核对前端', draftId:'321'};
    const second = {issue:'22', title:'第二项', draftId:null};
    worktreeAvailable = true;
    renderCodingDefects([first, second, {...first, issue:'23', closed:true}], 'now', '');
  `);
  get('coding-multiselect').onclick();
  const pick = row => {
    const checkbox = row.children[0];
    checkbox.checked = true;
    checkbox.onchange();
  };
  for (const row of get('coding-defects').children) pick(row);
  get('coding-batch-review-open').onclick();
  assert.equal(get('coding-batch-review').open, true);
  assert.equal(run('requests.length'), 0);
  const rows = get('coding-batch-items').children;
  assert.equal(rows.length, 2);
  const secondInstruction = rows[1].children[0].children[0];
  secondInstruction.value = '核对 App 并验证';
  const submit = get('coding-batch-form').onsubmit;
  const pending = submit({ preventDefault() {} });
  assert.equal(get('coding-batch-approve').disabled, true);
  await submit({ preventDefault() {} });
  assert.deepEqual(JSON.parse(run('JSON.stringify(requests)')), [
    { path: '/api/coding/defects/21/approve', body: { draftId: '321', instruction: '核对前端', workspaceKind: 'worktree', mergeMode: 'review' } },
    { path: '/api/coding/defects/22/approve', body: { draftId: null, instruction: '核对 App 并验证', workspaceKind: 'worktree', mergeMode: 'review' } },
  ]);
  run("requests[0].resolve({taskId:'t1'}); requests[1].reject(new Error('状态已变更'));");
  await pending;
  assert.equal(get('coding-batch-review').open, true);
  assert.equal(get('coding-batch-items').children.length, 1);
  assert.equal(get('coding-batch-items').children[0].children[0].children[0].value, '核对 App 并验证');
  assert.match(get('coding-batch-dialog-status').textContent, /已提交 1 项.*失败 1 项/);
  assert.match(get('coding-batch-items').children[0].children[1].textContent, /状态已变更/);
  const retry = submit({ preventDefault() {} });
  assert.equal(run('requests.length'), 3);
  assert.equal(run('requests[2].path'), '/api/coding/defects/22/approve');
  run("requests[2].resolve({taskId:'t2'});");
  await retry;
  assert.equal(get('coding-batch-review').open, false);
  assert.match(get('coding-batch-status').textContent, /已提交 2 项/);
});

test('message actions prepare a follow-up without submitting or overwriting a draft', () => {
  const { run, get, storage } = workbench();
  run(`selected = 'task'; draftAction = 'follow-up'; draftKey = 'draft-follow-up-task';
    api = () => { throw new Error('Message actions must not send a request'); };`);
  run("stageMessageFollowUp('原来的指令')");
  assert.equal(get('reply-text').value, '原来的指令');
  assert.equal(storage.get('draft-follow-up-task'), '原来的指令');
  assert.equal(get('send').disabled, false);
  run("stageMessageFollowUp('请重新回复')");
  assert.equal(get('reply-text').value, '原来的指令');
  assert.match(get('message-action-status').textContent, /草稿/);
});

test('Chat groups explicitly labelled reply paragraphs and leaves fenced output literal', () => {
  const { run } = workbench();
  const reply = '已修复。回归测试已更新。\n\n复现路径：进入分支社区\n预期结果：保留价格';
  const grouped = run(`assistantMessageBody(${JSON.stringify(reply)})`);
  assert.equal(grouped.children[0].children[0].textContent, '已修复。');
  assert.equal(grouped.children[0].children[1], '回归测试已更新。');
  assert.deepEqual(grouped.children[1].children.map(field => field.textContent), ['复现路径', '进入分支社区', '预期结果', '保留价格']);
  const literal = '```text\n验证：原始输出\n```';
  assert.equal(run(`assistantMessageBody(${JSON.stringify(literal)})`).textContent, literal);
});

test('Chat repository details start collapsed, show real metadata and preserve the open row during updates', () => {
  const { get, run } = workbench();
  const path = String.raw`E:\SA\worktrees\bug-4721\checkout`;
  run(`const repo = {repoId: 'castloop-app', status: 'ready', access: 'write', grantedAccess: 'read',
    workspaceKind: 'worktree', branch: 'sa/bug-4721', baseBranch: 'dev/1.12_branches', worktreePath: ${JSON.stringify(path)}};
    const task = {repositories: [repo, {repoId: 'api', status: 'pending'}],
      permissions: [{repositoryId: 'castloop-app', read: 'allow', write: 'deny'}]};
    renderRepositories(task, true);`);
  const [first, second] = get('repository-entries').children[0].children.map(row => row.children[0]);
  assert.equal(get('repository-list').open, true);
  assert.equal(first.open, false);
  assert.equal(second.open, false);
  const [summary, metadata] = first.children;
  assert.deepEqual(summary.children.filter(child => child.textContent).map(child => child.textContent), ['castloop-app', '工作区已就绪']);
  const fields = Object.fromEntries(metadata.children.map(({ children: [key, value] }) => [key.textContent, value.children[0]?.textContent ?? value.textContent]));
  assert.equal(fields['原授权'], '只读');
  assert.equal(fields['当前指令范围'], '读取允许 · 修改禁止');
  assert.equal(fields['工作分支'], 'sa/bug-4721');
  assert.equal(fields['MR 目标分支'], 'dev/1.12_branches');
  assert.equal(fields['工作区路径'], path);
  first.open = true;
  summary.focus();
  run(`repo.status = 'preparing'; renderRepositories(task, false);`);
  const updated = get('repository-entries').children[0].children[0].children[0];
  assert.equal(updated.open, true);
  assert.equal(run('document.activeElement'), updated.children[0]);
  run('renderRepositories(task, true)');
  assert.equal(get('repository-entries').children[0].children[0].children[0].open, false);
});

test('completed task sends a follow-up using a stable event ID on retry', async () => {
  const { run, get, storage } = workbench();
  run(`render = () => {}; refresh = async () => {}; selected = 'task';
    tasks = [{id:'task', status:'completed', canFollowUp:true}];
    draftKey = 'draft-follow-up-task'; draftAction = 'follow-up';
    let calls = [];
    api = async (path, body) => {
      calls.push({path, body});
      if (calls.length === 1) throw Error('offline');
      return {taskId:'task'};
    };`);
  get('reply-text').value = '修复这张缺陷';
  await run("taskAction('follow-up')");
  assert.equal(get('action-feedback').textContent, 'offline');
  assert.equal(get('reply-text').value, '修复这张缺陷');
  assert.ok(storage.has('attempt-draft-follow-up-task'));
  await run("taskAction('follow-up')");
  const calls = JSON.parse(run('JSON.stringify(calls)'));
  assert.equal(calls[0].path, '/api/tasks/task/follow-up');
  assert.deepEqual(calls[0].body, {text:'修复这张缺陷', eventId:'test-event'});
  assert.deepEqual(calls[1], calls[0]);
  assert.equal(storage.has('attempt-draft-follow-up-task'), false);
});

test('the task panel groups real task states and searches by number or channel', () => {
  const { run, get } = workbench();
  run(`tasks = [
      {id:'history', source:'coding', issue:'4617', title:'历史任务', status:'completed'},
      {id:'waiting', source:'local', issue:'local-1', title:'等待任务', status:'waiting'},
      {id:'running', source:'coding', issue:'4740', title:'执行任务', status:'running'},
      {id:'queued', source:'localhost', issue:'local-2', title:'排队任务', status:'queued'},
      {id:'failed', source:'coding', issue:'4743', title:'失败任务', status:'failed'},
      {id:'paused', source:'coding', issue:'4745', title:'暂停任务', status:'paused'},
    ];
    let resetRequested = false;
    browseTasks = () => { resetRequested = true; };`);
  const rows = () => get('tasks').children[0].children;
  const ids = () => rows().map(row => row.dataset.task);
  run('renderList()');
  assert.deepEqual(ids(), ['paused', 'failed', 'queued', 'running', 'waiting', 'history']);
  get('filter-active').onclick();
  assert.deepEqual(ids(), ['queued', 'running', 'waiting']);
  assert.equal(get('filter-active').querySelector().textContent, 3);
  assert.equal(rows().at(-1).children[1].children[1].textContent, '等待回复');
  get('task-search').value = 'localhost';
  get('task-search').oninput();
  assert.deepEqual(ids(), ['queued', 'waiting']);
  get('task-search').value = '#4617';
  get('task-search').oninput();
  const empty = rows();
  assert.equal(empty[0].textContent, '没有匹配的任务');
  assert.equal(empty[1].textContent, '显示全部任务');
  empty[1].onclick();
  assert.equal(run('resetRequested'), true);
  get('filter-completed').onclick();
  assert.deepEqual(ids(), ['history']);
});

test('channel inbox combines real tracked defects and accepted tasks without demo adapters', () => {
  const { run, get } = workbench();
  run(`let opened;
    openTask = id => { opened = id; };
    tasks = [
      {id:'local-task', source:'local', issue:'manual-2', title:'本地请求', description:'本地复现'},
      {id:'coding-task', source:'coding', issue:'21', title:'已受理缺陷'},
      {id:'future-task', source:'webhook', issue:'req-7', title:'从真实来源接入的记录'},
    ];
    const entries = [{issue:'21',title:'已受理缺陷',taskId:'coding-task'}, {
      issue:'22',title:'待处理缺陷',description:'![界面截图](/attachment) [设计参考](https://example.com/design)',
    }];
    renderCodingDefects(entries, 'now', '');
  `);
  const channels = () => get('inbox-channels').children;
  const source = key => channels().find(button => button.dataset.channel === key);
  const rows = () => get('coding-defects').children;
  assert.deepEqual(channels().map(button => button.textContent), ['全部信道', 'CODING', 'webhook', 'localhost']);
  assert.equal(rows().length, 1);
  assert.equal(rows()[0].children[0].children[1].children[2].textContent, '设计参考 · 1 个附件');
  source('localhost').onclick();
  assert.equal(rows().length, 0);
  get('coding-filter').value = 'accepted';
  get('coding-filter').onchange();
  assert.equal(rows().length, 1);
  assert.equal(rows()[0].children[0].children[1].children[0].textContent, 'localhost');
  rows()[0].onclick();
  assert.equal(run('opened'), 'local-task');
  get('inbox-search').value = 'missing';
  get('inbox-search').oninput();
  assert.equal(get('coding-empty').textContent, '没有匹配的事项。');
  get('inbox-search').value = '';
  get('inbox-search').oninput();
  const unchanged = rows()[0];
  run("renderCodingDefects(entries, 'later', '')");
  assert.equal(rows()[0], unchanged);
  source('coding').onclick();
  assert.equal(rows().length, 1);
  assert.equal(rows()[0].dataset.inboxEntry, 'coding:21');
});

test('worker mode opens the inbox on accepted local tasks when CODING is absent', () => {
  const { run, get } = workbench();
  run("renderCodingDefects(null, null, '', true)");
  assert.equal(get('coding-filter').value, 'accepted');
  assert.equal(get('coding-inbox').hidden, false);
  assert.deepEqual(get('inbox-channels').children.map(button => button.textContent), ['全部信道', 'localhost']);
});

test('status views include matches beyond the five most recent tasks', () => {
  const { run, get } = workbench();
  run("tasks = Array.from({length: 8}, (_,i) => ({id:String(i), title:'任务', status:i ? 'waiting' : 'running', messages:[]}))");
  get('view-waiting').onclick();
  assert.equal(get('recent-tasks').children[0].children.length, 7);
  get('view-running').onclick();
  assert.equal(get('recent-tasks').children[0].children.length, 1);
  assert.equal(get('view-waiting')['aria-pressed'], 'false');
  get('view-').onclick();
  assert.equal(get('recent-tasks').children[0].children.length, 5);
});

test('editing samples split on idle, blur, hidden document and question changes, without recording text', () => {
  const { run, handlers, storage } = workbench();
  run("observeEditing('a', 100); observeEditing('a', 600); observeEditing('a', 7000)");
  handlers.blur();
  run("observeEditing('a', 7010)");
  handlers.visibilitychange();
  run("observeEditing('a', 7020); observeEditing('b', 7030); observeEditing('a', 7040)");
  assert.deepEqual(JSON.parse(storage.get('editing-a')), [
    { startAt: 100, endAt: 600 }, { startAt: 7000, endAt: 7000 }, { startAt: 7010, endAt: 7010 },
    { startAt: 7020, endAt: 7020 }, { startAt: 7040, endAt: 7040 },
  ]);
  run("for (let i = 1; i <= 150; i++) observeEditing('c', i * 6000)");
  assert.equal(JSON.parse(storage.get('editing-c')).length, 128);
});

test('failed reply retains timing, success clears it, and absent Trace does not change reply payload', async () => {
  const { run, get, storage } = workbench();
  run(`render = () => {}; refresh = async () => {}; selected = 't'; tasks = [{id:'t',questionId:'q'}];
    draftKey = 'a'; traceAvailable = true; observeEditing('a', 100);
    api = async () => { throw Error('offline'); }`);
  get('reply-text').value = '答复';
  await run("taskAction('reply')");
  assert.ok(storage.has('editing-a'));
  run('let payload; api = async (_, body) => { payload = body; return {}; }');
  await run("taskAction('reply')");
  assert.equal(run('payload.editing.intervals.length'), 1);
  assert.equal(storage.has('editing-a'), false);
  run('traceAvailable = false');
  get('reply-text').value = '继续';
  await run("taskAction('reply')");
  assert.deepEqual(JSON.parse(run('JSON.stringify(payload)')), { text: '继续', questionId: 'q' });
});

test('image-only replies keep the draft after failure and send it to the original question', async () => {
  const { run, get } = workbench();
  run(`const sent = []; let failUpload = true;
    tasks = [{id:'task-photo', questionId:'q-photo', status:'waiting'}];
    selected = 'task-photo'; draftKey = 'draft-task-photo-q-photo'; draftAction = 'reply';
    render = refresh = () => {};
    api = async (path, body) => { sent.push({ path, body }); if (failUpload) throw new Error('上传失败'); return {taskId:'task-photo'}; };`);
  const picker = get('reply-image-input');
  picker.files = [{name:'expected.png',type:'image/png',size:7,encoded:'c2FtcGxl'}];
  picker.onchange();
  assert.equal(get('send').disabled, false);
  assert.equal(get('reply-images').children[0].children[0].alt, 'expected.png');
  await run("taskAction('reply')");
  assert.equal(get('reply-images').children.length, 1);
  assert.match(get('action-feedback').textContent, /上传失败/);
  run('failUpload = false');
  await run("taskAction('reply')");
  assert.deepEqual(JSON.parse(run('JSON.stringify(sent)')), Array(2).fill({
    path: '/api/tasks/task-photo/reply',
    body: { text: '', questionId: 'q-photo', images: [{name:'expected.png',data:'c2FtcGxl'}] },
  }));
  assert.equal(get('reply-images').hidden, true);
});

test('only exact ready local handles link, only raster images preview, and polling preserves the image', () => {
  const { run, get } = workbench();
  run(`const file = {id:'i', name:'<image>', status:'ready', kind:'image', mimeType:'image/png', url:'/api/tasks/t/attachments/i'};
    const task = {id:'t', attachments:[file, {...file,mimeType:'image/svg+xml'}, {...file,status:'failed',error:'不可用'},
      {...file,url:'https://example.org/image'}, {...file,url:'/api/tasks/other/attachments/i'}, {...file,status:'pending'}]};
    renderMaterials(task, true)`);
  const list = get('material-entries').children[0];
  const links = list.children.flatMap(row => row.children.filter(el => el.tag === 'a'));
  assert.equal(links.length, 2);
  assert.equal(links[0].children[0].tag, 'img');
  assert.equal(links[1].download, '<image>');
  assert.equal(links[1].children.length, 0);
  assert.ok(list.children[2].children.some(el => el.textContent === '不可用'));
  run('renderMaterials(task, false)');
  assert.equal(get('material-entries').children[0], list);
  run('renderMaterials(null, true)');
  assert.equal(get('materials').hidden, true);
});

test('recent tasks follow message time, preserve focus on unchanged polls and open the selected conversation', () => {
  const { run, get } = workbench();
  run(`tasks = Array.from({length: 7}, (_, i) => ({
    id: String(i), title: '任务' + i, issue: String(i), status: 'waiting',
    messages: [{at: i === 0 ? '2026-12-04T10:00:00Z' : i * 1000, text: '最近\\n消息' + i}]
  }));
  openTask = id => { selected = id; };
  renderRecent()`);
  const list = get('recent-tasks').children[0];
  assert.equal(list.children.length, 5);
  const first = list.children[0];
  assert.equal(first.title, '任务0');
  assert.equal(first.children[0].children[1].children.find(child => child.className === 'recent-excerpt').textContent, '最近 消息0');
  first.onclick();
  assert.equal(run('selected'), '0');
  run('renderRecent()');
  assert.equal(get('recent-tasks').children[0], list);
  run("tasks[1].messages.push({at:'2026-12-05T11:00:00Z',text:'更新'}); renderRecent()");
  assert.equal(get('recent-tasks').children[0].children[0].title, '任务1');
});
