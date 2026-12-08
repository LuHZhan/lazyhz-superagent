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
let selected=tasks[0];
function el(tag,text,cls){const e=document.createElement(tag);if(text)e.textContent=text;if(cls)e.className=cls;return e}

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
    drafts.set(selected.id,input.value);selected=t;
    $('task-details').hidden=true;$('details-button').setAttribute('aria-expanded','false');
    document.querySelector('.app').classList.remove('show-tasks');screen('chat');
    input.value=drafts.get(t.id)||'';input.oninput();
    renderChat();listTasks();syncTaskContext();document.querySelector('.conversation').scrollTop=0;
   };$('tasks').append(b);
  }
 }
 if(!$('tasks').children.length)$('tasks').append(el('p','没有匹配的任务','result-note'));
}
function syncTaskContext(){
 const i=tasks.indexOf(selected),project=projects[i];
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
   const steps=el('details',null,'tool-steps'),summary=el('summary','检查工作区');summary.append(el('span','2 个步骤 · 35 秒'));steps.append(summary);
   for(const name of ['读取场景恢复逻辑','核对位置覆盖路径']){
    const step=el('div',null,'tool-step');
    step.append(el('span',name),el('span','已完成'));
    steps.append(step);
   }
   article.append(steps);
  }
  $('messages').append(article);
 });
 $('reply-hint').textContent=selected.state==='waiting'?'SA 需要你补充信息':selected.label+' · 可以继续补充信息';
}
function setTrace(open){
 $('chat').hidden=open;$('trace').hidden=!open;
 document.querySelector('main').dataset.module=open?'trace':'chat';
 if(open)document.querySelector('.app').classList.remove('show-tasks');
 document.querySelectorAll('[data-screen]').forEach(button=>{
  const active=(button.dataset.screen==='trace')===open;
  button.setAttribute('aria-selected',String(active));button.tabIndex=active?0:-1;
 });
 if(open&&!$('task-details').hidden){
  $('task-details').hidden=true;
  $('details-button').setAttribute('aria-expanded','false');
 }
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
document.querySelectorAll('[data-screen]').forEach(b=>b.onclick=()=>screen(b.dataset.screen));
$('task-search').oninput=listTasks;
$('theme').onclick=()=>{let light=document.documentElement.dataset.theme!=='light';document.documentElement.dataset.theme=light?'light':'dark';$('theme').textContent=light?'切换深色':'切换浅色'};
function showDetails(open){$('task-details').hidden=!open;$('details-button').setAttribute('aria-expanded',String(open));if(!open)$('details-button').focus()}
$('details-button').onclick=()=>showDetails($('task-details').hidden);$('close-details').onclick=()=>showDetails(false);
$('mobile-tasks').onclick=()=>document.querySelector('.app').classList.add('show-tasks');
let input=document.querySelector('textarea'),send=document.querySelector('#reply button');
input.oninput=()=>send.disabled=!input.value.trim();
$('reply').onsubmit=e=>{
 e.preventDefault();
 if(!input.value.trim())return;
 const messages=conversations.get(selected.id);
 messages.push({role:'user',text:input.value.trim(),time:'刚刚'},
  {role:'assistant',text:'已收到补充信息。这里展示模拟回复，正式任务尚未执行。',time:'刚刚'});
 input.value='';
 send.disabled=true;
 drafts.delete(selected.id);
 renderChat();
 $('messages').lastElementChild.scrollIntoView({block:'nearest'});
};
input.onkeydown=e=>{if(e.key==='Enter'&&(e.ctrlKey||e.metaKey)){e.preventDefault();$('reply').requestSubmit()}};
document.addEventListener('keydown',e=>{
 if(e.key==='Escape'&&!$('task-details').hidden)showDetails(false);
});
listTasks();renderChat();syncTaskContext();
let previousKey='',previousAt=0;
document.addEventListener('keydown',e=>{
 if(e.target.matches('input,textarea')||e.ctrlKey||e.metaKey||e.altKey)return;
 if(e.key==='/'){e.preventDefault();screen('chat');document.querySelector('.app').classList.add('show-tasks');$('task-search').focus()}
 if(previousKey==='g'&&Date.now()-previousAt<900&&['t','e'].includes(e.key)){e.preventDefault();screen(e.key==='t'?'chat':'trace')}
 previousKey=e.key;previousAt=Date.now();
});
