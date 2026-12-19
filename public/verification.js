// 独立页和任务标签共用同一份界面。切换任务时销毁旧实例，切换标签时保留草稿。
export async function mountVerification(container, task, signal) {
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
  return startVerification(root, content, task, signal);
}

function startVerification(root, surface, initialTask, signal) {
  const $ = id => root.getElementById(id);
  const paths = {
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
  const roleNames={code:'编码测试',real:'真实测试',custom:'自定义 Agent',human:'人工验收'};
  function roleTag(kind) {
    const custom=kind==='custom';
    const label=custom?'自定义节点':'内置节点';
    const lock=kind==='code'?'<i role="img" aria-label="必选，固定首位" title="必选，固定首位">'+icon('lock')+'</i>':'';
    return `<span class="role-tag ${custom?'custom':''}"><i role="img" aria-label="${label}" title="${label}">${icon(custom?'puzzle':'cube')}</i>${lock}</span>`;
  }
  function buildTrack() {
    $('track').style.setProperty('--count',stages.length);
    $('track').innerHTML=stages.map((step,i)=>`
      ${i?`<div class="edge"><b></b><b></b>
        <button class="insert" data-insert="${i}" title="在这里添加节点" aria-label="在第 ${i} 个节点后添加"><i>${icon('plus')}</i></button></div>`:''}
      <button class="node" data-index="${i}" draggable="${i!==0}">
        ${roleTag(step.kind)}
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
    setTab('info');
    if(surface.classList.contains('expanded')) return openEditor(selected);
    // Show details immediately, but keep the card under the pointer for the second click.
    const scrollToInfo=()=>{
      if(!el.isConnected || nodes()[selected]!==el || tab!=='info' || dragging || $('editor').open) return;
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
    if(e.key==='Escape' && !$('editor').open) {closeMenu();expand(false);}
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
    if(readOnly() || !node || node.dataset.index==='0') return e.preventDefault();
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

  const labels = {pass:'已通过',verified:'验证完成',fail:'未通过',failed:'未通过',idle:'待执行',
    running:'执行中',waiting_human:'等待验收',pending:'排队中',failed_execution:'执行异常',
    inconclusive:'待定',blocked_uncovered:'存在未覆盖项',cancelled:'已中止',invalidated:'已失效',draft:'待确认清单',ready:'待启动',unconfigured:'待配置'};
  const shade = code=>({running:'run',verified:'pass',failed:'fail',blocked_uncovered:'wait',
    waiting_human:'wait',failed_execution:'fail',inconclusive:'wait',unconfigured:'wait',cancelled:'cancel',invalidated:'idle'})[code] || code;
  const kinds={coding_test:'code',real_test:'real',custom:'custom',human:'human'};
  const glyphs={code:'cube',real:'phone',custom:'puzzle',human:'user'};
  let tasks=[], skills=[], current=0, selected=0, stages=[], follow=true, tab='info', data, draft, busy=false;
  let historyId='', generation=0;
  const task=()=>tasks[current];
  const path=()=>'/api/tasks/'+encodeURIComponent(task().id)+'/';
  const readOnly=()=>!data || data.locked || !!historyId || busy;
  const run=()=>data?.run && (historyId || !data.run.stale || data.locked) ? data.run : null;
  const attempt=i=>run()?.attempts.findLast(a=>a.step_index===i);
  const active=()=>run()?.attempts.at(-1)?.step_index ?? 0;
  const needsSkill=step=>step.role==='real_test' && !step.skill;
  const state=i=>attempt(i)?.result || attempt(i)?.status || (needsSkill(stages[i])?'unconfigured':'idle');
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
    $('title').textContent=item.title; $('ref').textContent='#'+item.issue;
    $('repos').textContent=item.repositories.map(r=>r.repoId).join(' / ') || '未交接仓库';
    $('branch').textContent=[...new Set(item.repositories.map(r=>r.branch).filter(Boolean))].join(' / ') || '—';
  }
  async function switchTask(index){
    if(busy) return;
    current=index; historyId=''; follow=true; selected=0; draft=null; data=null;
    if(!initialTask) history.replaceState(null,'','?task='+encodeURIComponent(task().id));
    $('reason').value=''; $('draftNewInput').value=''; $('trace').href='/trace?task='+encodeURIComponent(task().id);
    updateTask(task());
    closeMenu(); renderTasks(); setTab('info');
    await load();
  }
  async function load(force=false){
    const key=++generation;
    try{
      const next=await api(path()+'verification'+(historyId?'?run='+encodeURIComponent(historyId):''));
      if(key!==generation || busy) return;
      const before=active(), last=data?.run?.id;
      if(!force && JSON.stringify(data)===JSON.stringify(next)) return;
      data=next;
      if(!historyId && !data.confirmed && !draft && !data.locked) draft=structuredClone(data.criteria);
      render();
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
  function render(){
    const r=run();
    stages=(r?r.steps:data.steps).map(step=>({...step,kind:kinds[step.role],icon:glyphs[kinds[step.role]]}));
    if(follow) selected=active();
    selected=Math.min(selected,stages.length-1);
    const code=historyId && r.stale?'invalidated':r?.status==='running' && state(active())==='waiting_human'?'waiting_human':
        r?.status || (data.run?.stale?'invalidated':data.confirmed?'ready':'draft');
    badge('status',shade(code),labels[code]);
    $('commit').textContent=r?Object.values(r.commits).map(s=>s.slice(0,10)).join(' / '):'待交接';
    $('commit').title=r?JSON.stringify(r.commits):'';
    $('steps').textContent=(r?.attempts.filter(a=>a.result==='pass').length||0)+' / '+stages.length+' 已通过';
    $('history').replaceChildren(new Option('当前计划',''),...data.history.map((h,i)=>
      new Option('第 '+(data.history.length-i)+' 次 · '+labels[h.status],h.id)));
    $('history').value=historyId; $('history').hidden=!data.history.length;
    $('abortRun').hidden=!!historyId || !data.locked;
    $('retry').hidden=!!historyId || !['failed_execution','inconclusive'].includes(code);
    $('toggle').hidden=!!historyId || data.locked; $('toggle').disabled=false;
    const pendingSkill=stages.find(needsSkill);
    $('toggle').textContent=pendingSkill?'配置真实测试':draft?'去确认清单':data.history.length?'重新验证':'开始验证';
    $('activity').textContent=pendingSkill?'请为「'+pendingSkill.name+'」选择项目 Skill，或移除本次不需要的节点。':
      r?.error || (historyId?'历史验证记录 · '+labels[r.status]:
      data.locked?stages[active()].name+' · '+labels[state(active())]:
      code==='verified'?'固定验收项已全部覆盖，尚未推送或创建 MR。':'仅验证任务分支已提交的改动。执行期间暂停此任务的编码。');
    $('add').disabled=$('edit').disabled=readOnly();
    buildTrack();
    for(const el of root.querySelectorAll('[data-insert]')) el.hidden=readOnly();
    nodes().forEach((el,i)=>{
      const status=state(i), s=shade(status);
      el.draggable=i!==0 && !readOnly();
      el.className='node '+s;
      el.title=stages[i].name+' · '+roleNames[stages[i].kind]+(readOnly()?'':' · 双击编辑配置');
      el.querySelector('.state').innerHTML=icon(s);
      el.querySelector('small').innerHTML=labels[status]+'<time></time>';
      if(i) el.previousElementSibling.className='edge'+(s==='run'?' live':s==='idle'||s==='cancel'?'':' connected');
    });
    selectNode(selected,follow);
    tick();
  }
  function selectNode(i,auto,scroll=true){
    selected=i; follow=auto;
    $('follow').setAttribute('aria-pressed',String(follow));
    $('follow').querySelector('span').textContent=follow?'跟随执行':'恢复跟随';
    nodes().forEach((el,j)=>el.setAttribute('aria-pressed',String(i===j)));
    if(scroll) reveal(i);
    renderDetails(); renderCriteria();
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
    const skill='skill' in step ? `<div class="info-row"><span>项目 Skill</span>${escapeText(step.skill || '待选择')}</div>` : '';
    const extra=step.prompt ? `<div class="info-row"><span>补充 Prompt</span><p>${escapeText(step.prompt)}</p></div>` : '';
    return `<details class="node-prompt">
      <summary class="info-title">${icon('code')}节点 Prompt<span class="sub">${source===data?'预览':'启动时'}</span>
        <span class="push"><span>展开全文</span><span>收起全文</span>${icon('arrow')}</span></summary>
      <pre>${escapeText(full)}</pre>
    </details>
    <div class="prompt-preview"><p>${escapeText(full.split('\n',1)[0])}</p>${skill}${extra}</div>`;
  }
  function testPaths(source){
    const chips=values=>values.map(value=>`<code>${escapeText(value)}</code>`).join('');
    const rows=source.testPaths?.map(repo=>`<div class="test-repo">
      <div class="repo-label">${icon('repo')}<code>${escapeText(repo.id)}</code>
        <span class="badge ${repo.writable?'pass':'idle'}">${dot}${repo.writable?'仅测试文件可写':'测试只读'}</span>
        ${repo.writeDenied?'<span class="sub">本任务已禁止写入</span>':
          !source.steps[0].write?'<span class="sub">节点未开启写入</span>':''}
      </div>
      ${repo.directories.length?`<div class="info-row"><span>已有目录</span>${chips(repo.directories)}</div>`:''}
      <div class="info-row"><span>写入规则</span>${chips(repo.patterns) || '未配置 test_paths'}</div>
    </div>`).join('');
    const note=source.pathNotice || (!source.testPaths?'本次运行未记录测试路径':
      source===data && source.testPaths.some(repo=>!repo.patterns.length)?'可在 .sa/repositories.toml 中为仓库配置 test_paths。':'');
    return `<section class="test-paths"><h3 class="info-title">${icon('file')}测试路径<span class="sub">相对仓库根目录</span></h3>
      ${rows || ''}${note?`<p class="sub">${escapeText(note)}</p>`:''}</section>`;
  }
  function renderDetails(){
    if(!data){$('content').replaceChildren();return;}
    const step=stages[selected], a=attempt(selected), o=a?.output, r=run();
    $('nodeTitle').textContent=step.name;
    badge('nodeStatus',shade(state(selected)),labels[state(selected)]);
    const files=(r?.artifacts||[]).filter(f=>!f.attempt_id || r.attempts.some(s=>s.step_index===selected && s.id===f.attempt_id));
    $('amount').textContent=files.length;
    const link=f=>`<a target="_blank" rel="noopener" href="${path()}verification/artifacts/${encodeURIComponent(f.id)}">${escapeText(f.tool||'开发改动')} · ${f.id.slice(0,8)} ↗</a>`;
    const lines=(r?.attempts||[]).filter(s=>s.step_index===selected).map(s=>
      `<p>第 ${s.attempt_no} 次 · ${labels[s.result||s.status]}　${escapeText(s.error||s.output?.description||'')}</p>`+
      files.filter(f=>f.attempt_id===s.id).map(f=>`<p>${new Date(f.created_at).toLocaleTimeString()}　${link(f)}</p>`).join('')).join('');
    const proof=(o?.evidence||[]).map(e=>`<p><b>${escapeText(e.criterion_id)}</b>　${escapeText(e.observed)}<br>
      ${files.filter(f=>e.references.includes(f.id)).map(link).join('　')}</p>`).join('');
    const parts={
      info:`${nodePrompt(step,r || data)}${step.kind==='code'?testPaths(r || data):''}
        ${a?.error||o?.description?`<p class="node-result">${escapeText(a?.error||o.description)}</p>`:''}${proof}
        ${o?.uncertainty?`<p>待定原因　${escapeText(o.uncertainty.reason)}<br>继续条件　${escapeText(o.uncertainty.resume_condition)}</p>`:''}
        ${o?.uncovered.length?`<p>本步未覆盖　${escapeText(o.uncovered.join('、'))}</p>`:''}`,
      logs:lines || '<p class="empty">暂无执行记录</p>',
      io:a?`<b>输入</b><pre>${pretty(a.input)}</pre><b>输出</b><pre>${pretty(o)}</pre>`:'尚未生成本步输入',
      files:files.map(f=>`<p>${link(f)}　${f.size} B</p>`).join('') || '暂无产物'
    };
    const content=$('content'), key=[task().id,r?.id,step.id,step.role,tab].join('/');
    const expanded=content.dataset.key===key && content.querySelector('.node-prompt')?.open;
    if(content.dataset.key!==key) content.scrollTop=0;
    content.dataset.key=key;
    content.innerHTML=parts[tab];
    if(expanded) content.querySelector('.node-prompt').open=true;
  }
  function renderCriteria(){
    const editing=!!draft && !historyId && !data.locked;
    const current=attempt(selected);
    const manual=!historyId && current?.status==='waiting_human';
    const items=historyId?run().criteria:data.criteria;
    $('criteriaLock').hidden=!readOnly();
    $('editCriteria').hidden=readOnly() || editing;
    $('criteriaDraft').hidden=!editing; $('checks').hidden=editing;
    $('manual').hidden=!manual;
    $('coverage').textContent='';
    if(editing){
      $('criteriaEmpty').hidden=!!draft.length;
      $('draftAddForm').hidden=!draft.length;
      $('cancelCriteria').hidden=!data.confirmed;
      $('confirmCriteria').disabled=!draft.length || stages.some(needsSkill);
      $('draftList').innerHTML=draft.map((c,i)=>`<div class="draft-row"><code>${c.id||'+'}</code>
        <input aria-label="验收条件 ${i+1}" maxlength="2000" value="${escapeText(c.description)}">
        <button class="del" data-remove="${i}" aria-label="删除验收项">${icon('trash')}</button></div>`).join('');
      return;
    }
    const covered=new Set(run()?.attempts.filter(a=>a.result==='pass').flatMap(a=>a.covered_ac));
    $('coverage').textContent=covered.size+' / '+items.length+' 已覆盖';
    $('checks').innerHTML=items.map(c=>{
      const hit=current?.covered_ac.includes(c.id), s=hit?shade(current.result):covered.has(c.id)?'pass':'idle';
      return `<div class="check"><label>${manual?`<input type="checkbox" value="${c.id}">`:''}
        <span class="${s}">${icon(s)}</span><code>${c.id}</code> ${escapeText(c.description)}</label></div>`;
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
    for(const radio of root.querySelectorAll('#types input')) radio.checked=radio.value===kind;
    $('permissions').hidden=manual;
    $('skillField').hidden=manual || fixed;
    $('promptLabel').textContent=manual?'验收说明':'补充 Prompt';
    const choices=skills.filter(t=>t.roles.some(role=>kinds[role]===kind));
    $('skill').replaceChildren(...choices.map(t=>new Option(t.name,t.id)));
    if(!choices.length) $('skill').add(new Option('未安装该角色的 Skill',''));
    else if(kind==='real') $('skill').prepend(new Option('请选择项目 Skill','',true,true));
    if(skill) $('skill').value=skill;
    $('write').disabled=!fixed; $('writeLock').hidden=fixed;
    $('write').checked=false; $('execute').checked=!manual;
    $('save').disabled=kind==='custom' && !$('skill').value;
    $('impact').textContent=kind==='real' && !choices.length
      ?'尚未安装真实测试 Skill。请在 .sa/verification-skills/ 安装后刷新，或删除本次不需要的节点。'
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
    if(readOnly() || $('editor').open) return;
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
      $('execute').checked=step.execute;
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
    $('removeHint').textContent=`从任务 #${task().issue} 移除「${editing.step.name}」？后续节点需要重新验证。`;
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
    historyId=$('history').value;follow=true;draft=null;
    $('reason').value='';load(true);
  };
  $('follow').onclick=()=>selectNode(follow?selected:active(),!follow);
  root.querySelectorAll('[data-tab]').forEach(b=>b.onclick=()=>setTab(b.dataset.tab));
  $('editCriteria').onclick=()=>{draft=structuredClone(data.criteria);render();};
  $('cancelCriteria').onclick=()=>{draft=null;render();};
  $('manualDraftAdd').onclick=()=>{draft.push({description:''});renderCriteria();$('draftList').querySelector('input').focus();};
  $('draftList').oninput=e=>{
    const index=[...$('draftList').querySelectorAll('input')].indexOf(e.target);
    if(index>=0) draft[index].description=e.target.value;
  };
  $('draftList').onclick=e=>{
    const button=e.target.closest('[data-remove]');
    if(button){draft.splice(+button.dataset.remove,1);renderCriteria();}
  };
  function appendItem(){
    if($('draftNewInput').value.trim()) draft.push({description:$('draftNewInput').value.trim()});
    $('draftNewInput').value='';
  }
  $('draftAddForm').onsubmit=e=>{e.preventDefault();appendItem();renderCriteria();};
  $('aiDraft').onclick=async()=>{
    $('aiDraft').disabled=true;
    try{await act('acceptance-criteria',{generate:true},r=>{draft=r.criteria;});}
    finally{$('aiDraft').disabled=false;}
  };
  function saveCriteria(confirm){
    appendItem();
    return act('acceptance-criteria',{criteria:draft,confirm,revision:data.revision},async()=>{
      if(confirm){
        draft=null; follow=true;
        data=await api(path()+'verification/start',{revision:data.revision,planRevision:data.planRevision});
      }else{draft=structuredClone(data.criteria);notify('草稿已保存');}
    });
  }
  $('saveDraft').onclick=()=>saveCriteria(false);
  $('confirmCriteria').onclick=()=>saveCriteria(true);
  $('toggle').onclick=()=>{
    const pending=stages.findIndex(needsSkill);
    if(pending>=0) return openEditor(pending);
    if(draft) return $('criteriaPanel').scrollIntoView({block:'nearest'});
    follow=true;
    act('verification/start',{revision:data.revision,planRevision:data.planRevision});
  };
  $('abortRun').onclick=()=>act('verification/cancel',{runId:run().id});
  $('retry').onclick=()=>{
    const a=attempt(active()), clarification=a.result==='inconclusive'?prompt('补充继续验证的依据或说明'):'';
    if(clarification!==null) act('verification/steps/'+a.step_id+'/retry',{attemptId:a.id,clarification});
  };
  function submitHuman(result){
    const a=attempt(selected);
    const covered=[...$('checks').querySelectorAll('input:checked')].map(box=>box.value);
    if(!covered.length || !$('reason').value.trim()) return notify('请勾选实际验收项并填写依据');
    act('verification/steps/'+a.step_id+'/human-submit',{attemptId:a.id,covered,result,evidence:$('reason').value.trim()},
      ()=>{$('reason').value=''; follow=true;});
  }
  $('approve').onclick=()=>submitHuman('pass');
  $('reject').onclick=()=>submitHuman('fail');
  async function init(){
    let index=0;
    if(initialTask) {
      tasks=[initialTask];
    } else {
      const app=await api('/api/state');
      tasks=app.tasks.slice().reverse();
      if(!tasks.length){$('title').textContent='暂无任务，请先在工作台创建。';return;}
      const id=new URLSearchParams(location.search).get('task');
      index=Math.max(0,tasks.findIndex(t=>t.id===id));
      $('trace').hidden=!app.trace?.enabled;
    }
    try{skills=(await api('/api/verification/skills')).skills;}catch(e){notify(e.message);}
    if(signal?.aborted) return;
    await switchTask(index);
    if(signal?.aborted) return;
    const timer=setInterval(tick,1000);
    const poll=setInterval(()=>{if(!busy && data?.locked && !historyId && !dragging) load();},2000);
    signal?.addEventListener('abort',()=>{
      clearInterval(timer); clearInterval(poll);
      clearTimeout(revealTimer); clearTimeout(noticeTimer);
    }, {once:true});
  }
  init().catch(e=>notify(e.message));
  return {updateTask, refresh:()=>{if(data && !busy && !historyId) load();}};
}

if (document.body.id === 'verification-page') startVerification(document, document.body);
