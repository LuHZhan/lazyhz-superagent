// Standalone, deterministic playback. No calls to the workbench or an agent.
const $ = id => document.getElementById(id);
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
};
function icon(name) {
  return `<svg aria-hidden="true" viewBox="0 0 24 24" class="${name==='run'?'spin':''}"><path d="${paths[name==='wait'?'clock':name]}"/></svg>`;
}
document.querySelectorAll('[data-icon]').forEach(el => el.innerHTML=icon(el.dataset.icon));

const tasks = [
  {id:4729,title:'修复章节详情弹层关闭交互',commit:'c8f2a91',component:'ChapterDetail',
    checks:['弹层内不显示操作按钮','点击空白处关闭弹层','向下滑动关闭弹层'],
    actions:['检查弹层内的按钮','点击弹层外的空白区域','向下滑动弹层'],
    results:['未发现多余操作按钮','弹层已关闭，页面可正常操作','弹层已收起，滚动位置保持不变']},
  {id:4726,title:'修复评论列表重复加载',commit:'a6de103',component:'CommentList',failedNode:'component-tests',
    checks:['首次进入只请求一次','快速滚动不重复加载','返回页面保留滚动位置'],
    actions:['打开评论列表','连续触发列表加载','重新进入评论页'],
    results:['首次请求计数为 1','同一页只加载一次','列表位置已保留'],error:'第 2 页重复请求了 2 次'},
  {id:4718,title:'调整作品封面裁剪区域',commit:'e121c42',component:'CoverEditor',
    checks:['预览区域保持封面比例','裁剪框不超出图片边界','保存后封面与预览一致'],
    actions:['查看封面预览','拖动裁剪框至边缘','保存并查看封面'],
    results:['宽高比为 3:4','裁剪框保持在图内','保存结果与预览一致']},
  {id:4712,title:'修复阅读进度同步异常',commit:'94de130',component:'ReaderProgress',
    checks:['退出时保存阅读位置','重新进入后恢复进度','切换章节后进度独立'],
    actions:['关闭阅读页面','重新打开阅读器','切换至下一章'],
    results:['阅读位置已保存','已返回原阅读位置','各章节独立保存进度']},
];
const templates = [
  {kind:'code',name:'编码测试',icon:'code',actor:'Codex · 编码测试',duration:18,start:'准备单元测试环境',method:'加载单元测试',verb:'验证逻辑',file:'unit-tests'},
  {kind:'custom',name:'组件回归',icon:'layers',actor:'Skill · 组件回归',duration:22,start:'启动组件测试环境',method:'挂载待测组件',verb:'模拟交互',file:'component-tests'},
  {kind:'real',name:'真机测试',icon:'phone',actor:'Skill · Android 真机',duration:36,start:'连接测试设备 Pixel 8 · Android 15',method:'启动应用并进入目标页面',verb:'执行操作',file:'device-tests'},
  {kind:'custom',name:'视觉比对',icon:'scan',actor:'Skill · 视觉比对',duration:18,start:'加载真机测试截图',method:'准备设计基准图',verb:'比对画面',file:'visual-diff'},
  {kind:'human',name:'人工验收',icon:'user',actor:'工作台用户',duration:0,file:'acceptance'},
];
// Optional skills for the mock catalog.
templates.push(
  {kind:'custom',name:'性能测试',icon:'gauge',actor:'Skill · 性能采样',duration:24,start:'加载性能采样工具',method:'启动帧耗时监控',verb:'采样交互',file:'performance'},
  {kind:'real',name:'浏览器测试',icon:'monitor',actor:'Skill · 浏览器交互',duration:26,start:'启动浏览器',method:'打开预览页面',verb:'执行交互',file:'browser'}
);
const defaultPlan=templates.slice(0,5).map(t=>({
  ...t,id:t.file,skill:t.file,prompt:'',execute:t.kind!=='human',write:t.kind==='code'
}));
const plans=tasks.map(()=>defaultPlan.map(step=>({...step})));
let stages=plans[0], starts=[], last=stages.length-1;
function loadPlan() {
  stages=plans[current];
  last=stages.length-1;
  let total=0;
  starts=stages.map(stage=>{
    const start=total;
    total+=stage.duration;
    return start;
  });
}
const human=i=>stages[i].kind==='human';
const initial = (step,seconds=0,result='',reason='') => ({
  step,seconds,result,notes:reason?{acceptance:reason}:{},paused:false
});
const runs = [
  initial(2,17), initial(1,Math.floor(stages[1].duration*.69),'fail'), initial(last),
  initial(last,0,'pass','已核对退出、重新进入及切换章节的录屏，进度均符合预期。'),
];
let current=0, selected=2, follow=true, tab='logs';
const task=()=>tasks[current];
const run=()=>runs[current];
const labels={pass:'已通过',fail:'未通过',idle:'待执行',pause:'已暂停',run:'执行中',wait:'待验收'};
const note=i=>run().notes[stages[i].id] || '';
function status(index=current) {
  const plan=plans[index], r=runs[index];
  return r.result || (plan[r.step].kind==='human'?'wait':r.paused?'pause':'run');
}
function state(i) {
  return i<run().step?'pass':i>run().step?'idle':status();
}
const pad=n=>String(Math.floor(n)).padStart(2,'0');
const clock=sec=>pad(sec/60)+':'+pad(sec%60);
const dot='<b class="dot"></b>';
const escapeText=str=>str.replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;');

function renderTasks() {
  const q=$('query').value.trim();
  let count=0;
  $('tasks').innerHTML=tasks.map((t,i)=>{
    if(!('#'+t.id+t.title).includes(q)) return '';
    count++;
    const s=status(i);
    return `<button class="task" data-task="${i}" aria-pressed="${i===current}">${t.title}
      <small><code>#${t.id}</code><span class="${s}">${dot}${labels[s]}</span></small></button>`;
  }).join('') || '<p class="empty">没有匹配的任务</p>';
  $('count').textContent=count;
}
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
const nodes=()=>[...document.querySelectorAll('.node')];
function reveal(i) {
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
function renderTrack() {
  const r=run(), s=status();
  $('title').textContent=task().title;
  $('ref').textContent='#'+task().id;
  $('branch').textContent='fix/issue-'+task().id;
  $('commit').textContent=task().commit;
  badge('status',s,s==='run'?'验证中':s==='pass'?'验证完成':labels[s]);
  $('steps').textContent=`${r.step+Number(s==='pass')} / ${stages.length} 已通过`;
  $('toggle').innerHTML= s==='run'?icon('pause')+'暂停演示':s==='pause'?icon('play')+'继续演示':
    s==='wait'?icon('user')+'去验收':icon('locate')+'查看结果';
  $('speed').disabled=!!r.result || human(r.step);
  nodes().forEach((el,i)=>{
    const st=state(i);
    el.className='node '+st;
    el.title=stages[i].name+' · '+roleNames[stages[i].kind]+' · 双击编辑配置'+(i?' · 可拖动排序':' · 固定首位，不可删除');
    el.querySelector('.state').innerHTML=icon(st);
    el.querySelector('small').innerHTML=labels[st]+(!human(i) && st!=='idle'?'<time></time>':'');
    el.querySelector('.fill').hidden=st!=='run' && st!=='pause';
    if(i) el.previousElementSibling.className='edge'+(st==='run'?' live':st==='idle'?'':' connected');
  });
  renderTasks();
  selectNode(selected,follow);
}
function selectNode(i,auto,scroll=true) {
  selected=i;
  follow=auto;
  $('follow').setAttribute('aria-pressed',auto);
  nodes().forEach((n,index)=>n.setAttribute('aria-pressed',i===index));
  if(scroll) reveal(i);
  $('nodeTitle').title=stages[i].name;
  $('nodeTitle').innerHTML=icon(stages[i].icon)+escapeText(stages[i].name);
  badge('nodeStatus',state(i));
  renderTick();
}

function elapsed(i) {
  return i<run().step?stages[i].duration:i===run().step?run().seconds:0;
}
function checks(i) {
  const st=state(i), t=task(), stage=stages[i];
  return t.checks.map((name,j)=>{
    const start=Math.floor(stage.duration*(.16+.27*j));
    const end=Math.floor(stage.duration*(.42+.27*j));
    let s='idle';
    if(st==='pass') s='pass';
    else if(human(i)) s=st;
    else if(st==='fail') s=['pass','fail','idle'][j];
    else if(st!=='idle' && elapsed(i)>=start) s=elapsed(i)>=end?'pass':st;
    const outcome=human(i)?note(i):stage.skill==='visual-diff'?'画面与基准图一致':
      stage.skill==='performance'?`交互耗时 ${[82,105,96][j]} ms，未观察到掉帧`:t.results[j];
    const desc={pass:outcome,fail:human(i)?note(i):t.error,wait:'等待用户确认',idle:'尚未验证',
      run:stage.verb+' · '+t.actions[j],pause:'演示已暂停'}[s];
    return {name,start,end,s,desc};
  });
}
function entries(i) {
  const st=state(i), stage=stages[i];
  if(st==='idle' || (st==='pause' && elapsed(i)===0)) return [];
  if(human(i)) return [[0,st,st==='wait'?'已汇总测试依据，等待人工验收':note(i)]];
  const rows=[[0,'pass',stage.start],[Math.floor(stage.duration*.1),'pass',stage.method+' · '+task().component]];
  checks(i).forEach((c,j)=>{
    if(c.s==='idle') return;
    const done=c.s==='pass'||c.s==='fail';
    rows.push([c.start,done?'pass':c.s,stage.verb+' · '+task().actions[j]]);
    if(done) rows.push([c.end,c.s,c.desc]);
  });
  if(st==='pass') rows.push([stage.duration,'pass',i===last?'报告已保存，验证完成':'报告已保存，交接至'+stages[i+1].name]);
  return rows.filter(([sec])=>sec<=elapsed(i));
}
function files(i) {
  const st=state(i);
  if(st==='idle') return [];
  const lines=entries(i).map(([sec,,text])=>clock(starts[i]+sec)+'  '+text);
  const list=human(i) || !lines.length?[]:[['execution.log',lines.join('\n')]];
  if(st==='pass'||st==='fail') {
    list.push([stages[i].file+'.txt',[
      '#'+task().id+' · '+task().title, 'commit '+task().commit, stages[i].name+' · '+labels[st],'',
      ...checks(i).map(c=>`[${labels[c.s]}] ${c.name}`),
      '',human(i)?note(i):lines.at(-1),
    ].join('\n')]);
  }
  return list;
}
// Match the controls in the configuration drawer, including the fixed first step.
function nodeInfo(i) {
  const step=stages[i], fixed=step.kind==='code', manual=human(i);
  const editable=[], locked=[];
  const option=(label,value,field)=>editable.push(`<button class="property" data-field="${field}">
    <span>${label}</span><b>${escapeText(value)}</b>${icon('arrow')}</button>`);
  const read=(label,value)=>locked.push(`<div class="property"><span>${label}</span><b>${escapeText(value)}</b></div>`);
  option('名称',step.name,'nodeName');
  if(fixed) {
    read('类型',roleNames[step.kind]+' · 必选');
    read('位置','固定首位，不可删除');
    read('基础指令','平台测试 Prompt');
  } else {
    option('类型',roleNames[step.kind],'types');
    option('位置',`第 ${i+1} 位 · 可移动、删除`,'position');
    if(!manual) option('Skill',step.actor.replace('Skill · ',''),'skill');
  }
  option(manual?'验收说明':'补充指令',step.prompt || '未填写','prompt');
  if(!manual) {
    option('执行命令',step.execute?'允许':'关闭','execute');
    if(step.kind==='real') read('文件写入','禁止写入');
    else option('测试写入',step.write?'允许 tests/**':'关闭','write');
    read('仓库读取','必需');
  }
  read('受测版本',task().commit);
  read('验收条件','由任务统一提供');
  return `<div class="properties">
    <section><h3>${icon('pen')}可修改</h3>${editable.join('')}</section>
    <section><h3>${icon('lock')}只读</h3>${locked.join('')}</section>
  </div>`;
}
// Keep running SVG animations alive between clock ticks. Compare the source
// markup because the browser serializes SVG tags differently in innerHTML.
let checkMarkup='', contentMarkup='';
function renderDetails() {
  const i=selected, list=checks(i), report=files(i), st=state(i);
  $('coverage').textContent=list.filter(c=>c.s==='pass').length+' / '+list.length+' 已通过';
  const rows=list.map(c=>`<div class="check ${c.s}">
    <div class="checkTitle"><i class="${c.s}">${icon(c.s)}</i>${c.name}</div>
    <p>${escapeText(human(i) && note(i)?labels[c.s]:c.desc)}</p></div>`).join('');
  if(rows!==checkMarkup) {
    $('checks').innerHTML=rows;
    checkMarkup=rows;
  }
  $('manual').hidden=st!=='wait';
  if(st==='wait' && document.activeElement!==$('reason')) $('reason').value=note(i);
  $('amount').textContent=report.length;
  const empty=text=>`<p class="empty">${text}</p>`;
  let html;
  if(tab==='info') {
    html=nodeInfo(i);
  } else if(tab==='logs') {
    const pending=st==='pause'?'演示已暂停，继续后开始执行':'等待前序节点通过';
    html=entries(i).map(([sec,s,text])=>`<div class="log ${s}"><time>00:${clock(starts[i]+sec)}</time>${icon(s)}<span>${escapeText(text)}</span></div>`).join('') || empty(pending);
  } else if(tab==='io') {
    const output=st==='pass'||st==='fail'?`${labels[st]} · ${report.at(-1)[0]}`:'尚未提交结果';
    const input=i===0?'开发交接':state(i-1)==='pass'?stages[i-1].file+'.txt':'等待'+stages[i-1].name;
    const step=stages[i];
    const access=['读取仓库',step.execute && '执行命令',step.write && '写入 tests/**'].filter(Boolean).join('、');
    html=[['执行角色',step.actor],...(human(i)?[]:[['执行权限',access]]),
      ...(step.prompt?[[human(i)?'验收说明':'补充要求',step.prompt]]:[]),['任务要求',task().title],['受测版本','castloop-app @ '+task().commit],
      ['上游输入',input],['节点输出',output]].map(([key,v])=>`<div class="value"><span>${key}</span>${escapeText(v)}</div>`).join('');
  } else {
    html=report.map(([name],j)=>`<button class="file" data-file="${j}">${icon('file')}${name}<i class="push">${icon('arrow')}</i></button>`).join('') || empty('暂无测试产物');
  }
  if(contentMarkup!==html) {
    const body=$('content');
    const atBottom=body.scrollHeight-body.clientHeight-body.scrollTop<5;
    body.innerHTML=html;
    contentMarkup=html;
    if(tab==='info') body.scrollTop=0;
    else if(atBottom && follow && tab==='logs') body.scrollTop=body.scrollHeight;
  }
}
function renderProgress(r) {
  const fill=$('track').querySelector('.node.run .fill b, .node.pause .fill b');
  if(fill) fill.style.transform='scaleX('+r.seconds/stages[r.step].duration+')';
}
function renderTick() {
  const r=run(), s=status(), active=stages[r.step];
  $('elapsed').textContent='00:'+clock(starts[r.step]+r.seconds);
  nodes().forEach((el,i)=>{
    const time=el.querySelector('time');
    if(time) time.textContent=clock(elapsed(i));
  });
  renderProgress(r);
  $('nodeTime').textContent=!human(selected) && state(selected)!=='idle'?clock(elapsed(selected)):'';
  const text={run:active.name+' · '+entries(r.step).at(-1)?.[2],pause:'演示已暂停在'+active.name,
    wait:active.name+' · 等待用户提交验收依据',pass:'全部节点已通过，验证完成',fail:active.name+'未通过，已停止验证'}[s];
  const activity=$('activity');
  if(activity.textContent!==text) {
    activity.className=s;
    activity.innerHTML=icon(s)+'<span>'+escapeText(text)+'</span>';
  }
  renderDetails();
}
function switchTask(index) {
  current=index;
  loadPlan();
  buildTrack();
  $('notice').hidden=true;
  selected=run().step;
  follow=true;
  $('reason').value=note(selected);
  $('reason').setCustomValidity('');
  renderTrack();
  closeMenu();
}
function advance(dt) {
  const r=run();
  if(status()!=='run') return;
  const before=Math.floor(r.seconds);
  r.seconds+=dt;
  const fails=task().failedNode===stages[r.step].id;
  const duration=stages[r.step].duration;
  const finish=fails?Math.floor(duration*.69):duration;
  if(r.seconds>=finish) {
    if(fails) {
      r.seconds=finish;
      r.result='fail';
    } else if(r.step===last) {
      r.seconds=finish;
      r.result='pass';
    } else {
      r.seconds=0;
      r.step++;
    }
    if(follow) selected=r.step;
    renderTrack();
    if(!r.result) animateHandoff(r.step);
  } else if(Math.floor(r.seconds)!==before) renderTick();
  else renderProgress(r);
}
function decide(result) {
  if(status()!=='wait') return;
  const reason=$('reason').value.trim();
  if(!reason) {
    $('reason').setCustomValidity('请填写人工验收依据');
    $('reason').reportValidity();
    return;
  }
  const r=run();
  r.notes[stages[r.step].id]=reason;
  if(result==='pass' && r.step<last) {
    r.step++;
    r.seconds=0;
    r.paused=false;
    selected=r.step;
    follow=true;
    animateHandoff(r.step);
  } else r.result=result;
  setTab('logs');
  renderTrack();
}
function setTab(next) {
  tab=next;
  document.querySelectorAll('[data-tab]').forEach(b=>b.setAttribute('aria-pressed',b.dataset.tab===tab));
  renderDetails();
}
function closeMenu() {
  document.body.classList.remove('show');
  $('scrim').hidden=true;
}
function expand(value) {
  document.body.classList.toggle('expanded',value);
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
  if(document.body.classList.contains('expanded')) return openEditor(selected);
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
$('follow').onclick=()=>selectNode(follow?selected:run().step,!follow);
$('restart').onclick=()=>{
  runs[current]=initial(0);
  switchTask(current);
  setTab('logs');
};
$('toggle').onclick=()=>{
  const r=run();
  if(r.result || human(r.step)) {
    selectNode(r.step,true);
    setTab('logs');
    if(!r.result) $('reason').focus();
    else $('nodeTitle').scrollIntoView({block:'nearest'});
  } else {
    if(r.paused && !follow) { selected=r.step; follow=true; }
    $('notice').hidden=true;
    r.paused=!r.paused;
    renderTrack();
  }
};
document.querySelectorAll('[data-tab]').forEach(b=>b.onclick=()=>setTab(b.dataset.tab));
$('content').onclick=e=>{
  const field=e.target.closest('[data-field]')?.dataset.field;
  if(field) {
    openEditor(selected);
    const control=field==='types'?$('types').querySelector(':checked'):$(field);
    control.focus({preventScroll:true});
    control.scrollIntoView({block:'nearest'});
    return;
  }
  const el=e.target.closest('[data-file]');
  if(!el) return;
  const [name,text]=files(selected)[Number(el.dataset.file)];
  $('filename').textContent=name;
  $('report').textContent=text;
  $('preview').showModal();
};
$('dismiss').onclick=()=>$('preview').close();
$('reason').oninput=()=>{$('reason').setCustomValidity('');run().notes[stages[selected].id]=$('reason').value;};
$('approve').onclick=()=>decide('pass');
$('reject').onclick=()=>decide('fail');
$('theme').onclick=()=>{
  const dark=document.documentElement.classList.toggle('dark');
  $('theme').innerHTML=icon(dark?'sun':'moon');
};
$('menu').onclick=()=>{
  if(innerWidth>1050) document.body.classList.toggle('collapsed');
  else {
    document.body.classList.add('show');
    $('scrim').hidden=false;
  }
  reveal(selected);
};
$('scrim').onclick=$('closeMenu').onclick=closeMenu;
$('expand').onclick=()=>expand(!document.body.classList.contains('expanded'));
document.addEventListener('keydown',e=>{
  if(e.key==='Escape' && !$('preview').open) {closeMenu();expand(false);}
});
window.addEventListener('resize',()=>{closeMenu();reveal(selected);});
// Editing a task never mutates the shared template or any other task's plan.
let editing=null, serial=0, noticeTimer, dragging=null;
function notify(message) {
  clearTimeout(noticeTimer);
  $('notice').textContent=message;
  $('notice').hidden=false;
  noticeTimer=setTimeout(()=>$('notice').hidden=true,3400);
}
function commitPlan(next,focus) {
  let shared=0;
  while(shared<next.length && next[shared]===stages[shared]) shared++;
  if(shared===next.length && shared===stages.length) return;
  const old=run();
  // Only an identical, ordered prefix can retain its prior evidence.
  const passed=old.step+Number(old.result==='pass');
  const resume=Math.min(shared,passed,next.length-1);
  const unaffected=resume===old.step && shared>old.step && old.result!=='pass';
  const updated=unaffected?old:initial(resume);
  if(!unaffected) {
    for(const step of next.slice(0,resume)) {
      if(step.kind==='human') updated.notes[step.id]=old.notes[step.id];
    }
  }
  updated.paused=true;
  plans[current]=next;
  runs[current]=updated;
  switchTask(current);
  if(focus!==resume) selectNode(focus,false);
  const message={fail:'验证仍被失败节点阻断',wait:'等待人工验收',pause:'演示已暂停，可以继续'}[status()];
  notify(`#${task().id} 已更新 · 保留 ${resume} 个已通过节点 · ${message}`);
}
function updateKind(kind,skill) {
  const manual=kind==='human', fixed=kind==='code';
  $('typeLabel').innerHTML=roleTag(kind);
  $('fixed').hidden=!fixed;
  $('types').hidden=fixed;
  for(const radio of document.querySelectorAll('#types input')) radio.checked=radio.value===kind;
  $('permissions').hidden=manual;
  $('skillField').hidden=manual || fixed;
  $('promptLabel').textContent=manual?'验收说明':'补充 Prompt';
  const choices=templates.filter(t=>t.kind===kind);
  $('skill').replaceChildren(...choices.map(t=>new Option(t.actor.replace('Skill · ',''),t.file)));
  $('skill').value=skill || (kind==='custom'?'performance':choices[0].file);
  $('write').disabled=kind==='real';
  $('writeLock').hidden=!$('write').disabled;
  $('write').checked=fixed;
  $('execute').checked=!manual;
  proposeName();
}
function proposeName() {
  const template=templates.find(t=>t.file===$('skill').value);
  if(!editing.named) {
    let name=template.name, suffix=2;
    while(editing.rest.some(s=>s.name===name)) name=template.name+' '+suffix++;
    $('nodeName').value=name;
  }
  $('nodeName').setCustomValidity('');
}
function openEditor(index,adding=false) {
  const step=adding?null:stages[index];
  const rest=stages.filter((_,i)=>adding || i!==index);
  editing={step,rest,named:!adding};
  $('editorTitle').textContent=adding?'添加节点':'节点配置';
  $('scope').textContent='#'+task().id;
  $('save').textContent=adding?'添加节点':'保存配置';
  $('remove').hidden=adding || index===0;
  $('positionField').hidden=index===0;
  $('position').replaceChildren(...rest.map((s,i)=>new Option(
    s.name+'  →  '+(rest[i+1]?.name || '流程末尾'),i+1
  )));
  $('position').value=String(index);
  updateKind(step?.kind || 'custom',step?.skill);
  if(step) {
    $('nodeName').value=step.name;
    $('execute').checked=step.execute;
    $('write').checked=step.write;
  }
  $('prompt').value=step?.prompt || '';
  $('impact').textContent='仅修改当前任务。保存后保留顺序和配置未变的前置节点结果，从受影响处重新验证。权限仅用于界面演示。';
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
  const base=templates.find(t=>t.file===$('skill').value);
  const config={name,skill:base.file,prompt:$('prompt').value.trim(),
    execute:$('execute').checked,write:$('write').checked};
  const id=step?.id || 'step-'+(++serial);
  const same=step && Object.keys(config).every(key=>config[key]===step[key]);
  const value=same?step:{...base,...config,id,file:step?.file || base.file+'-'+serial};
  const next=rest.slice();
  next.splice(pos,0,value);
  $('editor').close();
  commitPlan(next,pos);
};
$('add').onclick=()=>openEditor(selected+1,true);
$('edit').onclick=()=>openEditor(selected);
$('closeEditor').onclick=$('cancel').onclick=()=>$('editor').close();
$('remove').onclick=()=>{
  $('removeHint').textContent=`从任务 #${task().id} 移除「${editing.step.name}」？后续节点需要重新验证。`;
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

function clearDrag() {
  nodes().forEach(el=>el.classList.remove('dragging','drop-left','drop-right'));
  dragging=null;
}
const track=$('track');
track.ondragstart=e=>{
  const node=e.target.closest('.node');
  if(!node || node.dataset.index==='0') return e.preventDefault();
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

switchTask(0);
let previous;
document.addEventListener('visibilitychange',()=>{previous=undefined;});
function playbackFrame(now) {
  if(previous!==undefined && !document.hidden && !$('preview').open && !$('editor').open && !dragging) {
    advance(Math.min(1,(now-previous)/1000)*Number($('speed').value));
  }
  previous=now;
  requestAnimationFrame(playbackFrame);
}
requestAnimationFrame(playbackFrame);
