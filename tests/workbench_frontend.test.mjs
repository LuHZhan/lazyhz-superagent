import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import test from 'node:test';
import { runInNewContext } from 'node:vm';
import { collectChecks, devicePreparation, evidenceView, fileTitle } from '../public/verification-evidence.js';
import { buildSpec, knowledgeLabel, specLabel } from '../public/verification-knowledge.js';
import { appendSuggestions, coverageSummary, planScope, withDefaultPlans } from '../public/verification.js';

test('没有设备映射的项目也能展示业务知识数量', () => {
  const entry = {version:2, targets:[], counts:{terms:12,relations:15,constraints:3}};
  assert.equal(knowledgeLabel(entry), 'v2 · 12 个术语 · 15 条关系 · 3 条约束');
});

const available = ['chapters','entry','more','panel','background'];
const edit = {step:'app:android',screen:'chapters',target:'panel',action:'outside',
  prepare:' entry，more ',touch:'background',property:'visible',expected:'false'};

test('弹层外点击保留排除区域、准备顺序及布尔预期，AI 不能改写或创建规格', () => {
  const vac = buildSpec(edit, available);
  assert.deepEqual(vac,{step_id:'app:android',screen:'chapters',target:'panel',prepare:['entry','more'],
    trigger:{action:'tap',target:'background',exclude:'panel'},property:'visible',expected:false});
  assert.match(specLabel(vac),/排除 panel.*可见 = 否/);
  const item = {description:'弹层关闭',vac};
  assert.deepEqual(appendSuggestions([item],[{...item,vac:{}},{description:'另一项',vac}]),
    [item,{description:'另一项'}]);
});

test('滑动、返回和只读核验的触发方式相互独立', () => {
  const trigger = action=>buildSpec({...edit,action,direction:'up'},available).trigger;
  assert.deepEqual(trigger('swipe'),{action:'swipe',target:'background',direction:'up'});
  assert.deepEqual(trigger('back'),{action:'back',target:'panel'});
  assert.equal(trigger(''),null);
});

test('验收编辑器拒绝未确认的预期、跨项目控件、自我排除和重复触发', () => {
  for (const bad of [{expected:''},{prepare:'other'},{touch:'panel'},{touch:'other'},{prepare:'entry,background'}]) {
    assert.throws(()=>buildSpec({...edit,...bad},available));
  }
});

test('AI 补充验收草稿保留编号和手写顺序，只追加未重复的建议', () => {
  const draft = [{id:'AC-3',description:'点击空白处关闭'}, {description:' 下滑关闭 '}];
  const merged = appendSuggestions(draft, [
    {description:'点击空白处关闭 '}, {description:'下滑关闭'},
    {description:'其他入口不变'}, {description:' 其他入口不变 '},
  ]);
  assert.deepEqual(merged, [...draft, {description:'其他入口不变'}]);
  assert.deepEqual(appendSuggestions(merged, merged), merged);
});

test('相同条件可补充标注，保留手写原文及编号，验证建议不计入覆盖', () => {
  const manual={id:'AC-8',description:' 分割线与设计稿等粗 '};
  const guidance={methods:['human'],gap:'不能测量线宽'};
  const extra={description:'弹层关闭',guidance:{methods:['vac'],gap:''}};
  const items=appendSuggestions([manual],[{description:manual.description.trim(),guidance}, extra]);
  assert.deepEqual(items,[{...manual,guidance},extra]);
  assert.equal(manual.guidance,undefined);
  assert.equal(coverageSummary([items[0]],[],null).count,0);
});

test('只汇总已通过节点的验收项并去重，单节点与全链覆盖分开计算', () => {
  const items=['AC-1','AC-2','AC-3'].map(id=>({id}));
  const attempts=[
    {result:'pass',covered_ac:['AC-1','AC-2']},
    {result:'pass',covered_ac:['AC-2']},
    {result:'fail',covered_ac:['AC-3']},
    {result:'pass',covered_ac:[],output:{evidence:[{criterion_id:null,references:['shot']}]}},
  ];
  assert.deepEqual(coverageSummary(items,attempts,attempts[1]),{passed:1,missing:['AC-3'],count:2});
  assert.equal(coverageSummary(items,attempts,attempts[2]).passed,0);
  assert.deepEqual(coverageSummary(items,attempts,attempts[3]),{passed:0,missing:['AC-3'],count:2});
  assert.equal(coverageSummary(items,attempts).passed,0);
});

test('使用默认方案保留执行顺序、补充说明和没有默认方案的仓库', () => {
  const choices = [{id:'app',default_plan:'full'}, {id:'api'}, {id:'web',default_plan:'unit'}];
  const picked = [{repository_id:'api',plan_id:'unit',supplement:'只读'},
    {repository_id:'app',plan_id:'quick',supplement:'检查弹层'}];
  assert.deepEqual(withDefaultPlans(choices, picked), [picked[0], {...picked[1],plan_id:'full'},
    {repository_id:'web',plan_id:'unit',supplement:''}]);
  assert.equal(picked[1].plan_id,'quick');
});

test('仅所选方案缺项时禁止启动，设备占用只排队，失效选择可以重选', () => {
  const choices = [{id:'app',plans:[
    {id:'full',steps:['编码测试','真实测试'],busyDevices:['mumu'],problem:''},
    {id:'custom',steps:['编码测试','比对'],problem:'缺少 Skill'},
  ]},{id:'api',plans:[]}];
  const scope = plan_id => planScope(choices, [{repository_id:'app',plan_id}]);
  assert.equal(scope('full').count,2);
  assert.equal(scope('full').blocked,false);
  assert.deepEqual(scope('full').skipped,['api']);
  assert.equal(scope('custom').blocked,true);
  assert.equal(scope('deleted').blocked,true);
  assert.equal(planScope([], [{repository_id:'removed',plan_id:'full'}]).blocked,true);
});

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
  get('create-form').elements = { title: { value: '' } };
  get('create-form').reset = () => { get('create-form').elements.title.value = get('task-instruction').value = ''; };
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

test('task creation shows only the chosen project catalog and sends no repository grants', async () => {
  const { get, run } = workbench();
  run(`runtimeMode='worker'; canCreate=true;
    const projects=[
      {id:'mobile',repositories:[{id:'app',role:'移动端',description:'章节阅读'}, {id:'api',role:'服务端',description:'章节服务'}]},
      {id:'admin',repositories:[{id:'web',role:'前端',description:'<管理后台>'}]}
    ];
    renderLocalProjects(projects);`);
  const rows = prefix => get(prefix+'-repositories').children[1].children.map(row =>
    row.children.map(field => field.textContent));
  assert.deepEqual(rows('start'), [['app','移动端','章节阅读'],['api','服务端','章节服务']]);
  get('start-project').value = 'admin';
  get('start-project').onchange();
  run('openCreateForm()');
  assert.deepEqual(rows('create'), [['web','前端','<管理后台>']]);
  get('create-project').value = 'mobile';
  get('create-project').onchange();
  run('renderLocalProjects(projects)');
  assert.equal(rows('create').length, 2);
  assert.deepEqual(rows('start'), [['web','前端','<管理后台>']]);
  await run(`let payload; api = async (path,body) => { payload = body; };
    createTask({project:'mobile',title:'阅读',instruction:'排查',repositories:['api'],issue:'SA-214'}, 'detail')`);
  assert.deepEqual(JSON.parse(run('JSON.stringify(payload)')),
    {project:'mobile',title:'阅读',instruction:'排查',description:'',eventId:'test-event'});
  run('renderLocalProjects([])');
  assert.equal(get('start-repositories').hidden, true);
  assert.equal(get('create-repositories').children.length, 0);
});

test('live quick and detailed forms use local creation independently of the CODING project', async () => {
  const {get, run} = workbench();
  run(`runtimeMode = 'live'; canCreate = true;
    codingProject = { id:'novel', repositories:[] };
    renderLocalProjects([codingProject,{id:'admin',repositories:[{id:'web',role:'前端',description:'后台'}]}]);
    const requests = [];
    api = async (path, body) => requests.push([path, body]);`);
  get('start-project').value = 'admin';
  get('start-project').onchange();
  run('openCreateForm()');
  assert.equal(get('create-project').value, 'admin');
  for (const key of ['start','detail']) {
    await run(`createTask({project:'admin',title:'BUG 21',instruction:'修复后台',issue:'21'},'${key}')`);
  }
  assert.deepEqual(JSON.parse(run('JSON.stringify(requests)')), Array(2).fill([
    '/api/tasks', {project:'admin', title:'BUG 21', instruction:'修复后台', description:'', eventId:'test-event'},
  ]));
  assert.equal(run('codingProject.id'), 'novel');
  await assert.rejects(run("createTask({project:'unknown'}, 'start')"), /选择已配置/);
  run('canCreate = false');
  get('cancel').onclick();
  get('new-task').onclick();
  assert.equal(get('create').open, false);
});

test('local creation keeps the same draft and counts nonempty acceptance criteria across entry points', () => {
  const { get, run } = workbench();
  run("runtimeMode='live'; canCreate=true; renderLocalProjects([{id:'app',repositories:[]}])");
  get('start-text').value = '修复读档\n核对进度';
  get('start-criteria').hidden = true;
  get('start-criteria-toggle').onclick();
  get('start-criteria').value = '保留进度\n  \n能重新打开';
  get('start-criteria').oninput();
  assert.equal(get('ac-count').textContent, 2);
  get('start-criteria-toggle').onclick();
  assert.equal(get('start-criteria').hidden, true);
  for (const entry of ['start-details', 'create-shortcut', 'new-task']) {
    get(entry).onclick();
    assert.equal(get('create-form').elements.title.value, '修复读档');
    assert.equal(get('task-instruction').value, get('start-text').value);
    assert.equal(get('task-criteria').value, get('start-criteria').value);
    assert.equal(get('task-criteria-details').open, true);
    get('cancel').onclick();
  }
  run('clearStartDraft()');
  get('create-shortcut').onclick();
  assert.equal(get('task-criteria').value, '');
  assert.equal(get('ac-count').textContent, '');
  assert.equal(get('task-criteria-details').open, false);
});

test('live session details retain the complete local reference and show the router for this task', () => {
  const { run, get } = workbench();
  run("runtimeMode='live'");
  for (const [source, issue, router] of [
    ['local', 'LOCAL-01234567-1234-1234-1234-123456789012', '程序分派'],
    ['coding', '21', 'DeepSeek Router'],
  ]) {
    run(`renderSession({source:'${source}', issue:'${issue}', title:'读档', messages:[]})`);
    const fields = get('session-details').children.map(row => row.textContent);
    assert.ok(fields.includes(router + ' · Codex Worker'));
    assert.ok(fields.some(field => field?.endsWith(issue)));
  }
});

function workerWorkbench() {
  const { run, get } = workbench();
  run(`runtimeMode = 'live'; canCreate = true;
    renderLocalProjects([{id:'app',repositories:[]}]);
    const codex = {id:'codex',name:'Codex',available:true};
    const other = {id:'other',name:'Other Agent',available:true};
    const catalog = {defaultWorkerTypeId:'codex',workerTypes:[other,codex]};
    renderWorkerTypes(catalog);`);
  const choose = (prefix, id) => {
    const select = get(prefix + '-worker');
    select.value = id;
    select.onchange();
  };
  return { run, get, choose };
}

test('本地任务在快速和详情表单共享类型及重试标识，改选后更新标识，成功后恢复 Codex', async () => {
  const { run, get, choose } = workerWorkbench();
  run(`const calls = [];
    crypto.randomUUID = () => 'event-' + calls.length;
    api = async (path,body) => {
      calls.push(body);
      if (calls.length < 3) throw new Error('连接中断');
      return {taskId:'new'};
    };
    refresh = async () => {}; openTask = () => {};
    FormData = function(form) { return [['title', form.elements.title.value], ['instruction', $('task-instruction').value]]; };`);
  const start = get('start-worker');
  assert.equal(start.value, 'codex');
  assert.match(start.children[1].textContent, /Codex.*默认/);
  get('start-text').value = '排查';
  const submit = { preventDefault() {}, target:get('create-form') };
  await get('start-form').onsubmit(submit);
  assert.equal(run('calls[0].workerTypeId'), 'codex');
  get('start-details').onclick();
  await get('create-form').onsubmit(submit);
  assert.equal(run('calls[0].eventId === calls[1].eventId'), true);
  assert.equal(get('create').open, true);
  choose('create', 'other');
  get('cancel').onclick();
  assert.equal(start.value, 'other');
  assert.doesNotMatch(get('start-mode').textContent, /Codex|订阅/);
  get('start-details').onclick();
  assert.equal(get('create-worker').value, 'other');
  await get('create-form').onsubmit(submit);
  assert.equal(run('calls[2].workerTypeId'), 'other');
  assert.notEqual(run('calls[2].eventId'), run('calls[0].eventId'));
  assert.equal(start.value, 'codex');
  assert.equal(get('create').open, false);
});

test('目录重载失败保留原选择，禁用或删除类型时提示原因且不会自动改选', async () => {
  const { run, get, choose } = workerWorkbench();
  get('start-text').value = '保留草稿';
  run(`const paths = [];
    let fail = true;
    const next = {defaultWorkerTypeId:'codex',workerTypes:[{...codex,available:false,reason:'尚未登录'},other]};
    render = () => {};
    api = async (path, body) => {
      paths.push([path, body]);
      if (fail) throw new Error('配置无效');
      if (path === '/api/state') return {...next,mode:'live',tasks:[],canCreateLocalTask:true,localProjects};
      return next;
    };`);
  await get('reload-worker-types').onclick();
  assert.equal(get('worker-settings-status').textContent, '配置无效');
  assert.equal(get('start-worker').children[1].disabled, false);
  run('fail = false');
  await get('reload-worker-types').onclick();
  assert.deepEqual(JSON.parse(run('JSON.stringify(paths.slice(1))')), [['/api/worker-types/reload',{}],['/api/state',null]]);
  assert.equal(get('start-worker').value, 'codex');
  assert.equal(get('start-worker').children[0].disabled, true);
  assert.match(get('start-worker-error').textContent, /尚未登录/);
  assert.equal(get('start-send').disabled, true);
  choose('start', 'other');
  assert.equal(get('start-send').disabled, false);
  get('start-details').onclick();
  assert.equal(get('create-worker').value, 'other');
  run('renderWorkerTypes({...catalog,workerTypes:[codex]})');
  assert.equal(get('start-text').value, '保留草稿');
  assert.equal(get('create-worker').value, 'other');
  assert.match(get('create-worker-error').textContent, /移除/);
  assert.equal(get('create-submit').disabled, true);
  await assert.rejects(run("createTask({project:'app'}, 'detail')"), /移除/);
  choose('create', 'codex');
  assert.equal(get('create-submit').disabled, false);
  assert.equal(get('start-worker').value, 'codex');
});

test('CODING 单项审批独立默认 Codex，失败保留选择，任务信息按已保存的类型展示', async () => {
  const { run, get, choose } = workerWorkbench();
  choose('start', 'other');
  run(`const calls = [];
    const defect = {issue:'21',title:'审批',labels:[]};
    api = async (path, body) => {
      calls.push(body);
      if (calls.length === 1) throw new Error('审批失败');
      return {taskId:'original'};
    };
    refresh = async () => {}; openTask = () => {};
    reviewDefect(defect);`);
  assert.equal(get('coding-worker').value, 'codex');
  choose('coding', 'other');
  const submit = () => get('coding-review-form').onsubmit({ preventDefault() {} });
  await submit();
  assert.equal(get('coding-worker').value, 'other');
  assert.equal(get('coding-review').open, true);
  run('renderWorkerTypes({...catalog,workerTypes:[codex]})');
  assert.equal(get('coding-approve').disabled, true);
  await submit();
  assert.equal(run('calls.length'), 1);
  run('renderWorkerTypes(catalog)');
  await submit();
  assert.deepEqual(Array.from(run('calls.map(body => body.workerTypeId)')), ['other','other']);
  run(`reviewDefect(defect);
    tasks = [{id:'original',source:'coding',status:'running',messages:[],workerTypeId:'saved',workerTypeName:'Saved Worker'}];
    renderList(); renderRecent(); renderSession(tasks[0]);`);
  assert.equal(get('coding-worker').value, 'codex');
  assert.match(JSON.stringify(get('tasks').children), /Saved Worker/);
  assert.match(JSON.stringify(get('recent-tasks').children), /Saved Worker/);
  const fields = get('session-details').children.map(item => item.textContent);
  assert.ok(fields.includes('Saved Worker'));
  assert.ok(fields.includes('DeepSeek Router'));
  assert.doesNotMatch(fields.join(' '), /Codex/);
});

test('已选择类型后轮询丢失目录不会按默认类型提交，Demo 仍沿用演示接口', async () => {
  const { run, get, choose } = workerWorkbench();
  choose('start', 'other');
  get('start-text').value = '核对';
  run(`const requests = [];
    api = async (path, body) => requests.push({path, body});
    renderWorkerTypes({});`);
  assert.equal(get('start-worker').value, 'other');
  assert.equal(get('start-send').disabled, true);
  await assert.rejects(run("createTask({project:'app'},'start')"), /移除/);
  run('renderWorkerTypes(catalog)');
  assert.equal(get('start-worker').value, 'other');
  assert.equal(get('start-send').disabled, false);
  await run(`runtimeMode = 'demo';
    renderWorkerTypes({defaultWorkerTypeId:'demo',workerTypes:[{id:'demo',name:'Demo',available:true}]});
    createTask({title:'演示',instruction:'核对'},'start')`);
  assert.equal(get('start-worker-field').hidden, true);
  assert.equal(get('worker-settings').hidden, true);
  assert.equal(run("requests.length === 1 && requests[0].path === '/api/demo'"), true);
  assert.equal(run("'workerTypeId' in requests[0].body"), false);
});

test('sidebar New opens the ordinary task form and cancelling keeps the current tab', () => {
  const { get, run } = workbench();
  run("selected = 'original'; canCreate = true; runtimeMode = 'worker'; renderLocalProjects([{id:'app', repositories:[]}])");
  for (const name of ['chat', 'verification', 'trace']) {
    run(`taskModule = '${name}'`);
    get('new-task').onclick();
    assert.equal(get('create').open, true);
    assert.equal(get('create-project').value, 'app');
    get('cancel').onclick();
    assert.equal(get('create').open, false);
    assert.equal(run('selected'), 'original');
    assert.equal(run('taskModule'), name);
  }
  run('canCreate = false');
  get('new-task').onclick();
  assert.equal(get('create').open, false);
});

test('demo task numbers follow the creation event across retries and both forms', async () => {
  const {run} = workbench();
  run(`runtimeMode = 'demo';
    const requests = [];
    const draft = {title:'排查', instruction:'复现', issue:'SA-214'};
    let eventNumber = 0;
    crypto.randomUUID = () => String(++eventNumber).padStart(8, '0') + '-test';
    api = async (path, data) => {
      requests.push(data.issue);
      if (requests.length === 1) throw new Error('offline');
    };`);
  await assert.rejects(run("createTask(draft,'detail')"), /offline/);
  await run("createTask(draft,'detail')");
  await run("createTask(draft,'start')");
  assert.deepEqual(Array.from(run('requests')), ['DEMO-00000001', 'DEMO-00000001', 'DEMO-00000002']);
});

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

test('home and sidebar open the same test settings without creating a task', () => {
  const { get, run } = workbench();
  run('const tabs = []; openSettings = tab => tabs.push(tab)');
  for (const name of ['plans', 'resources']) {
    get('home-' + name).onclick();
    get('rail-' + name).onclick();
  }
  assert.deepEqual(Array.from(run('tabs')), ['plans', 'plans', 'resources', 'resources']);
});

test('the current task shortcut restores each task tab without replacing explicit navigation', () => {
  const { get, run, storage } = workbench();
  run(`traceAvailable = true; taskFilter = 'completed'; const opened = [];
    tasks = [{id: 'task-a', messages: [{at: '2026-12-09T09:00:00Z'}]},
      {id: 'task-b', messages: [{at: '2026-12-09T08:00:00Z'}]}];
    loadTaskTrace = id => opened.push(id);
    loadTaskVerification = id => opened.push(id);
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
  assert.equal(get('detail').dataset.module, 'trace');
  get('go-home').onclick();
  get('rail-current-task').onclick();
  assert.equal(get('task-trace-panel').inert, false);
  assert.equal(get('task-chat-panel').inert, true);
  run("openTask('task-b', lastTaskModule('task-b'))");
  assert.equal(get('detail').dataset.module, 'chat');
  get('task-verification-tab').onclick({ detail: 0 });
  get('go-home').onclick();
  assert.equal(get('start-page').hidden, false);
  assert.equal(get('rail-current-task')['aria-pressed'], 'false');
  assert.equal(storage.get('sa-selected-task'), 'task-b');
  get('rail-current-task').onclick();
  assert.equal(run('displayedTask'), 'task-b');
  assert.equal(get('detail').dataset.module, 'verification');
  assert.equal(run('opened.at(-1)'), 'task-b');
  assert.equal(run("lastTaskModule('task-a')"), 'trace');
  run("openTask('task-b', 'chat')");
  assert.equal(run("lastTaskModule('task-b')"), 'chat');
  run("traceAvailable = false; openTask('task-a', lastTaskModule('task-a'))");
  assert.equal(get('detail').dataset.module, 'chat');
  assert.equal(get('task-trace-panel').inert, true);
  assert.equal(run("lastTaskModule('task-a')"), 'chat');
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

test('task arrows move across Chat, Test and Trace without swallowing editor keys', () => {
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
  assert.equal(run('taskModule'), 'verification');
  press('ArrowRight', [tabs]);
  assert.equal(run('taskModule'), 'trace');
  assert.equal(press('ArrowRight'), false);
  assert.equal(press('ArrowLeft', [localTabs]), false);
  assert.equal(press('ArrowLeft', [tabs]), true);
  assert.equal(run('taskModule'), 'verification');
  press('End', [tabs]);
  assert.equal(run('taskModule'), 'trace');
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
    codingProject = {id:'novel', repositories:[{id:'app',role:'移动端',description:'阅读器'}]};
    worktreeAvailable = true;
    renderCodingDefects(defects, 'now', '', ['coding']);
  `);
  const statuses = () => get('coding-defects').children.map(row => row.children[1].textContent);
  const filter = value => {
    get('coding-filter').value = value;
    get('coding-filter').onchange();
  };
  assert.deepEqual(statuses(), ['待审批']);
  get('coding-defects').children[0].onclick();
  assert.equal(get('coding-review-close').textContent, '取消');
  get('coding-review-close').onclick();
  assert.equal(get('coding-review').open, false);
  assert.deepEqual(statuses(), ['待审批']);
  assert.equal(run('calls.length'), 0);
  filter('closed');
  assert.deepEqual(statuses(), ['已关闭']);
  run("renderCodingDefects(defects, 'later', '', ['coding'])");
  assert.deepEqual(statuses(), ['已关闭']);
  get('coding-defects').children[0].onclick();
  assert.equal(get('coding-approve').hidden, true);
  assert.match(get('coding-review-meta').textContent, /CODING 已关闭/);
  assert.equal(get('coding-review-close').textContent, '返回');
  get('coding-review-close').onclick();
  run("renderCodingDefects(defects.map(d => ({...d, closed:false})), 'reopened', '', ['coding'])");
  assert.deepEqual(statuses(), []);
  filter('pending');
  assert.deepEqual(statuses(), ['待审批', '待审批']);
  run("renderCodingDefects(defects, 'closed again', '', ['coding'])");
  filter('all');
  assert.deepEqual(statuses(), ['待审批', '已关闭', '已受理']);
  filter('pending');
  get('coding-defects').children[0].onclick();
  assert.equal(get('coding-review-description').textContent, '<img>');
  assert.equal(get('coding-repositories').children[0].textContent, '项目 novel · 1 个仓库');
  assert.equal(get('coding-repositories').children[1].children[0].children[2].textContent, '阅读器');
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
  const { run, get, choose } = workerWorkbench();
  run(`const requests = [];
    api = (path, body) => new Promise((resolve, reject) => requests.push({path, body, resolve, reject}));
    refresh = async () => {};
    const first = {issue:'21', title:'第一项', suggestedInstruction:'核对前端', draftId:'321'};
    const second = {issue:'22', title:'第二项', draftId:null};
    codingProject = {id:'novel', repositories:[{id:'web',role:'前端',description:'网页'}]};
    worktreeAvailable = true;
    renderCodingDefects([first, second, {...first, issue:'23', closed:true}], 'now', '', ['coding']);
  `);
  get('coding-multiselect').onclick();
  const firstBox = get('coding-defects').children[0].children[0];
  firstBox.checked = true;
  firstBox.onchange();
  assert.equal(get('coding-select-all').indeterminate, true);
  assert.equal(get('coding-select-all').checked, false);
  get('coding-select-all').onclick();
  assert.equal(get('coding-select-all').checked, true);
  assert.equal(get('coding-select-all').indeterminate, false);
  get('coding-batch-review-open').onclick();
  assert.equal(get('coding-batch-review').open, true);
  assert.equal(get('coding-batch-worker').value, 'codex');
  choose('coding-batch', 'other');
  assert.equal(get('coding-batch-repositories').children[0].textContent, '项目 novel · 1 个仓库');
  assert.equal(get('coding-batch-repositories').children[1].children[0].children[2].textContent, '网页');
  assert.equal(run('requests.length'), 0);
  const rows = get('coding-batch-items').children;
  assert.equal(rows.length, 2);
  const secondInstruction = rows[1].children[0].children[0];
  secondInstruction.value = '核对 App 并验证';
  rows[1].children[2].children[1].value = '弹层可关闭';
  const submit = get('coding-batch-form').onsubmit;
  const pending = submit({ preventDefault() {} });
  assert.equal(get('coding-batch-approve').disabled, true);
  assert.equal(get('coding-batch-worker').disabled, true);
  await submit({ preventDefault() {} });
  assert.deepEqual(JSON.parse(run('JSON.stringify(requests)')), [
    { path: '/api/coding/defects/21/approve', body: { draftId: '321', instruction: '核对前端', workspaceKind: 'worktree', mergeMode: 'review', workerTypeId: 'other' } },
    { path: '/api/coding/defects/22/approve', body: { draftId: null, criteria: '弹层可关闭', instruction: '核对 App 并验证', workspaceKind: 'worktree', mergeMode: 'review', workerTypeId: 'other' } },
  ]);
  run("requests[0].resolve({taskId:'t1'}); requests[1].reject(new Error('状态已变更'));");
  await pending;
  assert.equal(get('coding-batch-review').open, true);
  assert.equal(get('coding-batch-items').children.length, 1);
  assert.equal(get('coding-batch-items').children[0].children[0].children[0].value, '核对 App 并验证');
  assert.match(get('coding-batch-dialog-status').textContent, /已提交 1 项.*失败 1 项/);
  assert.match(get('coding-batch-items').children[0].children[1].textContent, /状态已变更/);
  assert.equal(get('coding-batch-worker').value, 'other');
  assert.equal(get('coding-batch-worker').disabled, false);
  const retry = submit({ preventDefault() {} });
  assert.equal(run('requests.length'), 3);
  assert.equal(run('requests[2].path'), '/api/coding/defects/22/approve');
  assert.equal(run('requests[2].body.workerTypeId'), 'other');
  run("requests[2].resolve({taskId:'t2'});");
  await retry;
  assert.equal(get('coding-batch-review').open, false);
  assert.match(get('coding-batch-status').textContent, /已提交 2 项/);
});

test('assistant replies only offer copy, even when the task accepts follow-ups', () => {
  const { run, get } = workbench();
  get('assistant-mark').content = {cloneNode: () => ({})};
  run(`draftAction = 'follow-up';
    renderMessages({messages:[{id:'answer',role:'assistant',at:1,text:'任务已交接'}]},true)`);
  const message = get('messages').children[0].children[0];
  const actions = message.children.find(child => child.className === 'message-actions');
  assert.deepEqual(actions.children.map(button => button.title), ['复制回复']);
});

test('Chat opens the verification bound to a reply, including links added by polling', () => {
  const { run, get } = workbench();
  get('assistant-mark').content = {cloneNode: () => ({})};
  run(`const reply = {id:'a',role:'assistant',at:1,text:'已交接测试'};
    let opened;
    showTaskModule = (module, options) => { opened = [module, options.verificationTarget.runId]; };
    const display = runId => renderMessages({messages:[{...reply, handoff:runId &&
      {runId, commits:{api:'123456789',app:'abcdef012'}}}]}, false);
    renderMessages({messages:[reply]}, true);`);
  const link = () => get('messages').children[0].children[0].children.find(el => el.className === 'chat-handoff');
  assert.equal(link(), undefined);
  run("display('first')");
  assert.deepEqual(link().children.filter(el => el.tag === 'code').map(el => el.textContent),
    ['api · 12345678', 'app · abcdef01']);
  link().onclick();
  assert.equal(run("opened.join('/')"), 'verification/first');
  run("display('next')");
  link().onclick();
  assert.equal(run("opened.join('/')"), 'verification/next');
});

test('editing a user message prepares a follow-up without submitting or overwriting a draft', () => {
  const { run, get, storage } = workbench();
  run(`selected = 'task'; draftAction = 'follow-up'; draftKey = 'draft-follow-up-task';
    api = () => { throw new Error('Message actions must not send a request'); };`);
  run("stageMessageFollowUp('原来的指令')");
  assert.equal(get('reply-text').value, '原来的指令');
  assert.equal(storage.get('draft-follow-up-task'), '原来的指令');
  assert.equal(get('send').disabled, false);
  run("stageMessageFollowUp('请补充测试依据')");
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
  const waiting = rows().at(-1);
  assert.deepEqual(waiting.children.map(child => child.textContent), ['等待任务', '等待回复']);
  assert.equal(waiting.children[1].className, 'badge waiting');
  assert.equal(waiting.title, undefined);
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
  assert.equal(rows()[0].children[1].textContent, '本轮完成');
  run("tasks[0].verification = {status:'planned', steps:[]}; renderList()");
  get('filter-active').onclick();
  assert.equal(rows()[0].children[1].textContent, '待验证');
  assert.equal(rows()[0].children[1].className, 'badge waiting');
});

test('侧栏提示卡延迟显示完整任务信息，支持移入阅读、键盘操作和列表刷新', () => {
  const { run, get, handlers } = workbench();
  run(`window.innerWidth = 1200; window.innerHeight = 800;
    let pendingTimer;
    setTimeout = (callback, delay) => pendingTimer = {callback, delay};
    clearTimeout = timer => { if (timer === pendingTimer) pendingTimer = null; };
    tasks = [{id:'one', source:'coding', issue:'4617', title:'影游 banner <轮播> & 左右切换',
      status:'completed', verification:{status:'planned', steps:[]}}];
    renderList();`);
  const list = get('tasks'), card = list.children[0].children[0], tip = get('task-tooltip');
  Object.assign(tip, {id:'task-tooltip', hidden:true, offsetWidth:376, offsetHeight:104,
    style:{setProperty(key, value) { this[key] = value; }, removeProperty(key) { delete this[key]; }}});
  get('task-sidebar').getBoundingClientRect = () => ({right:236});
  list.getBoundingClientRect = () => ({top:400, bottom:700});
  card.getBoundingClientRect = () => ({top:420, bottom:476});
  card.removeAttribute = key => { delete card[key]; };
  card.matches = () => false;

  card.onpointerenter({pointerType:'mouse'});
  assert.equal(run('pendingTimer.delay'), 250);
  assert.equal(tip.hidden, true);
  card.onpointerleave();
  assert.equal(run('pendingTimer'), null);
  card.onpointerenter({pointerType:'touch'});
  assert.equal(run('pendingTimer'), null);
  card.onpointerenter({pointerType:'mouse'});
  list.onscroll();
  run('pendingTimer.callback()');
  assert.equal(tip.hidden, false);
  assert.equal(card['aria-describedby'], 'task-tooltip');
  assert.equal(get('task-tooltip-title').textContent, '影游 banner <轮播> & 左右切换');
  assert.equal(get('task-tooltip-source').textContent, 'CODING');
  assert.equal(get('task-tooltip-issue').textContent, '#4617');
  assert.equal(get('task-tooltip-status').textContent, '待验证');
  assert.equal(get('task-tooltip-status').className, 'badge waiting');
  card.onpointerleave();
  assert.equal(run('pendingTimer.delay'), 160);
  tip.onpointerenter();
  assert.equal(run('pendingTimer'), null);
  run('renderList()');
  assert.equal(tip.hidden, false);
  handlers.keydown({key:'Escape'});
  assert.equal(tip.hidden, true);
  assert.equal(card['aria-describedby'], undefined);

  card.matches = selector => selector === ':focus-visible';
  card.onfocus();
  list.onscroll();
  assert.equal(tip.hidden, false);
  get('task-search').value = 'missing';
  get('task-search').oninput();
  assert.equal(tip.hidden, true);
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
    const connected = ['coding', 'webhook', 'local'];
    renderCodingDefects(entries, 'now', '', connected);
  `);
  const channels = () => get('inbox-channels').children;
  const source = key => channels().find(button => button.dataset.channel === key);
  const rows = () => get('coding-defects').children;
  assert.deepEqual(channels().map(button => button.textContent), ['全部信道', 'CODING', 'webhook', 'localhost']);
  assert.equal(rows().length, 1);
  assert.equal(rows()[0].children[0].children[1].children[2].textContent, '设计参考 · 1 个附件');
  get('coding-multiselect').onclick();
  get('coding-select-all').onclick();
  assert.equal(run('selectedDefects.size'), 1);
  source('localhost').onclick();
  assert.equal(rows().length, 0);
  assert.equal(get('coding-batch-bar').hidden, true);
  assert.equal(get('coding-multiselect').hidden, true);
  assert.equal(run('selectedDefects.size'), 0);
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
  run("renderCodingDefects(entries, 'later', '', connected)");
  assert.equal(rows()[0], unchanged);
  source('coding').onclick();
  assert.equal(rows().length, 1);
  assert.equal(rows()[0].dataset.inboxEntry, 'coding:21');
});

test('only connected sources populate the inbox, even with old tasks or cached defect rows', () => {
  const { run, get } = workbench();
  run(`tasks = [
    {id:'imported', source:'github', issue:'42', title:'历史事项'},
    {id:'past-demo', source:'demo', issue:'10', title:'演示数据'},
    {id:'local-task', source:'localhost', issue:'local-3', title:'当前任务'},
  ];
  const defects = [{issue:'21', title:'原信源缺陷'}];
  renderCodingDefects(defects, 'now', '', ['coding','local']);`);
  const channels = () => get('inbox-channels').children;
  const rows = () => get('coding-defects').children;
  assert.deepEqual(channels().map(b => b.dataset.channel), ['', 'coding', 'localhost']);
  channels()[1].onclick();
  get('coding-filter').value = 'all';
  get('coding-filter').onchange();
  assert.equal(rows()[0].dataset.inboxEntry, 'coding:21');
  run("renderCodingDefects(defects, 'now', '旧信源错误', ['local'])");
  assert.equal(channels()[0]['aria-pressed'], 'true');
  assert.deepEqual(rows().map(row => row.dataset.inboxEntry), ['local-task']);
  assert.equal(get('coding-empty').hidden, true);
  assert.equal(run('tasks.length'), 3);
  run("renderCodingDefects(null, null, '', [])");
  assert.equal(rows().length, 0);
  assert.equal(get('coding-empty').textContent, '暂无已接入的信道。');
  run("renderCodingDefects([], null, '', ['coding'])");
  assert.deepEqual(channels().map(b => b.dataset.channel), ['', 'coding']);
});

test('worker mode opens the inbox on accepted local tasks when CODING is absent', () => {
  const { run, get } = workbench();
  run("renderCodingDefects(null, null, '', ['local'])");
  assert.equal(get('coding-filter').value, 'accepted');
  assert.equal(get('coding-inbox').hidden, false);
  assert.deepEqual(get('inbox-channels').children.map(button => button.textContent), ['全部信道', 'localhost']);
});

test('workbench prioritizes the last verification failure and opens Test instead of Chat', () => {
  const { run, get } = workbench();
  run(`tasks = [
    { id:'check', status:'completed', messages:[], verification:{status:'failed', updatedAt:120, steps:[]} },
    { id:'turn', status:'failed', retryable:true, messages:[{at:115}] }
  ];
  openTask = (id, view) => { selected = id + '/' + view; };
  renderRecent()`);
  assert.equal(run('taskSummary(tasks[0]).group'), 'failed');
  get('card-check').onclick();
  assert.equal(run('selected'), 'check/verification');
  run('tasks[1].messages[0].at = 130');
  get('card-check').onclick();
  assert.equal(run('selected'), 'turn/chat');
  for (const [status, group] of Object.entries({verified:'completed', blocked_uncovered:'failed', planned:'active', skipped:'active', running:'running'})) {
    assert.equal(run(`taskSummary({status:'completed',verification:{status:'${status}',steps:[]}}).group`), group);
  }
});

test('Chat 和最近任务区分节点通过与整轮验收覆盖', () => {
  const { run, get } = workbench();
  run(`tasks = [{id:'task',title:'回归',status:'completed',messages:[],verification:{
    id:'run',status:'blocked_uncovered',commits:{app:'1234'},
    steps:[{name:'编码测试',status:'pass'},{name:'视觉比对',status:'pass'}]
  }}]; renderTestProgress(tasks[0]); renderRecent();`);
  assert.equal(get('chat-test-status').textContent, '验证未完成');
  assert.equal(get('chat-plan-note').hidden, false);
  assert.match(get('chat-plan-note').textContent, /缺少证据/);
  assert.equal(get('chat-test-open').textContent, '查看未覆盖项');
  const entry = get('recent-tasks').children[0].children[0];
  assert.match(entry.children[0].children[0].children[1].children.at(-1).textContent, /仍有未覆盖项/);
});

test('Chat shows separate repositories, tested commits and the pending human action', () => {
  const { run, get } = workbench();
  run(`const review = { id:'check', status:'completed', verification:{
    id:'run', status:'running', commits:{api:'abcd1234ef', app:'abcd4567ef'},
    steps:[{name:'编码测试',repository:'api',status:'pass'}, {name:'人工验收',repository:'app',status:'waiting_human'}]
  }};
  renderTestProgress(review)`);
  assert.equal(run('taskSummary(review).label'), '待验收');
  assert.equal(get('chat-test-status').textContent, '1 / 2 已通过');
  assert.equal(get('chat-test-open').textContent, '前往验收');
  const groups = get('chat-steps').children.filter(row => row.className === 'chat-step-group');
  assert.deepEqual(groups.map(row => [row.textContent, row.children[0].textContent]), [['api','abcd1234'],['app','abcd4567']]);
});

test('status views include matches beyond the five most recent tasks', () => {
  const { run, get } = workbench();
  run("tasks = Array.from({length: 8}, (_,i) => ({id:String(i), title:'任务', status:i ? 'waiting' : 'running', messages:[]}))");
  get('view-waiting').onclick();
  assert.equal(get('recent-count').textContent, '8');
  assert.equal(get('recent-tasks').children[0].children.length, 7);
  get('view-running').onclick();
  assert.equal(get('recent-tasks').children[0].children.length, 1);
  assert.equal(get('view-waiting')['aria-pressed'], 'false');
  get('view-').onclick();
  assert.equal(get('recent-tasks').children[0].children.length, 5);
  assert.equal(get('recent-count').textContent, '8');
});

test('recent summaries count distinct repository plans and distinguish skipped tests from missing plans', () => {
  const { run, get } = workbench();
  run(`tasks = ['planned','skipped'].map(status => ({
    id: status, title: status, status: 'completed', messages: [],
    verification: {status, steps: status==='skipped'?[]:[{repository:'app'},{repository:'app'},{repository:'api'}]}
  })); renderRecent();`);
  const rows = get('recent-tasks').children[0].children;
  const texts = rows.map(entry => entry.children[0].children[0].children[1].children.at(-1).textContent);
  assert.deepEqual(texts.sort(), ['已选 2 个仓库方案','本次未测试']);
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

test('Chat previews only explicitly linked, task-bound images and refreshes pending material', () => {
  const { run, get } = workbench();
  run(`const file = {id:'i', name:'example.png', status:'pending', kind:'image', mimeType:'image/png', url:'/api/tasks/t/attachments/i'};
    const task = {id:'t', attachments:[file, {...file,id:'x',status:'ready',url:'/api/tasks/other/attachments/x'}],
      messages:[{id:'old',role:'user',text:'旧消息',at:0}, {id:'new',role:'user',text:'截图',at:1,attachmentIds:['i','x']}]};
    renderMaterials(task,true); renderMessages(task,true)`);
  const messages = () => get('messages').children[0].children;
  assert.equal(messages()[0].children[0].className, 'message-body');
  assert.equal(messages()[1].children[0].children[0].tag, 'button');
  run("file.status='ready'; renderMaterials(task,false); renderMessages(task,false)");
  const [photo, other] = messages()[1].children[0].children;
  assert.equal(photo.href, '/api/tasks/t/attachments/i');
  assert.equal(other.href, undefined);
  photo.onclick({preventDefault() {}});
  assert.equal(get('preview-image').src, photo.href);
  assert.equal(get('image-viewer').open, true);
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
  const first = list.children[0].children[0];
  assert.equal(list.children[0].children[1].textContent, 'Test');
  assert.equal(first.title, '任务0');
  assert.equal(first.children[0].children[1].children.find(child => child.className === 'recent-excerpt').textContent, '最近 消息0');
  first.onclick();
  assert.equal(run('selected'), '0');
  run('renderRecent()');
  assert.equal(get('recent-tasks').children[0], list);
  run("tasks[1].messages.push({at:'2026-12-05T11:00:00Z',text:'更新'}); renderRecent()");
  assert.equal(get('recent-tasks').children[0].children[0].children[0].title, '任务1');
});

test('VaC 按调用展示当前尝试的原始材料，保留同一验收项的不同结论', () => {
  const file = (id, kind, detail) => ({ id, kind, detail, attempt_id: 'now' });
  const request = { criterion_id: 'AC-2', data: { steps: [] } };
  const records = [
    { ...file('old', 'vac_request', request), attempt_id: 'before' },
    file('r1', 'vac_request', request), file('tree', 'vac_source'),
    file('p1', 'vac_report', { result: 'pass', references: ['r1', 'tree'] }),
    file('r2', 'vac_request', request), file('step', 'vac_step', { data: { step: { action: 'tap_element' } } }),
    file('p2', 'vac_report', { result: 'fail', references: ['r2', 'step'] }),
  ];
  const calls = collectChecks({ id: 'now' }, records);
  assert.deepEqual(calls.map(c => [c.criterion, c.status, c.records.map(f => f.id)]),
    [['AC-2', 'pass', ['r1', 'tree']], ['AC-2', 'fail', ['r2', 'step']]]);
  assert.equal(calls[1].steps[0].step.action, 'tap_element');
  assert.deepEqual(collectChecks(null, records), []);
});

test('本体版本随核验请求展示，建模记录不能充当验收报告', () => {
  const attempt = { id: 'now', status: 'running' };
  const build = { id: 'build', kind: 'ontology_build', attempt_id: 'now' };
  assert.equal(fileTitle(build), '项目本体与证据缺口');
  assert.deepEqual(collectChecks(attempt, [build]), []);

  const ontology = { screen: 'chapters', version: 0, target: 'chapter_dialog', trigger: 'tap_outside' };
  const request = { id: 'check', kind: 'vac_request', attempt_id: 'now',
    detail: { criterion_id: 'AC-2', data: { steps: [], ontology } } };
  const files = [build, request];
  const [check] = collectChecks(attempt, files);
  assert.deepEqual(check.records, [request]);
  assert.equal(check.report, undefined);
  assert.equal(check.status, 'running');

  const view = evidenceView({
    $: () => ({ querySelectorAll: () => [], addEventListener() {} }),
    escapeText: String, labels: { running: '等待' }, shade: () => 'idle', icon: () => '',
  });
  view.update(attempt, files, [{ id: 'AC-2', description: '点击弹层外部后应关闭' }]);
  const card = view.panel(attempt);
  assert.match(card, /chapters · v0/);
  assert.match(card, /chapter_dialog · tap_outside/);
  assert.doesNotMatch(card, /VaCOracle 判定/);
});

test('VaC 在执行前即可查看独立检查点、修订版本及审查结果，旧尝试和损坏记录不可混入', () => {
  const view = evidenceView({
    $: () => ({ querySelectorAll: () => [], addEventListener() {} }),
    escapeText: value => String(value).replaceAll('<', '&lt;'), labels: {}, shade: () => 'idle',
    icon: () => '', path: () => '/task/',
  });
  const attempt = { id: 'new', status: 'running' };
  const history = [
    { attempt_id: 'old', id: 'old', kind: 'review_draft', detail: { program: '过期草稿' } },
    { attempt_id: 'new', id: 'one', kind: 'review_criteria', detail: { points: { 'AC-1': ['核对状态'] } } },
    { attempt_id: 'new', id: 'two', kind: 'review_draft',
      detail: { revision: 2, digest: '1234567890abc', session: 'session-abcdefgh', program: { checks: [] } } },
    { attempt_id: 'new', id: 'three', kind: 'review_decision',
      detail: { decision: 'changes_requested', reason: '<b>不能补做动作</b>' } },
    { attempt_id: 'new', id: 'four', kind: 'review_evidence', damaged: true, detail: { reason: '伪造结果' } },
    { attempt_id: 'new', id: 'five', kind: 'review_proposal', detail: { program: { checks: [] } } },
    { attempt_id: 'new', id: 'six', kind: 'review_diagnosis',
      detail: { decision: 'product_defect', reason: '仍然可见' } },
  ];
  view.update(attempt, history, []);
  const panel = view.panel(attempt);
  assert.match(panel, /核对状态/);
  assert.match(panel, /第 2 版 · 1234567890/);
  assert.match(panel, /会话 abcdefgh/);
  assert.match(panel, /退回修改/);
  assert.match(panel, /&lt;b>不能补做动作/);
  assert.match(panel, /记录摘要不匹配/);
  assert.match(panel, /未审查、未执行/);
  assert.match(panel, /诊断意见（不改变机器判定）/);
  assert.match(panel, /产品差异/);
  assert.match(panel, /仍然可见/);
  assert.doesNotMatch(panel, /过期草稿|伪造结果|<b>不能补做动作|VaCOracle 判定/);
  view.update(null, history, []);
  assert.equal(view.reviewHistory(), '');
});

test('设备断开和记录损坏均不产生业务判定', () => {
  const request = { id: 'req', attempt_id: 'now', kind: 'vac_request', detail: { criterion_id: 'AC-1' } };
  const attempt = { id: 'now', status: 'running' };
  assert.equal(collectChecks(attempt, [request])[0].status, 'running');
  for (const row of [{ kind: 'vac_error', detail: { data: { reason: '设备断开' } } },
                     { kind: 'vac_report', damaged: true }]) {
    const [call] = collectChecks(attempt, [request, { ...row, attempt_id: 'now' }]);
    assert.equal(call.status, 'failed_execution');
    assert.ok(call.error);
    assert.equal(call.report, undefined);
  }
});

test('现场证据只展示本次引用的设备材料，不补造 VaC 通过或失败报告', () => {
  const item = { criterion_id: 'AC-1', observed: '分隔线粗细不同', references: ['old', 'shot', 'log', 'tree'] };
  const files = ['device_screenshot', 'device_logs', 'device_ui_tree'].map((tool, index) => ({
    id: item.references[index + 1], kind: 'tool_call', tool, attempt_id: 'now',
  }));
  const [call] = collectChecks({ id: 'now', result: 'fail', output: { evidence: [item] } },
    [...files, { ...files[0], id: 'old', attempt_id: 'before' }, { ...files[0], id: 'unused' }]);
  assert.deepEqual(call.records, files);
  assert.equal(call.status, 'observation');
  assert.equal(call.item.observed, item.observed);
  assert.equal(call.report, undefined);
});

test('准备回执限定本次尝试，准备失败仅展示原因', () => {
  const step = { device: 'mumu-0', repository_id: 'app' };
  const attempt = { id: 'new', input: { repositories: [{ id: 'app', commit_id: 'v2' }] }, status: 'running' };
  const receipt = { kind: 'device_session', attempt_id: 'old', detail: { commit_id: 'v2', app_restarted: true } };
  const run = { artifacts: [receipt] };
  assert.match(devicePreparation(step, attempt, run).text, /正在准备/);
  const failure = devicePreparation(step, { ...attempt, status: 'failed_execution', error: '端口冲突' }, run);
  assert.match(failure.text, /准备失败.*端口冲突/);
  assert.equal(failure.tone, 'fail');
  assert.equal('retry' in failure, false);
  receipt.attempt_id = 'new';
  receipt.detail = { commit_id: 'v2' };
  assert.doesNotMatch(devicePreparation(step, attempt, run).text, /已重启/);
  Object.assign(receipt.detail, { app_restarted: true, recovered_sessions: 1 });
  const result = devicePreparation(step, attempt, run);
  assert.equal(result.ready, true);
  assert.match(result.text, /已回收 1 个残留会话.*已重启目标应用.*目标 v2.*实载 v2/);
  receipt.detail = { commit_id: 'v2', reused: true, app_restarted: false };
  const shared = devicePreparation(step, attempt, run);
  assert.match(shared.text, /沿用上一节点的设备会话.*目标 v2.*实载 v2/);
  assert.doesNotMatch(shared.text, /已重启|已回收/);
  receipt.detail.commit_id = 'v1';
  assert.equal(devicePreparation(step, attempt, run).tone, 'fail');
});

test('Python 沙箱展示原始代码、独立试跑与正式回执，不把试跑结果计为通过', () => {
  const view = evidenceView({
    $: () => ({ querySelectorAll: () => [], addEventListener() {} }),
    escapeText: value => String(value).replaceAll('<', '&lt;'), labels: {pass:'通过',fail:'失败'}, shade: s => s,
    icon: () => '', path: () => '/task/',
  });
  const attempt = {id:'task1',status:'running'};
  const history = [
    {attempt_id:'old',id:'old-report',kind:'program_report',detail:{receipt:{checks:{'AC-1':{passed:true}}}}},
    {attempt_id:'task1',id:'observation',kind:'probe_device'},
    {attempt_id:'task1',id:'probe',kind:'program_probe',detail:{receipt:{
      log:'<试跑>',events:[{action:'screenshot',args:[],ref:'observation'}],checks:{'AC-1':{passed:true}}
    }}},
    {attempt_id:'task1',id:'review',kind:'review_draft',detail:{program:{probe_id:'probe',start:'社区',design:'核对',source:'print("<原文>")'}}},
  ];
  view.update(attempt,history,[]);
  assert.equal(view.criterion('AC-1'),null);
  assert.match(view.panel(attempt),/探索试跑 · 1/);
  assert.match(view.panel(attempt),/送审试跑/);
  assert.match(view.panel(attempt),/data-preview="observation"/);
  assert.match(view.panel(attempt),/&lt;试跑>/);
  assert.doesNotMatch(view.panel(attempt),/正式执行回执/);
  assert.match(view.panel(attempt),/&lt;原文>/);
  history.push({attempt_id:'task1',id:'tap',kind:'program_device'},
    {attempt_id:'task1',id:'report',kind:'program_report',detail:{receipt:{
      events:[{action:'tap',args:[1,2],ref:'tap'}],checks:{'AC-1':{passed:false,observed:'上 2px，下 1px'}}
    }}});
  attempt.output={summary:'宽度不一致'};
  view.update(attempt,history,[]);
  assert.equal(view.criterion('AC-1').status,'fail');
  assert.match(view.panel(attempt),/正式执行回执 · 1/);
  assert.match(view.panel(attempt),/上 2px，下 1px/);
  assert.doesNotMatch(view.panel(attempt),/old-report/);
});
