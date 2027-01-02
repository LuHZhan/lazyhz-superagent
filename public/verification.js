import {knowledgeEditor, knowledgeLabel, specLabel} from './verification-knowledge.js';
import {devicePreparation, evidenceView} from './verification-evidence.js';

export function withDefaultPlans(choices, selected) {
  const groups = new Map(selected.map(group => [group.repository_id, {...group}]));
  for (const repo of choices) {
    if (!repo.default_plan) continue;
    const group = groups.get(repo.id) || {repository_id:repo.id, supplement:''};
    groups.set(repo.id, {...group, plan_id:repo.default_plan});
  }
  return [...groups.values()];
}

export function planScope(choices, selected) {
  const rows = selected.map(group => {
    const repo = choices.find(r => r.id === group.repository_id);
    const plan = repo?.plans.find(p => p.id === group.plan_id);
    const problem = !repo ? '仓库未就绪或已取消授权，请重新选择' :
      repo.error || (plan ? plan.problem : '方案已停用或删除，请重新选择');
    return {id:group.repository_id, repo, plan, problem};
  });
  const skipped = choices.filter(repo => !rows.some(row => row.id === repo.id)).map(repo => repo.id);
  const count = rows.reduce((n, row) => n + (row.plan?.steps.length || 0), 0);
  return {rows, skipped, count, blocked:rows.some(row => row.problem)};
}

export function appendSuggestions(draft, suggestions) {
  const seen = new Map(draft.map((item,i)=>[item.description.trim(),i]));
  const merged = [...draft];
  for (const item of suggestions) {
    const description = item.description.trim();
    if (!description) continue;
    if (seen.has(description)) {
      const i = seen.get(description);
      if (!merged[i].guidance && item.guidance) merged[i] = {...merged[i],guidance:item.guidance};
      continue;
    }
    seen.set(description,merged.length);
    merged.push(item.guidance?{description,guidance:item.guidance}:{description});
  }
  return merged;
}

export function coverageSummary(criteria, attempts, current) {
  const covered = new Set(attempts.filter(a=>a.result==='pass').flatMap(a=>a.covered_ac));
  const missing = criteria.filter(c=>!covered.has(c.id)).map(c=>c.id);
  const passed = current?.result==='pass'?current.covered_ac.length:0;
  return {passed, missing, count:criteria.length-missing.length};
}

export function confirmPlanChange(current, selecting) {
  if (!current.steps.length || current.selections.length) return true;
  const action = selecting ? '切换到仓库方案' : '选择本次不测试';
  return confirm(action+'后，旧版独立计划的节点和配置将被替换，无法恢复。历史验证结果保留。确认继续？');
}

// 独立页和任务标签共用同一份界面。切换任务时销毁旧实例，切换标签时保留草稿。
export async function mountVerification(container, task, signal, configureRepo, target) {
  const response = await fetch('/verification', { signal });
  if (!response.ok) throw Error('无法读取测试页面');
  const page = new DOMParser().parseFromString(await response.text(), 'text/html');
  if (signal.aborted) return;
  const host = document.createElement('div');
  const root = host.attachShadow({ mode: 'open' });
  const content = document.createElement('div');
  content.className = 'embedded';
  content.append(...page.body.childNodes);
  root.append(page.querySelector('link[rel=stylesheet]'), content);
  container.replaceChildren(host);
  return startVerification(root, content, task, signal, configureRepo, target);
}

function startVerification(root, surface, initialTask, signal, configureRepo, initialTarget) {
  const $ = id => root.getElementById(id);
  const paths = {
    shield:'M12 2 3 6v6q1 6 9 10 8-4 9-10V6zM8 12l3 3 5-6',
    lock:'M6 10h12q2 0 2 2v7q0 2-2 2H6q-2 0-2-2v-7q0-2 2-2M7 10V7a5 5 0 0 1 10 0v3M12 14v3',
    pen:'M14 5l5 5M4 16 16 4q2-2 4 0t0 4L8 20l-5 1z',
    plus:'M12 5v14M5 12h14', trash:'M3 6h18M9 6V3h6v3M6 6l1 15h10l1-15M10 10v7M14 10v7',
    settings:'M3 6h4m4 0h10M3 18h10m4 0h4M9 4a2 2 0 1 1-.01 0M15 16a2 2 0 1 1-.01 0',
    grip:'M9 5v.5M15 5v.5M9 12v.5M15 12v.5M9 19v.5M15 19v.5',
    gauge:'M3 18a10 10 0 1 1 18 0M12 15l5-6M4 18h16',
    cube:'M5 7l7-4 7 4v10l-7 4-7-4zM5 7l7 4 7-4M12 11v10M8.5 5l7 4v5',
    puzzle:'M5 6h4V4a2.5 2.5 0 0 1 5 0v2h4v4h2a2.5 2.5 0 0 1 0 5h-2v4a2 2 0 0 1-2 2h-3v-2a2.5 2.5 0 0 0-5 0v2H5a2 2 0 0 1-2-2v-4h2a2.5 2.5 0 0 0 0-5H3V8a2 2 0 0 1 2-2Z',
    grid:'M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z',
    trace:'M5 3v18M5 7h7l4 5-4 5H5M16 12h5M5 5a2 2 0 1 0 .01 0M5 15a2 2 0 1 0 .01 0',
    flow:'M3 3h7v6H3zM14 15h7v6h-7zM10 6h7a3 3 0 0 1 0 6H7a3 3 0 0 0 0 6h7',
    map:'M9 3h6v6H9zM3 16h6v5H3zM15 16h6v5h-6zM12 9v3M6 16v-4h12v4',
    sidebar:'M5 4h14q2 0 2 2v12q0 2-2 2H5q-2 0-2-2V6q0-2 2-2M9 4v16',
    search:'M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0M15 15l6 6',
    monitor:'M3 4h18v13H3zM12 17v4M8 21h8', arrow:'M9 6l6 6-6 6',
    moon:'M20.5 14a9 9 0 0 1-10.5-11A9 9 0 1 0 20.5 14Z',
    sun:'M17 12a5 5 0 1 1-10 0 5 5 0 1 1 10 0M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1 1m12 12 1 1M5 19l1-1M18 6l1-1',
    repo:'M6 3h13v18H6a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2M4 19q0-2 2-2h13M9 3v7l2-2 2 2V3',
    branch:'M6 3v12M6 15a3 3 0 1 0 .01 0M18 3a3 3 0 1 0 .01 0M18 9q0 9-9 9',
    commit:'M17 12a5 5 0 1 0-10 0 5 5 0 1 0 10 0M2 12h5m10 0h5',
    reset:'M3 10a9 9 0 1 1 1 7M3 4v6h6',pause:'M8 5v14M16 5v14',play:'M6 4l13 8-13 8z',
    clock:'M12 2a10 10 0 1 0 .01 0M12 6v6l4 2',
    expand:'M4 9V4h5m6 0h5v5m0 6v5h-5m-6 0H4v-5',shrink:'M9 4v5H4m11-5v5h5M9 20v-5H4m11 5v-5h5',
    code:'M7 7l-5 5 5 5M17 7l5 5-5 5M14.5 4l-5 16',
    layers:'M12 3l10 5-10 5L2 8zM2 12l10 5 10-5M2 16l10 5 10-5',
    phone:'M8 2h8a3 3 0 0 1 3 3v14a3 3 0 0 1-3 3H8a3 3 0 0 1-3-3V5a3 3 0 0 1 3-3M10 5h4m-3 14h2',
    scan:'M3 8V4h4m10 0h4v4m0 8v4h-4M7 20H3v-4M2 12s4-5 10-5 10 5 10 5-4 5-10 5-10-5-10-5M14 12a2 2 0 1 0-4 0 2 2 0 0 0 4 0',
    user:'M10 3a4 4 0 1 0 .01 0M3 21v-2a6 5 0 0 1 6-5h2M14 17l2.5 2.5L22 14',
    locate:'M20 12a8 8 0 1 1-16 0 8 8 0 1 1 16 0M12 2v4m0 12v4M2 12h4m12 0h4M14 12a2 2 0 1 0-4 0 2 2 0 1 0 4 0',
    list:'M4 6l2 2 3-4m3 2h9M4 13l2 2 3-4m3 2h9M4 20h4m4 0h9',
    pass:'M12 2a10 10 0 1 0 .01 0M7.5 12l3 3 6-6',idle:'M12 3a9 9 0 1 0 .01 0',
    run:'M12 3a9 9 0 1 1-9 9',fail:'M12 2a10 10 0 1 0 .01 0M9 9l6 6m0-6-6 6',
    close:'M6 6l12 12M18 6 6 18',info:'M12 2a10 10 0 1 0 .01 0M12 11v6m0-10v.2',
    file:'M5 2h9l5 5v15H5zM14 2v6h5M9 13h6m-6 4h6',
    spark:'M12 3l1.9 5.1L19 10l-5.1 1.9L12 17l-1.9-5.1L5 10l5.1-1.9zM19 15l.9 2.1L22 18l-2.1.9L19 21l-.9-2.1L16 18l2.1-.9z',
    stop:'M6 6h12v12H6z',
  };
  function icon(name) {
    const mapped=name==='wait'?'clock':name==='draft'?'pen':name==='cancel'?'stop':name;
    return `<svg aria-hidden="true" viewBox="0 0 24 24" class="${name==='run'?'spin':''}"><path d="${paths[mapped] || paths.idle}"/></svg>`;
  }
  root.querySelectorAll('[data-icon]').forEach(el => el.innerHTML=icon(el.dataset.icon));
  const pad=n=>String(Math.floor(n)).padStart(2,'0');
  const clock=sec=>pad(sec/60)+':'+pad(sec%60);
  const dot='<b class="dot"></b>';
  const escapeText=str=>str.replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;');

  function badge(id,s,label=labels[s]) {
    $(id).className='badge '+s;
    $(id).innerHTML=dot+label;
  }
  const roleNames={code:'编码测试',real:'VaC 测试',custom:'自定义 Agent',human:'人工验收'};
  function roleTag(kind) {
    const custom=kind==='custom';
    const label=custom?'自定义节点':'内置节点';
    const lock=kind==='code'?'<i role="img" aria-label="必选，固定首位" title="必选，固定首位">'+icon('lock')+'</i>':'';
    return `<span class="role-tag ${custom?'custom':''}"><i role="img" aria-label="${label}" title="${label}">${icon(custom?'puzzle':'cube')}</i>${lock}</span>`;
  }
  function buildTrack() {
    const layout=JSON.stringify(stages.map(({id,name,role,repository_id})=>[id,name,role,repository_id]));
    if($('track').dataset.layout===layout) return;
    $('track').dataset.layout=layout;
    $('track').style.setProperty('--count',stages.length);
    $('track').innerHTML=stages.map((step,i)=>`
      ${i?`<div class="edge"><b></b><b></b>
        <button class="insert" data-insert="${i}" title="在这里添加节点" aria-label="在第 ${i} 个节点后添加"><i>${icon('plus')}</i></button></div>`:''}
      <button class="node" data-index="${i}" draggable="${i!==0}">
        ${step.repository_id?`<span class="node-repo">${escapeText(step.repository_id)}</span>`:''}
        ${roleTag(step.kind)}
        ${step.role==='real_test'?`<span class="vac-mark">${step.sandbox?'Python':'VaC'}</span>`:''}
        ${i?`<i class="grip">${icon('grip')}</i>`:''}
        <span class="number">${pad(i+1)}</span><span class="state"></span>
        <span class="glyph">${icon(step.icon)}</span><strong>${escapeText(step.name)}</strong>
        <small></small><span class="fill" hidden><b></b></span>
      </button>`).join('');
  }
  const nodes=()=>[...root.querySelectorAll('.node')];
  function reveal(i) {
    if(!nodes()[i]) return;
    const el=nodes()[i], canvas=$('canvas');
    const offset=el.getBoundingClientRect().left-canvas.getBoundingClientRect().left;
    if(offset<10 || offset+el.offsetWidth>canvas.clientWidth-10) {
      canvas.scrollLeft+=offset+(el.offsetWidth-canvas.clientWidth)/2;
    }
  }
  function animateHandoff(i) {
    if(!i || matchMedia('(prefers-reduced-motion: reduce)').matches) return;
    const row=nodes(), target=row[i];
    const distance=target.offsetLeft-row[i-1].offsetLeft;
    // Move the highlight, leaving both node buttons and their hit areas in place.
    const halo=document.createElement('span');
    halo.className='handoff';
    target.append(halo);
    const motion=halo.animate([
      {transform:`translateX(-${distance}px) scale(.96)`,opacity:0},
      {transform:`translateX(-${distance*.5}px) scale(.7,.05)`,opacity:1,offset:.43},
      {transform:'translateX(0) scale(1)',opacity:.85,offset:.8},
      {transform:'scale(1.08)',opacity:0}
    ],{duration:900,easing:'ease-in-out'});
    motion.onfinish=()=>halo.remove();
  }
  function setTab(next) {
    tab=next;
    root.querySelectorAll('[data-tab]').forEach(b=>b.setAttribute('aria-pressed',b.dataset.tab===tab));
    renderDetails();
  }
  function closeMenu() {
    surface.classList.remove('show');
    $('scrim').hidden=true;
  }
  function expand(value) {
    surface.classList.toggle('expanded',value);
    // 全屏时页面顶部工具栏被遮挡，沿用同一个添加入口。
    (value ? $('expand') : $('toggle')).before($('add'));
    $('expand').innerHTML=icon(value?'shrink':'expand');
    $('expand').title=value?'退出展开':'展开流程';
    $('expand').setAttribute('aria-label',$('expand').title);
    reveal(selected);
  }
  $('query').oninput=renderTasks;
  $('tasks').onclick=e=>{
    const el=e.target.closest('[data-task]');
    if(el) switchTask(Number(el.dataset.task));
  };
  let revealTimer;
  $('track').onclick=e=>{
    clearTimeout(revealTimer);
    const insert=e.target.closest('[data-insert]');
    if(insert) return openEditor(Number(insert.dataset.insert),true);
    const el=e.target.closest('.node');
    if(!el) return;
    selectNode(Number(el.dataset.index),false,false);
    setTab(stages[selected].role==='real_test' && attempt(selected)?'vac':'info');
    if(surface.classList.contains('expanded')) return openEditor(selected);
    // Show details immediately, but keep the card under the pointer for the second click.
    const scrollToInfo=()=>{
      if(!el.isConnected || nodes()[selected]!==el || !['info','vac'].includes(tab) || dragging || $('editor').open) return;
      reveal(selected);
      $('content').scrollIntoView({block:'nearest'});
    };
    if(e.detail===0) scrollToInfo();
    else revealTimer=setTimeout(scrollToInfo,450);
  };
  $('track').ondblclick=e=>{
    const el=e.target.closest('.node');
    if(!el || $('editor').open) return;
    clearTimeout(revealTimer);
    openEditor(Number(el.dataset.index));
  };
  $('theme').onclick=()=>{
    const dark=document.documentElement.classList.toggle('dark');
    $('theme').innerHTML=icon(dark?'sun':'moon');
  };
  $('menu').onclick=()=>{
    if(innerWidth>1050) surface.classList.toggle('collapsed');
    else {
      surface.classList.add('show');
      $('scrim').hidden=false;
    }
    reveal(selected);
  };
  $('scrim').onclick=$('closeMenu').onclick=closeMenu;
  $('expand').onclick=()=>expand(!surface.classList.contains('expanded'));
  root.addEventListener('keydown',e=>{
    if(e.key==='Escape' && !root.querySelector('dialog[open]')) {closeMenu();expand(false);}
  },{signal});
  window.addEventListener('resize',()=>{closeMenu();reveal(selected);},{signal});
  // Editing a task never mutates the shared template or any other task's plan.
  let editing=null, noticeTimer, dragging=null;
  function notify(message) {
    clearTimeout(noticeTimer);
    $('notice').textContent=message;
    $('notice').hidden=false;
    noticeTimer=setTimeout(()=>$('notice').hidden=true,3400);
  }
  function clearDrag() {
    nodes().forEach(el=>el.classList.remove('dragging','drop-left','drop-right'));
    dragging=null;
  }
  const track=$('track');
  track.ondragstart=e=>{
    const node=e.target.closest('.node');
    if(fixedNodes() || !node || node.dataset.index==='0') return e.preventDefault();
    dragging={from:Number(node.dataset.index)};
    e.dataTransfer.setData('text/plain',node.dataset.index);
    e.dataTransfer.effectAllowed='move';
    node.classList.add('dragging');
  };
  track.ondragover=e=>{
    if(!dragging) return;
    e.preventDefault();
    e.dataTransfer.dropEffect='move';
    const canvas=$('canvas'), bounds=canvas.getBoundingClientRect();
    if(e.clientX<bounds.left+38) canvas.scrollLeft-=20;
    if(e.clientX>bounds.right-38) canvas.scrollLeft+=20;
    const row=nodes();
    row.forEach(el=>el.classList.remove('drop-left','drop-right'));
    const dest=row.findIndex((el,i)=>{
      const rect=el.getBoundingClientRect();
      const threshold=i<dragging.from ? 0.65 : 0.35;
      return i>0 && e.clientX<rect.left+rect.width*threshold;
    });
    const gap=dest<0?row.length:dest;
    dragging.to=gap>dragging.from?gap-1:gap;
    if(dragging.to===dragging.from) return;
    if(dest<0) row.at(-1).classList.add('drop-right');
    else row[dest].classList.add('drop-left');
  };
  track.ondragend=clearDrag;
  track.ondrop=e=>{
    if(!dragging) return;
    e.preventDefault();
    const {from,to}=dragging;
    clearDrag();
    if(!to || from===to) return;
    const next=stages.slice();
    next.splice(to,0,...next.splice(from,1));
    commitPlan(next,to);
  };

  const labels = {pass:'已通过',verified:'验证完成',fail:'未通过',failed:'验证失败',idle:'待执行',
    running:'执行中',waiting_device:'等待设备',waiting_human:'等待验收',pending:'排队中',failed_execution:'执行异常',
    inconclusive:'待定',blocked_uncovered:'存在未覆盖项',cancelled:'已中止',invalidated:'已失效',draft:'待确认清单',ready:'待启动',unconfigured:'待配置'};
  const shade = code=>({running:'run',verified:'pass',failed:'fail',blocked_uncovered:'wait',
    waiting_device:'wait',waiting_human:'wait',failed_execution:'fail',inconclusive:'wait',unconfigured:'wait',cancelled:'cancel',invalidated:'idle'})[code] || code;
  const kinds={coding_test:'code',real_test:'real',custom:'custom',human:'human'};
  const glyphs={code:'cube',real:'phone',custom:'puzzle',human:'user'};
  let tasks=[], skills=[], current=0, selected=0, stages=[], follow=true, tab='info', data, draft, busy=false;
  let historyId='', generation=0, lastMarkup;
  let manualAttempt, focusedCheck;
  const manualIds=new Set();
  const task=()=>tasks[current];
  const path=()=>'/api/tasks/'+encodeURIComponent(task().id)+'/';
  const evidence=evidenceView({$, escapeText, icon, labels, shade, path});
  for(const id of ['content','checks']){
    $(id).addEventListener('click',event=>{
      const filter=event.target.closest('[data-criterion],[data-all-checks]');
      if(filter){
        focusedCheck=filter.dataset.criterion?{attempt:attempt(selected).id,id:filter.dataset.criterion}:null;
        if(follow) selectNode(selected,false,false);
        setTab('vac');
        renderCriteria();
        $('content').scrollTop=0;
        $('content').scrollIntoView({block:'nearest'});
        return;
      }
      const link=event.target.closest('a[data-preview]');
      if(link && !event.ctrlKey && !event.metaKey && !event.shiftKey && !event.altKey){
        event.preventDefault();
        const file=run()?.artifacts.find(f=>f.id===link.dataset.preview);
        if(!file) return notify('验证记录已更新，请重新选择产物');
        if(follow) selectNode(selected,false,false);
        return evidence.preview(file);
      }
      const button=event.target.closest('[data-call]');
      if(button){
        if(follow) selectNode(selected,false,false);
        evidence.open(button.dataset.call,button.dataset.part);
      }
    });
  }
  const readOnly=()=>!data || data.locked || !!historyId || busy;
  const run=()=>data?.run && (historyId || !data.run.stale || data.locked) ? data.run : null;
  const fixedNodes=()=>readOnly() || !!stages[0]?.repository_id || !stages.length;
  const pendingPlans=()=>planScope(data.choices,historyId || data.locked?[]:data.selections);
  const attempt=i=>run()?.attempts.findLast(a=>a.step_index===i);
  const active=()=>run()?.attempts.at(-1)?.step_index ?? 0;
  const needsRepo=step=>!step.repository_id && (step.role==='real_test' ||
    step.role==='custom' && (step.tools?.length || skills.find(s=>s.id===step.skill)?.requires_device));
  const state=i=>run()?.waitingDevice && active()===i?'waiting_device':
    attempt(i)?.result || attempt(i)?.status || (stages[i] && (stages[i].problem || needsRepo(stages[i]))?'unconfigured':'idle');
  const pretty=x=>escapeText(JSON.stringify(x,null,2));
  async function api(url, body){
    const res=await fetch(url,body===undefined?{signal}:{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
    const result=await res.json();
    if(!res.ok) throw Error(result.error || '工作台请求失败');
    return result;
  }
  function renderTasks(){
    const q=$('query').value.trim().toLowerCase();
    $('tasks').innerHTML=tasks.map((t,i)=>('#'+t.issue+t.title).toLowerCase().includes(q)
      ?`<button class="task" data-task="${i}" aria-pressed="${i===current}">${escapeText(t.title)}
        <small><code>#${escapeText(String(t.issue))}</code><span>${t.verificationActive?'验证中':t.status==='completed'?'本轮完成':'任务处理中'}</span></small></button>`:'').join('');
    $('count').textContent=$('tasks').childElementCount;
  }
  function updateTask(item){
    tasks[current]=item;
    $('title').textContent=item.title; $('ref').textContent='#'+item.issue;
    $('repos').textContent=item.repositories.map(r=>r.repoId).join(' / ') || '未交接仓库';
    $('branch').textContent=[...new Set(item.repositories.map(r=>r.branch).filter(Boolean))].join(' / ') || '—';
  }
  async function switchTask(index,target){
    if(busy) return;
    current=index; historyId=''; follow=true; selected=0; draft=null; data=null;
    if(!initialTask) history.replaceState(null,'','?task='+encodeURIComponent(task().id));
    $('reason').value=''; $('draftNewInput').value=''; $('trace').href='/trace?task='+encodeURIComponent(task().id);
    updateTask(task());
    closeMenu(); renderTasks(); setTab('info');
    await load(true,target);
  }
  async function load(force=false,target){
    const key=++generation;
    try{
      const url=path()+'verification';
      const requested=target?.runId;
      const lookup=target ? (requested!==task().verification?.id ? requested : '') : historyId;
      let next=await api(url+(lookup?'?run='+encodeURIComponent(lookup):''));
      if(key!==generation || busy) return;
      // Trace 可以指向旧轮次。只读打开对应记录，不能把同名节点定位到最新一轮。
      const historical=requested && (lookup || next.run?.id!==requested || (next.run.stale && !next.locked));
      if(historical && !lookup) next=await api(url+'?run='+encodeURIComponent(requested));
      if(key!==generation || busy) return;
      const before=active(), last=data?.run?.id;
      if(!force && JSON.stringify(data)===JSON.stringify(next)) return;
      if(target) {
        historyId=historical?target.runId:'';
        const match=next.run?.attempts.find(a=>a.id===target.attemptId);
        focusedCheck=match?.role==='real_test' && next.run.criteria.some(c=>c.id===target.criterionId)
          ? {attempt:match.id,id:target.criterionId} : null;
        follow=!match;
        if(match) selected=match.step_index;
      }
      data=next;
      if(!historyId && !data.confirmed && !draft && !data.locked) draft=structuredClone(data.criteria);
      render();
      if(target) {
        setTab(stages[selected]?.role==='real_test' && attempt(selected)?'vac':'info');
        if(!follow) {
          $('content').scrollTop=0;
          $('nodePanel').scrollIntoView({block:'nearest'});
        }
      }
      if(last && last===run()?.id && active()===before+1) animateHandoff(active());
    }catch(e){notify(e.message);}
  }
  async function act(action,body,after){
    if(busy || historyId || !data) return;
    generation++; busy=true;
    try{
      const updated=await api(path()+action,body);
      if(updated.taskId) data=updated;
      if(after) await after(updated);
    }catch(e){notify(e.message);}
    finally{busy=false;render();}
  }
  const knowledge = knowledgeEditor($, async (body,domainsOnly=false)=>{
    $('openKnowledge').disabled=true;
    $('openKnowledge').textContent='正在构建…';
    try {
      if(domainsOnly) {
        await act('verification/ontology/domains',body,updated=>{
          const versions=updated.knowledge.domainVersions;
          notify('公共领域已就绪 · '+body.domains.map(name=>name+' v'+versions[name]).join('、'));
        });
        return;
      }
      await act('verification/ontology',body,updated=>{
        const value=updated.knowledge.repositories[body.repository_id];
        notify(body.repository_id+' 项目知识已发布 · '+knowledgeLabel(value));
      });
    } finally {
      $('openKnowledge').disabled=false;
      $('openKnowledge').textContent='项目知识';
    }
  });
  $('openKnowledge').onclick=()=>{
    if(!readOnly()) knowledge.openKnowledge(data.knowledge);
  };
  const specSteps=()=>data.steps.filter(s=>s.ontology && s.repository_id);
  const specText=item=>item.vac?'<span class="vac-spec-text">'+escapeText(specLabel(item.vac))+'</span>':'';
  function configButton(repo,planId='',hasChanges){
    const button=document.createElement('button');
    button.type='button';
    button.className='btn configure-repo';
    if(!repo.error && !repo.plans.length && data.choices.length===1) button.classList.add('primary');
    button.textContent=repo.error?'查看配置':repo.plans.length?'管理方案':'前往仓库配置';
    button.onclick=()=>{
      const taskId=task().id, project=data.project;
      if(!configureRepo){
        const params=new URLSearchParams({configureTests:taskId,project,repository:repo.id,configurePlan:planId});
        window.open('/?'+params,'_blank','noopener');
        return;
      }
      if(hasChanges?.() && !confirm('前往仓库配置会丢弃尚未保存的方案选择和补充说明，确认继续？')) return;
      if($('planPicker').open) $('planPicker').close();
      configureRepo({taskId,project,repoId:repo.id,planId});
    };
    return button;
  }
  function planAvailability(repo) {
    if(repo.error) return repo.error;
    if(!repo.plans.length) return '暂无可用方案';
    const pending=repo.plans.filter(p=>p.problem).length;
    return (repo.plans.length-pending)+' 个可用方案'+(pending?' · '+pending+' 个待配置':'');
  }
  function queueNotice(devices) {
    return '设备 '+devices.join('、')+' 当前占用中。执行到需要设备的节点时将自动排队。';
  }
  function renderPlanIntro(){
    const choices=data.choices;
    const available=choices.some(repo=>repo.plans.length);
    const skipped=data.planRevision>0;
    const invalid=choices.some(repo=>repo.error);
    const heading=skipped?'本次不测试':!choices.length?'等待仓库就绪':available?'选择仓库测试方案':
      invalid?'测试方案读取失败':'暂无测试方案';
    $('planHeading').textContent=heading;
    $('planHint').textContent=skipped?'本次未启动验证。之后仍可选择仓库方案。':
      !choices.length?'仓库授权并准备就绪后，可在这里选择测试方案。':
      available?'每个仓库最多选择一套方案。选择后仍需确认验收清单才能启动测试。':
      invalid?'请先核对下方仓库的方案配置。':'前往仓库新建或启用测试方案，再应用到当前任务。同一仓库的其他任务也能复用。';
    $('planRepos').replaceChildren();
    for(const repo of choices){
      const row=document.createElement('div');
      const name=document.createElement('code'), note=document.createElement('span');
      name.textContent=repo.id;
      note.className='sub';
      note.textContent=planAvailability(repo);
      row.append(name,note);
      row.append(configButton(repo));
      $('planRepos').append(row);
    }
    $('pickPlan').hidden=!available;
    $('skipPlan').hidden=skipped || !choices.length;
    const status=!choices.length?'待交接':available?'待选择方案':invalid?'配置异常':'待配置';
    badge('status',skipped?'idle':'wait',skipped?'未测试':status);
  }
  function choosePlans() {
    if(readOnly()) return;
    const revision=data.planRevision;
    const choices=data.choices;
    let picked=structuredClone(data.selections);
    const saved=JSON.stringify(picked);
    const hasChanges=()=>JSON.stringify(picked)!==saved;
    const notes=new Map(picked.map(g=>[g.repository_id,g.supplement]));
    const draw=()=>{
      const {rows,skipped,count,blocked}=planScope(choices,picked);
      $('planRows').replaceChildren();
      $('planCount').textContent=picked.length?'已选 '+picked.length+' / '+choices.length+' 个仓库 · '+count+' 个测试节点':'本次不测试';
      $('savePlans').disabled=rows.some(row=>!row.plan);
      $('savePlans').textContent=blocked?'保存草稿':'保存选择';
      for(const id of [...rows.map(row=>row.id),...skipped]){
        const repo=choices.find(c=>c.id===id);
        const options=repo?.plans ?? [];
        const index=picked.findIndex(g=>g.repository_id===id);
        const group=picked[index], chosen=rows[index]?.plan;
        const row=document.createElement('section');
        row.className='repo-choice';
        row.innerHTML=`<div><label><input type="checkbox">${escapeText(id)}</label>
          <button class="btn" aria-label="上移">↑</button><button class="btn" aria-label="下移">↓</button>
          </div><div class="plan-options" role="radiogroup" aria-label="${escapeText(id)} 测试方案"></div>
          <p class="sub"></p><textarea aria-label="${escapeText(id)} 本次调整" maxlength="12000"
          placeholder="本次调整，仅补充本仓库的验证说明"></textarea>`;
        const input=row.querySelector('input'), radios=row.querySelector('.plan-options');
        const note=row.querySelector('textarea'), [up,down]=row.querySelectorAll('button');
        input.checked=!!group;
        input.disabled=!group && !options.length;
        const selectPlan=planId=>{
          if(group) group.plan_id=planId;
          else picked.push({repository_id:id,plan_id:planId,supplement:notes.get(id)||''});
          draw();
        };
        input.onchange=()=>{
          if(!group) return selectPlan(repo.default_plan||options[0].id);
          picked.splice(index,1);
          draw();
        };
        note.hidden=up.hidden=down.hidden=!group;
        for(const option of options){
          const label=document.createElement('label'), radio=document.createElement('input');
          radio.type='radio'; radio.name='plan-'+id; radio.value=option.id;
          radio.checked=chosen===option;
          radio.onchange=()=>selectPlan(option.id);
          label.append(radio,option.name+(repo.default_plan===option.id?' · 默认':''));
          if(option.problem){
            const tag=document.createElement('span');
            tag.className='plan-warning'; tag.textContent='待配置'; tag.title=option.problem;
            label.append(tag);
          }
          radios.append(label);
        }
        if(group){
          note.value=group.supplement;
          note.oninput=()=>{group.supplement=note.value;notes.set(id,note.value);};
          up.disabled=index===0; down.disabled=index===picked.length-1;
          const move=offset=>{picked.splice(index,1);picked.splice(index+offset,0,group);draw();};
          up.onclick=()=>move(-1);down.onclick=()=>move(1);
        }
        row.querySelector('p').textContent=group?(chosen?.steps.map((name,i)=>name+(chosen.sandboxSteps?.includes(i)?' (Python)':chosen.vacSteps.includes(i) && !name.includes('VaC')?' (VaC)':'')).join(' → ')||''):
          '本次未测试此仓库 · '+planAvailability(repo);
        const warning=rows[index]?.problem || (chosen?.busyDevices.length?queueNotice(chosen.busyDevices):'');
        if(warning){
          const hint=document.createElement('p');
          hint.textContent=warning; hint.className='plan-warning'; note.before(hint);
        }
        if(repo) row.firstElementChild.append(configButton(repo,chosen?.id,hasChanges));
        $('planRows').append(row);
      }
      if(skipped.length){
        const hint=document.createElement('p');
        hint.className='sub'; hint.textContent='未测试仓库 · '+skipped.join('、');
        $('planRows').append(hint);
      }
    };
    $('useDefaults').disabled=!choices.some(c=>c.default_plan);
    $('useDefaults').onclick=()=>{
      picked=withDefaultPlans(choices,picked);
      for(const group of picked) group.supplement=notes.get(group.repository_id)||'';
      draw();
    };
    $('savePlans').onclick=()=>{
      if(!confirmPlanChange(data,picked.length>0)) return;
      if(!picked.length && (!data.steps.length || data.selections.length) && !confirmSkip()) return;
      $('planPicker').close();
      act('verification/plan',{selections:picked,revision},()=>{selected=0;follow=true;});
    };
    draw(); $('planPicker').showModal();
  }
  $('choosePlans').onclick=choosePlans;
  $('pickPlan').onclick=choosePlans;
  function confirmSkip(){
    return confirm('确认本次不测试？之后仍可选择仓库方案。');
  }
  $('skipPlan').onclick=()=>{
    if(confirmSkip()) act('verification/plan',{selections:[],revision:data.planRevision});
  };
  $('cancelPlans').onclick=()=>$('planPicker').close();
  $('cancelStart').onclick=()=>$('startReview').close();
  $('closeView').onclick=()=>$('nodeView').close();
  $('nodeView').onclose=()=>$('nodeViewContent').replaceChildren();

  async function startRun(){
    const versions={revision:data.revision,planRevision:data.planRevision};
    const previous=run();
    if(previous?.status==='inconclusive'){
      const note=prompt('补充待定项的依据或说明。确认后将从编码测试重新验证。');
      if(note===null) return;
      if(!note.trim()) return notify('请填写补充说明');
      versions.clarifyRunId=previous.id;
      versions.clarification=note.trim();
    }
    if(!data.selections.length) return act('verification/start',versions);
    const id=task().id;
    try{
      const preview=await api(path()+'verification/preview');
      if(id!==task().id || preview.planRevision!==versions.planRevision || data.revision!==versions.revision)
        throw Error('任务或计划已变化，请刷新后重试');
      for(const step of specSteps()){
        if(!preview.knowledgeVersions?.[step.repository_id]) throw Error('请先在「项目知识」中初始化 '+step.repository_id);
        if(!data.criteria.some(c=>c.vac?.step_id===step.id)) throw Error('请编辑验收清单，为 '+step.name+' 添加 VaC 规格');
      }
      const sections=data.selections.map(({repository_id:key,supplement},i)=>{
        const steps=data.steps.filter(s=>s.repository_id===key);
        return `<section class="repo-choice"><strong>${i+1}. ${escapeText(key)} · ${escapeText(steps[0].plan_name)}</strong>
          <p><code>${escapeText(preview.commits[key])}</code></p>
          ${preview.knowledgeVersions?.[key]?'<p>项目知识 · v'+escapeText(String(preview.knowledgeVersions[key]))+'</p>':''}
          <p>${steps.map(s=>escapeText(s.name)+(s.sandbox?' (Python)':s.role==='real_test' && !s.name.includes('VaC')?' (VaC)':'')).join(' → ')}</p>
          ${steps.filter(s=>s.sandbox).map(s=>`<p class="sub">Python 沙箱 · ${escapeText(s.environment)} · 试跑也会操作 ${escapeText(s.device)} · 授权 ${escapeText(s.device_actions.join('、'))}</p>`).join('')}
          ${supplement?'<p class="sub plan-note">本次补充 · '+escapeText(supplement)+'</p>':''}</section>`;
      });
      if(preview.skipped.length) sections.push('<p class="sub">未测试仓库 · '+escapeText(preview.skipped.join('、'))+'</p>');
      if(preview.busyDevices.length) sections.push('<p class="plan-warning">'+escapeText(queueNotice(preview.busyDevices))+'</p>');
      if(data.selections.length+preview.skipped.length>1){
        sections.push('<p class="sub">各仓库共用下方清单。只测试部分仓库时，仍需覆盖全部验收项。</p>');
      }
      sections.push('<strong>固定验收条件</strong>'+data.criteria.map(c=>'<p>'+escapeText(c.id+' · '+c.description)+specText(c)+'</p>').join(''));
      $('reviewRows').innerHTML=sections.join('');
      $('confirmStart').onclick=()=>{
        $('startReview').close();
        if(id===task().id) act('verification/start',{...versions,commits:preview.commits,knowledgeVersions:preview.knowledgeVersions});
      };
      $('startReview').showModal();
    }catch(e){ notify(e.message); }
  }
  function render(){
    const r=run();
    stages=(r?r.steps:data.steps).map(step=>({...step,kind:kinds[step.role],icon:glyphs[kinds[step.role]]}));
    const target=follow?active():selected;
    const index=Math.max(0,Math.min(target,stages.length-1));
    const groups=stages.filter(s=>s.repository_id && s.role==='coding_test');
    const legacyDevice=!historyId && stages.some(needsRepo);
    $('openKnowledge').hidden=!!historyId || data.locked || !Object.keys(data.knowledge?.repositories || {}).length;
    $('choosePlans').hidden=readOnly() || !stages.length || (!data.choices.length && !data.selections.length);
    $('choosePlans').classList.toggle('primary',legacyDevice);
    $('choosePlans').textContent=groups.length?'重新选择方案':'选择测试方案';
    $('groupSummary').hidden=!groups.length;
    $('groupSummary').innerHTML=groups.map((g,i)=>`<span>${i+1} · ${escapeText(g.repository_id)} / ${escapeText(g.plan_name)}</span>`).join('');
    const skipped=r?.skipped ?? data.choices.filter(repo=>!groups.some(g=>g.repository_id===repo.id)).map(repo=>repo.id);
    if(groups.length && skipped.length) $('groupSummary').innerHTML+='<span>未测试 · '+escapeText(skipped.join('、'))+'</span>';
    const scope=pendingPlans();
    const notices=$('planNotices');
    notices.replaceChildren();
    if(!historyId && !data.locked){
      for(const step of specSteps()){
        const entry=data.knowledge?.repositories[step.repository_id];
        if(!entry?.error && entry?.version && (draft||data.criteria).some(c=>c.vac?.step_id===step.id)) continue;
        const row=document.createElement('div');
        row.textContent=step.name+' · '+(entry?.error || (entry?.version
          ?'请在验收清单中设置 VaC 规格':'请先在「项目知识」中初始化 '+step.repository_id));
        notices.append(row);
      }
    }
    for(const {id,repo,plan,problem} of scope.rows){
      if(!problem && !plan?.busyDevices.length) continue;
      if(!r && plan?.problemNode){
        const node=stages.find(s=>s.repository_id===id && s.node_id===plan.problemNode);
        if(node) node.problem=problem;
      }
      const row=document.createElement('div');
      row.textContent=id+' · '+(problem?'待配置 · '+problem:queueNotice(plan.busyDevices));
      if(problem && repo) row.append(configButton(repo,plan?.id));
      notices.append(row);
    }
    notices.hidden=!notices.childElementCount;
    const code=r?.waitingDevice?'waiting_device':historyId && r.stale?'invalidated':r?.status==='running' && state(active())==='waiting_human'?'waiting_human':
        r?.status || (data.run?.stale?'invalidated':data.confirmed?'ready':'draft');
    if(scope.blocked && !r) badge('status','wait','待配置');
    else if(legacyDevice && !r) badge('status','wait','待选仓库方案');
    else if(stages.length) badge('status',shade(code),labels[code]);
    $('commit').textContent=r?Object.values(r.commits).map(s=>s.slice(0,10)).join(' / '):
      task().status==='completed'?'启动前核对版本':'待交接';
    $('commit').title=r?JSON.stringify(r.commits):'';
    $('steps').textContent=(r?.attempts.filter(a=>a.result==='pass').length||0)+' / '+stages.length+' 已通过';
    $('history').replaceChildren(new Option('当前计划',''),...data.history.map((h,i)=>
      new Option('第 '+(data.history.length-i)+' 次 · '+labels[h.status],h.id)));
    $('history').value=historyId; $('history').hidden=!data.history.length;
    $('abortRun').hidden=!!historyId || !data.locked;
    const clarify=code==='inconclusive';
    $('toggle').hidden=!!historyId || (data.locked && !clarify) || !stages.length || legacyDevice;
    $('toggle').disabled=busy || (scope.blocked && !draft);
    $('toggle').textContent=clarify?'补充说明并重新验证':draft?'去确认清单':data.history.length?'重新验证':'开始验证';
    $('activity').textContent=r?.error || (historyId?'历史验证记录 · '+labels[r.status]:
      data.locked?stages[active()].name+' · '+labels[state(active())]:
      code==='verified'?'固定验收项已全部覆盖，尚未推送或创建 MR。':'仅验证任务分支已提交的改动。执行期间暂停此任务的编码。');
    const live=stages[active()];
    if(legacyDevice && !data.locked){
      $('activity').textContent=data.choices.length
        ?'VaC 测试和设备观察需要仓库方案。请点「选择测试方案」，或移除设备节点后运行旧计划。'
        :'VaC 测试和设备观察需要仓库方案。请等待仓库就绪，或从旧计划移除设备节点。';
    }else if(legacyDevice && clarify){
      $('activity').textContent='VaC 测试和设备观察需要仓库方案。请先中止本次验证，再选择测试方案。历史证据会保留。';
    }else if(!historyId && code==='failed'){
      const reason=r.error || attempt(active())?.output?.description || '未通过验收';
      $('activity').textContent=live.name+' · '+reason+'。重新验证将从编码测试开始。';
    }else if(!historyId && clarify){
      $('activity').textContent=live.name+' · 补充说明后将从编码测试重新验证。';
    }
    if(code==='running' && live?.device && state(active())==='running'){
      const preparation=devicePreparation(live,attempt(active()),r);
      $('activity').textContent=preparation.ready?'设备已加载受测版本 · '+live.name:preparation.text;
    }
    $('activity').classList.toggle('running',code==='running' && state(active())==='running');
    $('add').hidden=!!groups.length || !stages.length;
    $('edit').hidden=!stages.length;
    $('edit').textContent=fixedNodes()?'查看配置':'编辑配置';
    $('edit').disabled=busy;
    $('add').disabled=fixedNodes();
    $('diagram').hidden=$('nodePanel').hidden=!stages.length;
    $('planIntro').hidden=!!stages.length;
    if(!stages.length) renderPlanIntro();
    buildTrack();
    for(const el of root.querySelectorAll('[data-insert]')) el.hidden=fixedNodes();
    nodes().forEach((el,i)=>{
      const status=state(i), s=shade(status);
      el.draggable=i!==0 && !fixedNodes();
      el.className='node '+s;
      el.title=stages[i].name+' · '+roleNames[stages[i].kind]+(fixedNodes()?' · 双击查看配置':' · 双击编辑配置');
      const indicator=el.querySelector('.state');
      if(indicator.dataset.shade!==s){
        indicator.dataset.shade=s;
        indicator.innerHTML=icon(s);
      }
      el.querySelector('.fill').hidden=s!=='run' && s!=='pass';
      el.querySelector('small').innerHTML=labels[status]+'<time></time>';
      if(i) el.previousElementSibling.className='edge'+(s==='run'?' live':s==='idle'||s==='cancel'?'':' connected');
    });
    selectNode(index,follow);
    tick();
  }
  function selectNode(i,auto,scroll=true){
    const changed=selected!==i || !follow;
    selected=i; follow=auto;
    $('follow').setAttribute('aria-pressed',String(follow));
    $('follow').querySelector('span').textContent=follow?'跟随执行':'恢复跟随';
    nodes().forEach((el,j)=>el.setAttribute('aria-pressed',String(i===j)));
    if(scroll) reveal(i);
    if(auto && changed && stages[i]?.role==='real_test' && attempt(i)) setTab('vac');
    else renderDetails();
    renderCriteria();
  }
  function tick(){
    if(!data) return;
    let sum=0;
    nodes().forEach((el,i)=>{
      const a=attempt(i);
      const seconds=a?.started_at?Math.max(0,((a.finished_at?Date.parse(a.finished_at):Date.now())-Date.parse(a.started_at))/1000):0;
      sum+=seconds;
      const duration=a?.started_at?clock(seconds):'';
      el.querySelector('time').textContent=duration;
      if(i===selected) $('nodeTime').textContent=duration;
    });
    $('elapsed').textContent=clock(sum);
  }
  function nodePrompt(step, source){
    if(step.kind==='human') return `<h3 class="info-title">${icon('user')}人工验收说明</h3>
      <p>${escapeText(step.prompt || '由人工核对验收条件并提交依据，不调用模型。')}</p>`;
    const full=source.prompts[step.id];
    const builder=source.builderPrompts?.[step.id];
    const reviewer=source.reviewPrompts?.[step.id];
    const skill='skill' in step ? `<div class="info-row"><span>项目 Skill</span>${escapeText(step.skill || (step.role==='real_test'?'使用 SA 内置能力':'待选择'))}</div>` : '';
    const extra=step.prompt ? `<div class="info-row"><span>补充 Prompt</span><p>${escapeText(step.prompt)}</p></div>` : '';
    return `${step.problem?'<p class="plan-warning">'+escapeText(step.problem)+'</p>':''}<details class="node-prompt">
      <summary class="info-title">${icon('code')}节点 Prompt<span class="sub">${source===data?'预览':'启动时'}</span>
        <span class="push"><span>展开全文</span><span>收起全文</span>${icon('arrow')}</span></summary>
      ${builder?`<h4>本体建模</h4><pre>${escapeText(builder)}</pre><h4>编写测试规则</h4>`:''}
      ${step.sandbox?`<h4>Tester · 探索与编写程序</h4><p>试跑和正式执行都可操作设备 · ${escapeText(step.environment)} · ${escapeText(step.device_actions.join('、'))}</p>`:reviewer?'<h4>Writer · 编写程序</h4>':''}<pre>${escapeText(full)}</pre>
      ${reviewer?`<h4>Reviewer · 执行前审查与异常诊断</h4><pre>${escapeText(reviewer)}</pre>`:''}
    </details>
    <div class="prompt-preview"><p>${escapeText(full.split('\n',1)[0])}</p>${skill}${step.service?`<div class="info-row"><span>测试环境</span><p>${escapeText(step.service)} → ${escapeText(step.device)} · ${escapeText(step.package)}<br>预装 Dev Client · 核对受测版本后执行</p></div>`:''}${extra}</div>`;
  }
  function testPaths(source,step){
    const chips=values=>values.map(value=>`<code>${escapeText(value)}</code>`).join('');
    const rows=source.testPaths?.filter(r=>!step.repository_id || r.id===step.repository_id).map(repo=>`<div class="test-repo">
      <div class="repo-label">${icon('repo')}<code>${escapeText(repo.id)}</code>
        <span class="badge ${repo.writable?'pass':'idle'}">${dot}${repo.writable?'仅测试文件可写':'测试只读'}</span>
        ${repo.writeDenied?'<span class="sub">本任务已禁止写入</span>':
          !step.write?'<span class="sub">节点未开启写入</span>':''}
      </div>
      ${repo.directories.length?`<div class="info-row"><span>已有目录</span>${chips(repo.directories)}</div>`:''}
      <div class="info-row"><span>写入规则</span>${chips(repo.patterns) || '未配置 test_paths'}</div>
    </div>`).join('');
    const note=source.pathNotice || (!source.testPaths?'本次运行未记录测试路径':
      source===data && source.testPaths.some(repo=>!repo.patterns.length)?'未指定测试写入范围的仓库仅可读取。':'');
    return `<section class="test-paths"><h3 class="info-title">${icon('file')}测试路径<span class="sub">相对仓库根目录</span></h3>
      ${rows || ''}${note?`<p class="sub">${escapeText(note)}</p>`:''}</section>`;
  }
  function renderDetails(){
    if(!data){lastMarkup=null;$('content').replaceChildren();return;}
    const step=stages[selected], a=attempt(selected), o=a?.output, r=run();
    const real=step?.role==='real_test';
    if(focusedCheck && focusedCheck.attempt!==a?.id) focusedCheck=null;
    $('vacTab').hidden=!real;
    $('preflight').hidden=!real && !step?.device;
    evidence.update(real?a:null,r?.artifacts||[],r?.criteria||data.criteria);
    if(tab==='vac' && !real) return setTab('info');
    if(!step){
      lastMarkup=null;
      $('nodeTitle').textContent='尚未选择方案';
      $('nodeStatus').hidden=true;
      $('nodeTime').textContent='';
      $('amount').textContent='0';
      $('content').textContent='选择一个或多个仓库的测试方案后，在此查看节点信息。';
      return;
    }
    $('nodeStatus').hidden=false;
    $('nodeTitle').textContent=step.name;
    badge('nodeStatus',shade(state(selected)),labels[state(selected)]);
    const files=(r?.artifacts||[]).filter(f=>f.attempt_id
      ? r.attempts.some(s=>s.step_index===selected && s.id===f.attempt_id)
      : !step.repository_id || Object.hasOwn(JSON.parse(f.commit_id),step.repository_id));
    $('amount').textContent=files.length;
    const link=evidence.link;
    if(real || step.device){
      const preparation=devicePreparation(step,a,r);
      $('preflight').textContent=preparation.text;
      $('preflight').className=preparation.tone;
    }
    const lines=(r?.attempts||[]).filter(s=>s.step_index===selected).map(s=>
      `<p>第 ${s.attempt_no} 次 · ${labels[s.result||s.status]}　${escapeText(s.error||s.output?.description||'')}</p>`+
      files.filter(f=>f.attempt_id===s.id).map(f=>`<p>${new Date(f.created_at).toLocaleTimeString()}　${link(f)}</p>`).join('')).join('');
    const proof=(o?.evidence||[]).map(e=>`<p><b>${e.criterion_id===null?'独立证据 · 不计入验收项覆盖数':escapeText(e.criterion_id)}</b>　预期 ${escapeText(e.expected)}<br>实测 ${escapeText(e.observed)}<br>
      ${files.filter(f=>e.references.includes(f.id)).map(link).join('　')}</p>`).join('');
    const parts={
      vac:tab==='vac'?evidence.panel(a,focusedCheck?.id):'',
      info:`${nodePrompt(step,r || data)}${step.kind==='code'?testPaths(r || data,step):''}
        ${files.filter(f=>f.attempt_id===a?.id && f.kind==='device_session').map(link).join('　')}
        ${evidence.reviewHistory()}
        ${files.filter(f=>f.attempt_id===a?.id && ['ontology_build','ontology_snapshot'].includes(f.kind))
          .map(f=>`<p>${link(f)}　${escapeText(f.summary||'')}</p>`).join('')}
        ${a?.error||o?.description?`<p class="node-result">${escapeText(a?.error||o.description)}</p>`:''}${proof}
        ${o?.uncertainty?`<p>待定原因　${escapeText(o.uncertainty.reason)}<br>继续条件　${escapeText(o.uncertainty.resume_condition)}</p>`:''}
        ${o?.uncovered.length?`<p>本步未覆盖　${escapeText(o.uncovered.join('、'))}</p>`:''}`,
      logs:lines || '<p class="empty">暂无执行记录</p>',
      io:a?`<b>输入</b><pre>${pretty(a.input)}</pre><b>输出</b><pre>${pretty(o)}</pre>`:'尚未生成本步输入',
      files:files.map(f=>`<p>${f.kind==='vac_report' && f.attempt_id===a?.id && f.detail?
        `<button data-call="${escapeText(files.find(r=>r.id===f.detail.references[0])?.id||'')}" data-part="report">
          VaC 报告 · ${escapeText(f.detail.criterion_id)} · ${labels[f.detail.result]}</button>　`:''}${link(f)}　${f.size} B</p>`).join('') || '暂无产物'
    };
    const content=$('content'), key=[task().id,r?.id,step.id,step.role,a?.id,tab].join('/');
    if(content.dataset.key===key && lastMarkup===parts[tab]) return;
    const expanded=content.dataset.key===key && content.querySelector('.node-prompt')?.open;
    if(content.dataset.key!==key) content.scrollTop=0;
    content.dataset.key=key;
    lastMarkup=parts[tab];
    content.innerHTML=lastMarkup;
    if(expanded) content.querySelector('.node-prompt').open=true;
  }
  function guidanceView(item){
    if(!item.guidance) return '';
    const names={coding_test:'编码测试',vac:'VaC 测试',custom:'自定义 Agent 辅助举证',human:'人工验收'};
    const {methods,gap}=item.guidance;
    return `<div class="criterion-guidance"><span>建议验证方式　${methods.map(m=>names[m]).join('、')}</span>
      ${gap?`<span class="criterion-gap">VaC 缺口　${escapeText(gap)}</span>`:''}</div>`;
  }
  function renderCriteria(){
    const editing=!!draft && !historyId && !data.locked;
    const current=attempt(selected);
    const manual=!historyId && current?.status==='waiting_human';
    const items=historyId?run().criteria:data.criteria;
    const chain=$('chainCoverage');
    chain.hidden=editing || !run();
    $('criteriaLock').hidden=!readOnly();
    $('editCriteria').hidden=readOnly() || editing;
    $('supplementDraft').hidden=!editing || !draft.length;
    $('criteriaDraft').hidden=!editing; $('checks').hidden=editing;
    $('manual').hidden=!manual;
    $('coverage').textContent='';
    if(editing){
      $('draftContext').hidden=data.choices.length<2;
      $('criteriaEmpty').hidden=!!draft.length;
      $('draftAddForm').hidden=!draft.length;
      $('cancelCriteria').hidden=!data.confirmed;
      $('confirmCriteria').disabled=busy || !stages.length || !draft.length || stages.some(needsRepo) || pendingPlans().blocked;
      $('draftList').innerHTML=draft.map((c,i)=>`<div class="draft-row"><code>${c.id||'+'}</code>
        <textarea aria-label="验收条件 ${i+1}" rows="2" maxlength="2000">${escapeText(c.description)}</textarea>
        <button class="del" data-remove="${i}" aria-label="删除验收项">${icon('trash')}</button>
        ${guidanceView(c)}
        ${specSteps().length || c.vac?`<div class="vac-spec"><button type="button" class="btn" data-spec="${i}">${c.vac?'编辑':'设置'} VaC 规格</button>${specText(c)}</div>`:''}</div>`).join('');
      return;
    }
    if(manual && manualAttempt!==current.id){
      manualAttempt=current.id;
      manualIds.clear();
      $('reason').value='';
    }
    const {passed,missing,count}=coverageSummary(items,run()?.attempts||[],current);
    const real=stages[selected]?.role==='real_test' && !!current;
    const reports=real && current.result!=='pass';
    const done=reports?items.filter(c=>evidence.criterion(c.id)?.status==='pass').length:passed;
    $('coverage').textContent=run()?(reports?(stages[selected]?.sandbox?'程序通过 ':'VaC 通过 '):'本节点通过 ')+done+' / '+items.length:'';
    if(!chain.hidden){
      chain.querySelector('strong').textContent='全链覆盖 '+count+' / '+items.length;
      chain.querySelector('span').textContent=missing.length?'未覆盖 '+missing.join('、'):
        run().status==='verified'?'全部验收项已通过':'仅统计已通过节点的依据';
    }
    $('checks').innerHTML=items.map(c=>{
      const item=evidence.criterion(c.id);
      const s=item?.tone || (current?.covered_ac.includes(c.id)?shade(current.result):'idle');
      const title=`<span class="${s}">${icon(s)}</span><code>${escapeText(c.id)}</code> ${escapeText(c.description)}`;
      if(real) return `<div class="check"><button type="button" class="ac-focus" data-criterion="${escapeText(c.id)}"
        aria-pressed="${focusedCheck?.id===c.id}">${title}</button>${specText(c)}${guidanceView(c)}${item?.body||'<p>暂无核验记录</p>'}</div>`;
      const observed=current?.output?.evidence.find(e=>e.criterion_id===c.id)?.observed;
      const note=observed || (current?.output?.uncovered.includes(c.id)?'本节点未覆盖':'');
      return `<div class="check"><label>${manual?`<input type="checkbox" value="${escapeText(c.id)}" ${manualIds.has(c.id)?'checked':''}>`:''}
        ${title}</label>${specText(c)}${guidanceView(c)}${note?`<p>${escapeText(note)}</p>`:''}</div>`;
    }).join('');
  }

  function commitPlan(next,focus){
    const steps=next.map(({kind,icon,...s})=>s);
    return act('verification/plan',{steps,revision:data.planRevision},()=>{selected=focus;follow=false;});
  }
  function updateKind(kind,skill){
    const manual=kind==='human',fixed=kind==='code';
    editing.kind=kind;
    $('typeLabel').innerHTML=roleTag(kind);
    $('fixed').hidden=!fixed; $('types').hidden=fixed;
    for(const radio of root.querySelectorAll('#types input')){
      radio.checked=radio.value===kind;
      radio.parentElement.hidden=radio.value==='real' && editing.step?.kind!=='real';
    }
    $('permissions').hidden=manual || kind==='real';
    $('skillField').hidden=manual || fixed;
    $('promptLabel').textContent=manual?'验收说明':'补充 Prompt';
    const choices=skills.filter(t=>t.roles.some(role=>kinds[role]===kind) &&
      (kind!=='custom' || !t.requires_device || t.id===skill));
    $('skill').replaceChildren(...choices.map(t=>new Option(t.name,t.id)));
    if(kind==='real') $('skill').prepend(new Option('使用 SA 内置能力','',true,true));
    else if(!choices.length) $('skill').add(new Option('未安装该角色的 Skill',''));
    if(skill) $('skill').value=skill;
    $('write').disabled=!fixed; $('writeLock').hidden=fixed;
    $('executeRequired').hidden=!fixed;
    $('execute').disabled=fixed && editing.step?.execute!==false;
    $('execute').required=fixed;
    $('write').checked=false; $('execute').checked=!manual && kind!=='real';
    $('save').disabled=kind==='custom' && !$('skill').value;
    $('impact').textContent=kind==='real'
      ?'旧计划可保留此节点。启动 VaC 测试需切换到仓库方案，由 SA 核对设备加载的代码版本。'
      :fixed?'开启后，编码测试可独立写入 test_paths 范围内的文件。需要仓库读取权限，任务明确禁止写入时仍为只读。不会扩大开发 Worker 的权限。'
      :'只修改当前任务。改动计划后需重新验证。该节点对仓库只读。';
    proposeName();
  }
  function proposeName(){
    if(!editing.named){
      const base=roleNames[editing.kind];
      let name=base,n=2;
      while(editing.rest.some(s=>s.name===name)) name=base+' '+n++;
      $('nodeName').value=name;
    }
    $('nodeName').setCustomValidity('');
  }
  function openEditor(index,adding=false) {
    if(fixedNodes()){
      const step=stages[index];
      if(!step || adding || $('nodeView').open) return;
      const source=run()||data;
      $('nodeViewTitle').textContent=[step.repository_id,step.name].filter(Boolean).join(' · ');
      $('nodeViewContent').innerHTML=nodePrompt(step,source)+(step.kind==='code'?testPaths(source,step):'')+
        '<pre>'+pretty(step)+'</pre>';
      $('nodeView').showModal();
      return;
    }
    if($('editor').open) return;
    const step=adding?null:stages[index];
    const rest=stages.filter((_,i)=>adding || i!==index);
    editing={step,rest,named:!adding};
    $('editorTitle').textContent=adding?'添加节点':'节点配置';
    $('scope').textContent='#'+task().issue;
    $('save').textContent=adding?'添加节点':'保存配置';
    $('remove').hidden=adding || index===0;
    $('positionField').hidden=index===0;
    $('position').replaceChildren(...rest.map((s,i)=>new Option(
      s.name+'  →  '+(rest[i+1]?.name || '流程末尾'),i+1
    )));
    $('position').value=String(index);
    updateKind(step?.kind || (skills.length?'custom':'human'),step?.skill);
    if(step) {
      $('nodeName').value=step.name;
      $('execute').checked=step.kind!=='real' && step.execute;
      $('write').checked=step.write;
    }
    $('prompt').value=step?.prompt || '';
    $('notice').hidden=true;
    $('editor').showModal();
    $('nodeForm').querySelector('.fields').scrollTop=0;
  }
  $('types').onchange=e=>updateKind(e.target.value);
  $('skill').onchange=proposeName;
  $('nodeName').oninput=()=>{
    editing.named=!!$('nodeName').value.trim();
    $('nodeName').setCustomValidity('');
  };
  $('nodeForm').onsubmit=e=>{
    e.preventDefault();
    const {step,rest}=editing;
    const name=$('nodeName').value.trim();
    if(!name || rest.some(s=>s.name===name)) {
      $('nodeName').setCustomValidity(name?'当前任务中已有同名节点':'请输入节点名称');
      $('nodeName').reportValidity();
      return;
    }
    const pos=step?.kind==='code'?0:Number($('position').value);

    const role=Object.keys(kinds).find(k=>kinds[k]===editing.kind);
    const value={id:step?.id || crypto.randomUUID(),name,role,prompt:$('prompt').value.trim()};
    if(role!=='human') value.execute=$('execute').checked;
    if(role==='coding_test') value.write=$('write').checked;
    if(['real_test','custom'].includes(role)) value.skill=$('skill').value;
    const next=rest.slice();
    next.splice(pos,0,value);
    $('editor').close();
    commitPlan(next,pos);
  };
  $('add').onclick=()=>openEditor(selected+1,true);
  $('edit').onclick=()=>openEditor(selected);
  $('closeEditor').onclick=$('cancel').onclick=()=>$('editor').close();
  $('remove').onclick=()=>{
    $('removeHint').textContent=`从任务 #${task().issue} 移除「${editing.step.name}」？下次验证将从编码测试开始。`;
    $('confirmRemove').showModal();
  };
  $('keep').onclick=()=>$('confirmRemove').close();
  $('deleteNode').onclick=()=>{
    const {step,rest}=editing;
    const pos=stages.indexOf(step);
    if(pos<=0) return;
    $('confirmRemove').close();
    $('editor').close();
    commitPlan(rest,Math.min(pos,rest.length-1));
  };
  $('editor').onclose=()=>{editing=null;};

  $('history').onchange=()=>{
    if(busy) return;
    historyId=$('history').value;follow=true;
    $('reason').value='';load(true);
  };
  $('follow').onclick=()=>selectNode(follow?selected:active(),!follow);
  root.querySelectorAll('[data-tab]').forEach(b=>b.onclick=()=>setTab(b.dataset.tab));
  $('editCriteria').onclick=()=>{draft=structuredClone(data.criteria);render();};
  $('cancelCriteria').onclick=()=>{draft=null;$('draftNewInput').value='';render();};
  $('manualDraftAdd').onclick=()=>{draft.push({description:''});renderCriteria();$('draftList').querySelector('textarea').focus();};
  $('draftList').oninput=e=>{
    const index=[...$('draftList').querySelectorAll('textarea')].indexOf(e.target);
    if(index<0) return;
    const item=draft[index];
    if(item.guidance && item.description.trim()!==e.target.value.trim()){
      delete item.guidance;
      e.target.closest('.draft-row').querySelector('.criterion-guidance')?.remove();
    }
    item.description=e.target.value;
  };
  $('draftList').onclick=e=>{
    const edit=e.target.closest('[data-spec]');
    if(edit && !readOnly()){
      const item=draft[Number(edit.dataset.spec)];
      knowledge.editSpec(item,specSteps(),data.knowledge,value=>{
        if(value) item.vac=value;
        else delete item.vac;
        renderCriteria();
      });
      return;
    }
    const button=e.target.closest('[data-remove]');
    if(button){draft.splice(+button.dataset.remove,1);renderCriteria();}
  };
  function appendItem(){
    if($('draftNewInput').value.trim()) draft.push({description:$('draftNewInput').value.trim()});
    $('draftNewInput').value='';
  }
  $('draftAddForm').onsubmit=e=>{e.preventDefault();appendItem();renderCriteria();};
  $('aiDraft').onclick=$('supplementDraft').onclick=async()=>{
    if(busy) return;
    const editing=draft;
    const actions=[$('aiDraft'),$('supplementDraft')];
    for(const button of actions){
      button.disabled=true;
      button.setAttribute('aria-busy','true');
    }
    $('saveDraft').disabled=true;
    $('confirmCriteria').disabled=true;
    try{
      await act('acceptance-criteria',{generate:true},r=>{
        if(draft!==editing) return;
        appendItem();
        const existing=draft.filter(item=>item.id || item.description.trim());
        const merged=appendSuggestions(existing,r.criteria);
        if(merged.length>100) return notify('补充后会超过 100 条，请精简清单后重试。');
        const added=merged.length-existing.length;
        draft=merged;
        const annotated=existing.filter((item,i)=>!item.guidance && merged[i].guidance).length;
        notify(added?'已补充 '+added+' 条验收建议，请核对后确认。':
          annotated?'已为 '+annotated+' 条原有条件补充验证建议。':'没有新的验收建议。');
      });
    }finally{
      for(const button of actions){
        button.disabled=false;
        button.removeAttribute('aria-busy');
      }
      $('saveDraft').disabled=false;
    }
  };
  function saveCriteriaDraft(){
    appendItem();
    return act('acceptance-criteria',{criteria:draft,confirm:false,revision:data.revision},()=>{
      draft=structuredClone(data.criteria);
      notify('草稿已保存');
    });
  }
  function confirmCriteria(){
    appendItem();
    return act('acceptance-criteria',{criteria:draft,confirm:true,revision:data.revision},async()=>{
      draft=null; follow=true;
      if(data.selections.length) await startRun();
      else data=await api(path()+'verification/start',{revision:data.revision,planRevision:data.planRevision});
    });
  }
  $('saveDraft').onclick=saveCriteriaDraft;
  $('confirmCriteria').onclick=confirmCriteria;
  $('toggle').onclick=()=>{
    if(draft) return $('criteriaPanel').scrollIntoView({block:'nearest'});
    follow=true;
    startRun();
  };
  $('abortRun').onclick=()=>act('verification/cancel',{runId:run().id});
  $('checks').onchange=e=>{
    if(!e.target.matches('input[type=checkbox]')) return;
    if(e.target.checked) manualIds.add(e.target.value);
    else manualIds.delete(e.target.value);
  };
  function submitHuman(result){
    const a=attempt(selected);
    const covered=[...$('checks').querySelectorAll('input:checked')].map(box=>box.value);
    if(!covered.length){
      $('checks').querySelector('input')?.focus();
      return notify('请至少勾选一项实际验收的条件');
    }
    if(!$('reason').value.trim()){
      $('reason').focus();
      return notify('请填写人工验收依据');
    }
    act('verification/steps/'+a.step_id+'/human-submit',{attemptId:a.id,covered,result,evidence:$('reason').value.trim()},
      ()=>{manualIds.clear();$('reason').value=''; follow=true;});
  }
  $('approve').onclick=()=>submitHuman('pass');
  $('reject').onclick=()=>submitHuman('fail');
  async function init(){
    let index=0;
    if(initialTask) {
      tasks=[initialTask];
    } else {
      window.addEventListener('focus',()=>{if(data && !busy && !historyId && !$('planPicker').open) load();});
      const app=await api('/api/state');
      tasks=app.tasks.slice().reverse();
      if(!tasks.length){$('title').textContent='暂无任务，请先在工作台创建。';return;}
      const id=new URLSearchParams(location.search).get('task');
      index=Math.max(0,tasks.findIndex(t=>t.id===id));
      $('trace').hidden=!app.trace?.enabled;
    }
    try{skills=(await api('/api/verification/skills')).skills;}catch(e){notify(e.message);}
    if(signal?.aborted) return;
    await switchTask(index,initialTarget);
    if(signal?.aborted) return;
    const timer=setInterval(tick,1000);
    const poll=setInterval(()=>{if(!busy && data?.locked && !historyId && !dragging) load();},2000);
    signal?.addEventListener('abort',()=>{
      clearInterval(timer); clearInterval(poll);
      clearTimeout(revealTimer); clearTimeout(noticeTimer);
    }, {once:true});
  }
  const ready=init().catch(e=>notify(e.message));
  return {updateTask, async refresh(target){
    await ready;
    if(signal?.aborted || busy || !data) return;
    if(target || !historyId) await load(!!target,target);
  }};
}

if (globalThis.document?.body.id === 'verification-page') startVerification(document, document.body);
