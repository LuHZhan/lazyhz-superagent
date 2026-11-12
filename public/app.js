const $ = id => document.getElementById(id);
const hash = location.hash.slice(1);
if (hash) { sessionStorage.setItem('sac-token', hash); history.replaceState(null, '', '/'); }
const token = sessionStorage.getItem('sac-token');
let selected;
let snapshot = '';
const labels = { queued: '排队中', running: '执行中', waiting: '等待回复', completed: '本轮完成', paused: '已暂停', uncertain: '待核对', failed: '失败' };
async function api(path, body) {
  const response = await fetch(path, { method: body ? 'POST' : 'GET', headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' }, body: body ? JSON.stringify(body) : undefined });
  if (response.status === 403) throw new Error('请使用后台启动时输出的完整链接打开工作台。');
  const result = await response.json();
  if (!response.ok) throw new Error(result.error ?? '请求失败');
  return result;
}
function node(tag, text, cls) { const el = document.createElement(tag); el.textContent = text; if (cls) el.className = cls; return el; }
function renderDetail(task) {
  const detail = $('detail'); detail.replaceChildren();
  const title = node('div', '', 'detail-title');
  title.append(node('small', `${task.source.toUpperCase()} / ${task.issue}`), node('h2', task.title), node('span', labels[task.status], 'badge'));
  detail.append(title);
  if (task.error) detail.append(node('p', task.error, 'error'));
  for (const message of task.messages) {
    const item = node('div', '', `message ${message.role}`);
    item.append(node('small', `${{ user: '你', assistant: 'SAC', system: '系统' }[message.role]} · ${new Date(message.at).toLocaleString()}`), node('div', message.text));
    detail.append(item);
  }
  if (task.threadId) detail.append(node('p', `会话 ${task.threadId}`, 'thread'));
  if (task.status === 'waiting') {
    const form = node('form', '');
    const input = document.createElement('textarea'); input.required = true; input.maxLength = 12000; input.placeholder = '补充材料，继续这张任务…'; input.setAttribute('aria-label', '回复 SAC');
    input.value = sessionStorage.getItem(`draft-${task.id}`) ?? '';
    input.oninput = () => sessionStorage.setItem(`draft-${task.id}`, input.value);
    const actions = node('div', '', 'actions'); const submit = node('button', '发送并继续'); actions.append(submit); form.append(input, actions);
    form.onsubmit = async event => {
      event.preventDefault(); submit.disabled = true;
      try { await api(`/api/tasks/${task.id}/reply`, { text: input.value }); sessionStorage.removeItem(`draft-${task.id}`); snapshot = ''; await refresh(); }
      catch (error) { $('notice').textContent = error.message; submit.disabled = false; }
    };
    detail.append(form);
  }
}
async function refresh() {
  try {
    const data = await api('/api/state');
    $('mode').textContent = data.mode === 'demo' ? '演示模式 · 模拟 Agent' : 'Codex 模式';
    $('new-task').hidden = data.mode !== 'demo';
    $('notice').textContent = data.sourceError || (data.mode === 'demo' ? '演示模式使用本地模拟问答。切换 Codex 模式后，可连接真实账号与 CODING。' : '首轮信道版本 · 本地问答');
    $('total').textContent = data.tasks.length;
    $('running').textContent = data.tasks.filter(t => t.status === 'running').length;
    $('waiting').textContent = data.tasks.filter(t => t.status === 'waiting').length;
    $('source').textContent = data.source;
    if (data.lastScan) $('scan').textContent = `最近成功扫描 ${new Date(data.lastScan).toLocaleString()}`;
    selected ??= data.tasks[0]?.id;
    const current = JSON.stringify(data.tasks) + selected;
    if (current === snapshot) return;
    snapshot = current;
    $('tasks').replaceChildren();
    for (const task of [...data.tasks].reverse()) {
      const card = node('button', '', `task ${task.status} ${selected === task.id ? 'selected' : ''}`);
      card.append(node('small', `${task.source.toUpperCase()} · ${task.issue}`), node('b', task.title), node('span', labels[task.status], 'badge'));
      card.onclick = () => { selected = task.id; snapshot = ''; void refresh(); };
      $('tasks').append(card);
    }
    const task = data.tasks.find(t => t.id === selected); if (task) renderDetail(task);
  } catch (error) { $('notice').textContent = `${error.message} 工作台暂时无法获取最新状态。`; }
}
$('new-task').onclick = () => $('create').showModal();
$('cancel').onclick = () => $('create').close();
$('create-form').onsubmit = async event => {
  event.preventDefault(); const submit = event.target.querySelector('[type=submit]'); submit.disabled = true;
  try { await api('/api/demo', { ...Object.fromEntries(new FormData(event.target)), eventId: crypto.randomUUID() }); $('create').close(); await refresh(); }
  catch (error) { $('notice').textContent = error.message; }
  finally { submit.disabled = false; }
};
void refresh(); setInterval(refresh, 2000);
