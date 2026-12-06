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
    addEventListener(type, fn) { handlers[type] = fn; },
  });
  const get = id => {
    if (!elements.has(id)) elements.set(id, element(id));
    return elements.get(id);
  };
  const views = ['', 'waiting', 'running'].map(view => Object.assign(get('view-' + view), { dataset: { view } }));
  const document = { ...element(), documentElement: element('html'), querySelectorAll: selector => selector === '[data-view]' ? views : [], getElementById: get, createElement: element, createDocumentFragment: () => element('fragment') };
  const context = {
    document, window: element(), localStorage: { getItem: k => storage.get(k), setItem: (k,v) => storage.set(k,v) }, location: { search: '', hash: '' }, URLSearchParams, AbortController,
    sessionStorage: { getItem: k => storage.get(k), setItem: (k, v) => storage.set(k, v), removeItem: k => storage.delete(k) },
    fetch: () => new Promise(() => {}), setTimeout() {}, clearTimeout() {},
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
  assert.equal(first.children[0].children[1].textContent, '最近 消息0');
  first.onclick();
  assert.equal(run('selected'), '0');
  run('renderRecent()');
  assert.equal(get('recent-tasks').children[0], list);
  run("tasks[1].messages.push({at:'2026-12-05T11:00:00Z',text:'更新'}); renderRecent()");
  assert.equal(get('recent-tasks').children[0].children[0].title, '任务1');
});
