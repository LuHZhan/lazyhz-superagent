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
  const document = { ...element(), documentElement: element('html'), querySelectorAll: selector => groups[selector] ?? [], getElementById: get, createElement: element, createDocumentFragment: () => element('fragment') };
  const context = {
    document, window: element(), localStorage: { getItem: k => storage.get(k), setItem: (k,v) => storage.set(k,v) }, location: { search: '', hash: '' }, URLSearchParams, AbortController,
    sessionStorage: { getItem: k => storage.get(k), setItem: (k, v) => storage.set(k, v), removeItem: k => storage.delete(k) },
    fetch: () => new Promise(() => {}), setTimeout() {}, clearTimeout() {},
    crypto: { randomUUID: () => 'test-event' },
  };
  runInNewContext(script, context);
  return { get, handlers, storage, run: code => runInNewContext(code, context) };
}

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
