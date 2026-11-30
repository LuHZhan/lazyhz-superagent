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
  if (task.status === 'uncertain' && task.pendingInputs > 0) {
    detail.append(node('p', `${task.pendingInputs} 条后续输入已保存，核对原回合后继续。`));
  }
  for (const message of task.messages) {
    const item = node('div', '', `message ${message.role}`);
    item.append(node('small', `${{ user: '你', assistant: 'SA', system: '系统' }[message.role]} · ${new Date(message.at).toLocaleString()}`), node('div', message.text));
    detail.append(item);
  }
  if (task.threadId) detail.append(node('p', `会话 ${task.threadId}`, 'thread'));
  const pausedQuestion = task.status === 'paused' && task.questionId;
  if (task.status === 'waiting' || pausedQuestion) {
    const form = node('form', '');
    const input = document.createElement('textarea'); input.required = true; input.maxLength = 12000; input.placeholder = pausedQuestion ? '答复将在任务恢复后送给 Worker…' : '补充材料，继续这张任务…'; input.setAttribute('aria-label', '回复 SA');
    const draft = `draft-${task.id}-${task.questionId ?? 'legacy'}`;
    input.value = sessionStorage.getItem(draft) ?? '';
    input.oninput = () => sessionStorage.setItem(draft, input.value);
    const actions = node('div', '', 'actions'); const submit = node('button', pausedQuestion ? '保存答复' : '发送并继续'); actions.append(submit); form.append(input, actions);
    form.onsubmit = async event => {
      event.preventDefault(); submit.disabled = true;
      try {
        const result = await api(`/api/tasks/${task.id}/reply`, { text: input.value, questionId: task.questionId });
        if (selected === task.id && result.taskId) selected = result.taskId;
        sessionStorage.removeItem(draft);
        snapshot = '';
        await refresh();
      }
      catch (error) { $('notice').textContent = error.message; submit.disabled = false; }
    };
    detail.append(form);
  }
  if (task.status === 'failed' && task.retryable) {
    const retry = node('button', '重新执行');
    retry.onclick = async () => {
      retry.disabled = true;
      try {
        const result = await api(`/api/tasks/${task.id}/retry`, {});
        if (selected === task.id && result.taskId) selected = result.taskId;
        await refresh();
      }
      catch (error) { $('notice').textContent = error.message; retry.disabled = false; }
    };
    detail.append(retry);
  }
  if (task.status === 'uncertain' && task.reconcilable) {
    const check = node('button', '核对原会话');
    const feedback = node('p', '');
    feedback.setAttribute('role', 'status');
    check.onclick = async () => {
      check.disabled = true;
      try {
        const outcome = await api(`/api/tasks/${task.id}/reconcile`, {});
        if (outcome.confirmed) await refresh();
        else feedback.textContent = '暂时没有可确认的结果，已保留待核对状态。';
      } catch (error) { feedback.textContent = error.message; }
      finally { check.disabled = false; }
    };
    detail.append(check, feedback);
  }
}
async function refresh() {
  try {
    const data = await api('/api/state');
    $('mode').textContent = { demo: '演示模式 · 模拟 Agent', live: 'DeepSeek Router · Codex Worker', codex: 'Node.js 原型 · Codex' }[data.mode] ?? data.mode;
    $('new-task').hidden = data.mode !== 'demo';
    const demoHint = data.runtime === 'python' ? '同一 BUG 下，以「另建任务：」开头可演示第二项任务。' : '演示模式使用本地模拟问答。';
    $('notice').textContent = data.sourceError || (data.mode === 'demo' ? demoHint : '首轮信道版本 · 本地问答');
    $('total').textContent = data.tasks.length;
    $('running').textContent = data.tasks.filter(t => t.status === 'running').length;
    $('waiting').textContent = data.tasks.filter(t => t.status === 'waiting').length;
    $('source').textContent = data.source;
    if (data.lastScan) $('scan').textContent = `最近成功扫描 ${new Date(data.lastScan).toLocaleString()}`;
    if (!data.tasks.some(t => t.id === selected)) {
      selected = data.tasks.find(t => t.mergedTaskIds?.includes(selected))?.id ?? data.tasks[0]?.id;
    }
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
  try {
    const result = await api('/api/demo', { ...Object.fromEntries(new FormData(event.target)), eventId: crypto.randomUUID() });
    if (result.taskId) selected = result.taskId;
    $('create').close(); await refresh();
  }
  catch (error) { $('notice').textContent = error.message; }
  finally { submit.disabled = false; }
};
void refresh(); setInterval(refresh, 2000);
