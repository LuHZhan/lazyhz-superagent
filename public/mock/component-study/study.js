const $=id=>document.getElementById(id);
const tasks=[
 {id:'SA-226',title:'读档后，角色回到了上一场景',state:'waiting',label:'等待回复'},
 {id:'SA-223',title:'排查重复出现的场景切换动画',state:'running',label:'执行中'},
 {id:'SA-219',title:'重新生成资源清单',state:'failed',label:'失败'},
 {id:'SA-217',title:'核对昨晚中断的构建记录',state:'waiting',label:'待核对'},
 {id:'SA-214',title:'修复深色主题下的字幕对比度',state:'completed',label:'本轮完成'}
];
const conversations=new Map(tasks.map((t,i)=>[t.id,i===0?[
 {role:'user',text:'在码头存档，重新进入后角色回到了旅馆门口。',time:'14:15'},
 {role:'assistant',text:'我想先确认读档路径。你是从标题页选择「继续游戏」，还是在游戏内打开存档列表？',time:'14:16'},
 {role:'user',text:'从标题页继续，游戏内读档暂时没有遇到。',time:'14:17'},
 {role:'assistant',text:'收到。这个存档是在切换到码头之后立刻保存的，还是等角色移动后才保存的？',time:'14:17'}
]:[{role:'assistant',text:t.state==='running'?'正在比对场景切换的事件顺序，检查动画触发位置。':t.state==='failed'?'读取资源目录时发生超时。请确认目录可以访问后再继续。':t.state==='completed'?'样例对比已完成。暗场沿用浅色字幕，并加一层半透明底色。':'执行连接已中断，原会话的结果待核对。',time:'14:12'}]]));
let selected=tasks[0],filter='all',tab='summary',eventIndex=3;
const firstEvents=[
 {kind:'worker',name:'核对复现路径',sub:'Worker 消息 · 已完成',time:'14:16',text:'请确认读档入口，以及切换场景后保存存档的时机。'},
 {kind:'user',name:'收到用户答复',sub:'从标题页继续游戏',time:'14:17',text:'从标题页继续，游戏内读档暂时没有遇到。'},
 {kind:'tool',name:'读取场景恢复逻辑',sub:'src / story / restore.ts',time:'14:17',text:'已读取 restore.ts，确认角色位置恢复发生在场景初始化之后。'},
 {kind:'worker',name:'发现位置覆盖路径',sub:'Worker 消息 · 合并 34 条事件',time:'14:18',text:'已核对存档记录，角色位置在场景切换后被覆盖。\n\n下一步需要检查加载顺序，确认初始化完成后是否再次应用了场景默认位置。'}
];
function el(tag,text,cls){const e=document.createElement(tag);if(text)e.textContent=text;if(cls)e.className=cls;return e}

const traceData = new Map(tasks.map((t,i)=>[t.id,i===0?firstEvents:[
 {kind:'router',name:'分派任务',sub:t.id+' · '+t.title,time:'14:10',text:'Router 已将这项任务分派给 Codex Worker。'},
 {kind:'worker',name:'开始分析',sub:t.title,time:'14:11',text:'正在读取任务描述与相关工作区文件。'},
 {kind:t.state==='failed'?'error':'worker',name:t.state==='failed'?'读取失败':t.state==='completed'?'本轮完成':t.state==='running'?'正在执行':'等待核对',sub:conversations.get(t.id)[0].text,time:'14:12',text:conversations.get(t.id)[0].text}
]]));
firstEvents.unshift({kind:'router',name:'分派给 Codex Worker',sub:'Router · 完成 · 524 ms',time:'14:15',text:'已识别存档与场景恢复问题，交由 Codex Worker 分析。'});
firstEvents.push({kind:'user',name:'等待补充信息',sub:'请确认切换场景后的存档时机',time:'14:18',text:'等待用户答复。等待时间包含阅读、思考及编辑活动。'});
let events=traceData.get(selected.id),traceVisible=false;
const projects=['游戏客户端','游戏客户端','资源管线','资源管线','界面与体验'];
const drafts=new Map();
function listTasks(){
 $('tasks').replaceChildren();
 for(const project of [...new Set(projects)]){
  const matches=tasks.filter((t,i)=>projects[i]===project&&(t.id+t.title).toLowerCase().includes($('task-search').value.toLowerCase()));
  if(!matches.length)continue;
  let heading=el('div',project,'project-group');heading.append(el('span',String(matches.length)));$('tasks').append(heading);
  for(const t of matches){
   let b=el('button',null,'task');b.setAttribute('aria-current',String(t.id===selected.id));b.title=t.title;b.append(el('span',t.title,'task-title'));
   let meta=el('span',null,'task-meta');meta.append(el('span',null,'status-dot '+t.state),el('span',t.id,'mono'),el('span',t.label));b.append(meta);
   b.onclick=()=>{
    drafts.set(selected.id,input.value);selected=t;events=traceData.get(t.id);eventIndex=events.length-1;
    $('task-details').hidden=true;$('details-button').setAttribute('aria-expanded','false');filter='all';$('event-search').value='';$('filter-button').textContent='全部类型 ⌄';
    document.querySelector('.app').classList.remove('show-tasks');screen('chat');
    input.value=drafts.get(t.id)||'';input.oninput();document.querySelector('.inspector').hidden=true;
    renderChat();listTasks();renderEvents();detail();syncTrace();document.querySelector('.conversation').scrollTop=0;
   };$('tasks').append(b);
  }
 }
 if(!$('tasks').children.length)$('tasks').append(el('p','没有匹配的任务','result-note'));
}
function syncTrace(){
 const i=tasks.indexOf(selected),project=projects[i];
 $('trace-task').textContent=selected.id;$('trace-state').textContent=selected.label;
 $('trace-dot').className='status-dot '+selected.state;
 $('trace-elapsed').textContent=i===0?'6m 41s':i===1?'1m 12s':i===2?'8s':i===3?'2m 03s':'24s';
 $('trace-turns').textContent=i===0?'3 个 Turn':'1 个 Turn';$('raw-count').textContent=i===0?'389 条事件':(events.length*7)+' 条事件';
 $('chat-project').textContent='CODING · '+project;$('crumb').textContent=project;
 $('details-project').textContent=project;$('details-scope').textContent=selected.title;
 $('example-file').hidden=i!==0;$('file-note').textContent=i===0?'此处使用样例附件信息。':'这项样例任务暂无附件。';
 $('session-label').textContent='SESSION '+['8f3a','2c71','a90b','54d2','b637'][i];

}
function renderChat(){
 $('task-title').textContent=selected.title;$('issue').textContent=selected.id;$('status').textContent=selected.label;$('status').dataset.state=selected.state;
 $('messages').replaceChildren();
 conversations.get(selected.id).forEach((m,index)=>{
  let article=el('article',null,'message '+m.role);article.dataset.message=index;
  let time=el('time',m.time);
  if(m.role==='assistant'){let by=el('div',null,'byline'),img=new Image();img.src='../../favicon.svg';img.alt='';by.append(img,el('span','SuperAgent'),time);article.append(by)}
  article.append(el('div',m.text,'body'));if(m.role==='user')article.append(time);
  if(m.role==='assistant'&&index===1&&selected.id==='SA-226'){
   const steps=el('details',null,'tool-steps'),summary=el('summary','检查工作区');summary.append(el('span','2 个步骤 · 1.2s'));steps.append(summary);
   for(const [name,event] of [['读取场景恢复逻辑',3],['核对位置覆盖路径',4]]){
    let step=el('div',null,'tool-step'),link=el('button',name);link.type='button';link.onclick=()=>selectTraceEvent(event,true);step.append(link,el('span','已完成'));steps.append(step);
   }article.append(steps);
  }
  $('messages').append(article);
 });
 $('reply-hint').textContent=selected.state==='waiting'?'SA 需要你补充信息':selected.label+' · 可以继续补充信息';
}
function setTrace(open){
 traceVisible=open;
 $('chat').hidden=open;$('trace').hidden=!open;
 document.querySelector('main').dataset.module=open?'trace':'chat';
 document.querySelectorAll('[data-screen]').forEach(button=>{
  const active=(button.dataset.screen==='trace')===open;
  button.setAttribute('aria-selected',String(active));button.tabIndex=active?0:-1;
 });
 if(open){document.querySelector('.inspector').hidden=false;detail()}
}
function screen(name){setTrace(name==='trace')}
$('back-to-chat').onclick=()=>document.querySelector('.app').classList.remove('show-tasks');
for(const button of document.querySelectorAll('[data-screen]')){
 button.onkeydown=e=>{
  if(!['ArrowLeft','ArrowRight','Home','End'].includes(e.key))return;
  e.preventDefault();
  const next=e.key==='Home'?'chat':e.key==='End'?'trace':button.dataset.screen==='chat'?'trace':'chat';
  screen(next);$('module-'+next).focus();
 };
}
function selectTraceEvent(i,reveal=false){
 eventIndex=i;if(reveal)setTrace(true);document.querySelector('.inspector').hidden=false;renderEvents();detail();
}
$('close-event').onclick=()=>document.querySelector('.inspector').hidden=true;
document.querySelectorAll('[data-screen]').forEach(b=>b.onclick=()=>screen(b.dataset.screen));
$('task-search').oninput=listTasks;
$('theme').onclick=()=>{let light=document.documentElement.dataset.theme!=='light';document.documentElement.dataset.theme=light?'light':'dark';$('theme').textContent=light?'切换深色':'切换浅色'};
function showDetails(open){$('task-details').hidden=!open;$('details-button').setAttribute('aria-expanded',String(open));if(!open)$('details-button').focus()}
$('details-button').onclick=()=>showDetails($('task-details').hidden);$('close-details').onclick=()=>showDetails(false);
$('mobile-tasks').onclick=()=>document.querySelector('.app').classList.add('show-tasks');
let input=document.querySelector('textarea'),send=document.querySelector('#reply button');
input.oninput=()=>send.disabled=!input.value.trim();
$('reply').onsubmit=e=>{e.preventDefault();if(!input.value.trim())return;const messages=conversations.get(selected.id);messages.push({role:'user',text:input.value.trim(),time:'刚刚'},{role:'assistant',text:'已收到补充信息。这里展示模拟回复，正式任务尚未执行。',time:'刚刚'});input.value='';send.disabled=true;drafts.delete(selected.id);events.push({kind:'user',name:'收到补充信息',sub:messages.at(-2).text,time:'刚刚',text:messages.at(-2).text});eventIndex=events.length-1;renderChat();renderEvents();syncTrace();if($('follow').getAttribute('aria-pressed')==='true')$('events').lastElementChild.scrollIntoView({block:'nearest'});$('messages').lastElementChild.scrollIntoView({block:'nearest'})};
input.onkeydown=e=>{if(e.key==='Enter'&&(e.ctrlKey||e.metaKey)){e.preventDefault();$('reply').requestSubmit()}};
function renderEvents(){ $('events').replaceChildren(el('div',(selected.id==='SA-226'?'TURN 01 — 03':'TURN 01')+' · '+selected.id,'turn-label'));let count=0;events.forEach((ev,i)=>{if(filter!=='all'&&filter!==ev.kind||!(ev.name+ev.sub+ev.text).includes($('event-search').value))return;count++;let b=el('button',null,'event');b.setAttribute('aria-pressed',String(i===eventIndex));let name=el('span',ev.name,'event-name');name.append(el('span',ev.sub,'event-sub'));b.append(el('span',null,'status-dot '+(ev.kind==='worker'?'running':ev.kind==='error'?'failed':ev.kind==='user'?'waiting':'completed')),name,el('time',ev.time));b.onclick=()=>selectTraceEvent(i);$('events').append(b)});if(!count)$('events').append(el('p','没有匹配的记录','result-note'));$('event-count').textContent=count+' 条'}
function detail(){const ev=events[eventIndex];$('detail-kind').textContent=ev.kind.toUpperCase();$('detail-title').textContent=ev.name;$('detail-meta').textContent=ev.time+' · '+selected.id+' · '+$('session-label').textContent;$('event-detail').replaceChildren();if(tab==='summary'){let p=el('p',ev.text);p.style.whiteSpace='pre-wrap';$('event-detail').append(p,el('p','示例记录 · 原始事件可在右侧标签中查看','result-note'))}else $('event-detail').append(el('pre',tab==='raw'?JSON.stringify({sessionId:$('session-label').textContent,turnId:selected.id==='SA-226'?'03':'01',itemId:'item-'+eventIndex,kind:ev.kind,text:ev.text},null,2):ev.kind==='tool'?'read_file("src/story/restore.ts")\n\n// 返回内容节选\nawait initializeScene(sceneId);\napplySavedPosition(save.position);':ev.text))}
document.querySelectorAll('[data-tab]').forEach(b=>{b.onclick=()=>{tab=b.dataset.tab;document.querySelectorAll('[data-tab]').forEach(x=>{x.setAttribute('aria-selected',String(x===b));x.tabIndex=x===b?0:-1});detail()};b.onkeydown=e=>{const tabs=[...document.querySelectorAll('[data-tab]')],i=tabs.indexOf(b);if(['ArrowLeft','ArrowRight','Home','End'].includes(e.key)){e.preventDefault();const next=e.key==='Home'?0:e.key==='End'?2:(i+(e.key==='ArrowRight'?1:2))%3;tabs[next].focus();tabs[next].click()}}});
function menu(open){$('filter-menu').hidden=!open;$('filter-button').setAttribute('aria-expanded',String(open));if(open)$('filter-menu').querySelector('button').focus()}
$('filter-button').onclick=()=>menu($('filter-menu').hidden);
document.querySelectorAll('[data-filter]').forEach(b=>b.onclick=()=>{filter=b.dataset.filter;$('filter-button').textContent=b.textContent+' ⌄';menu(false);$('filter-button').focus();renderEvents()});
document.addEventListener('click',e=>{if(!e.target.closest('.menu-wrap'))menu(false)});
document.addEventListener('keydown',e=>{if(e.key==='Escape'){menu(false);if(!$('task-details').hidden)showDetails(false)}});
$('event-search').oninput=renderEvents;
$('follow').onclick=()=>{let on=$('follow').getAttribute('aria-pressed')!=='true';$('follow').setAttribute('aria-pressed',String(on));$('follow').textContent=on?'暂停跟随':'恢复跟随'};
listTasks();renderChat();renderEvents();detail();syncTrace();
let previousKey='',previousAt=0;
document.addEventListener('keydown',e=>{
 if(e.target.matches('input,textarea')||e.ctrlKey||e.metaKey||e.altKey)return;
 if(e.key==='/'){e.preventDefault();document.querySelector('.app').classList.add('show-tasks');$('task-search').focus()}
 if(previousKey==='g'&&Date.now()-previousAt<900&&['t','e'].includes(e.key)){e.preventDefault();screen(e.key==='t'?'chat':'trace')}
 previousKey=e.key;previousAt=Date.now();
});
