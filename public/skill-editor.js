// 工作台只提交声明式控件和动作，设备工具由 SA 按授权派生。
const actions={
  find_element:'查找控件',read_visibility:'读取可见性',read_position:'读取位置',wait_until_visible:'等待出现',
  check_visibility:'在容器中检查可见性',tap_element:'点击控件',open_dialog:'打开弹层',
  tap_outside:'点击弹层外部',swipe_down:'下滑收起',open_item_and_return:'打开详情再返回',
  press_back:'确认控件后返回',back:'返回原页面',tap:'按坐标点击',swipe:'按坐标滑动'
};
const links={
  open_dialog:['entry','弹层','打开入口'],tap_outside:['outside','弹层','外部遮罩'],
  swipe_down:['handle','弹层','拖动区域'],open_item_and_return:['detail','列表项','详情标记'],
  check_visibility:['container','控件','所在容器']
};
const tools={device_ui_tree:'界面树',device_screenshot:'截图',device_status:'设备状态',
  device_logs:'设备日志',device_action:'手势（仅 VaC 驱动）'};
const optional=['device_status','device_screenshot','device_logs'];
const names=(keys,dict)=>keys.map(k=>dict[k]||k).join('、')||'无';
const checked=on=>on?'checked':'';

export function skillDetails(skill,escape){
  const vac=skill.vac;
  const line=(key,val)=>`<dt>${key}</dt><dd>${escape(val)}</dd>`;
  const info=line('名称',skill.name)+line('适用角色',skill.roles.map(r=>r==='real_test'?'真实测试':'自定义 Agent').join('、'));
  if(!vac) return info+line('设备工具',names(skill.tools,tools))+line('测试说明',skill.body);
  const controls=Object.entries(vac.targets).map(([key,spec])=>{
    const references=Object.values(links).filter(([field])=>spec[field]).map(([field,,label])=>label+' → '+spec[field]);
    return [key+' · '+(spec.id?'resource-id':'content-desc')+' = '+(spec.id||spec.description),...references].join('\n');
  }).join('\n\n');
  return info+line('应用包名',vac.package)+line('页面标记',vac.screen)+line('控件与关联',controls)+
    line('允许的动作',names(vac.actions,actions))+(vac.region?line('坐标范围',vac.region.join('，')):'')+
    line('设备工具',names(skill.tools,tools))+line('测试说明',skill.body);
}

function permissions(before,after,escape){
  const summary=[];
  for(const [key,caption,map] of [['actions','动作',actions],['tools','设备工具',tools]]){
    const old=(key==='actions'?before?.vac?.actions:before?.tools)||[];
    const now=(key==='actions'?after.vac?.actions:after.tools)||[];
    for(const [title,from,to] of [['新增',now,old],['移除',old,now]]){
      const diff=from.filter(v=>!to.includes(v));
      if(diff.length) summary.push(title+caption+'　'+names(diff,map));
    }
  }
  if(before?.vac){
    for(const [field,label] of [['package','应用包名'],['screen','页面标记'],['region','坐标范围']]){
      const was=before.vac[field],next=after.vac?.[field];
      if(String(was)!==String(next)) summary.push(label+'　'+(was||'未设置')+' → '+(next||'未设置'));
    }
    const old=before.vac.targets, now=after.vac?.targets||{};
    for(const name of new Set([...Object.keys(old),...Object.keys(now)])){
      const signature=spec=>JSON.stringify(Object.entries(spec||{}).sort());
      if(signature(old[name])!==signature(now[name]))
        summary.push((!Object.hasOwn(old,name)?'新增':!Object.hasOwn(now,name)?'移除':'修改')+'控件　'+name);
    }
  }
  if(before && before.enabled!==after.enabled) summary.push(after.enabled?'重新启用 Skill':'停用 Skill，已有引用会保留');
  return summary.length?summary.map(escape).join('<br>'):'设备授权无变化';
}

export function editSkill({modal,api,escape,option,id='',skill,role,refs=[],onSaved}){
  const create=!id, vac=skill?.vac;
  const initial=role||(skill?.roles.includes('real_test')?'real_test':skill?.roles[0])||'real_test';
  const choices=(dict,group,selected)=>Object.entries(dict).map(([k,label])=>
    `<label><input type="checkbox" name="${group}" value="${k}" ${checked(selected?.includes(k))}> ${label}</label>`).join('');
  const form=modal(create?'新建 Skill':'编辑 Skill',`
    <div class="skill-editor">
      ${refs.length?`<div class="resource-refs">直接引用 · ${refs.length}<p>${refs.map(escape).join('<br>')}</p></div>`:''}
      <div class="skill-pair">
        <label>Skill ID<input name="id" ${create?'':'readonly'} maxlength="80" required value="${escape(id)}" placeholder="例如 chapter-dialog"></label>
        <label>适用角色<select name="role" ${!create||role?'disabled':''}>${option('real_test','真实测试（VaC）',initial)}${option('custom','自定义 Agent',initial)}</select></label>
      </div>
      <label>Skill 名称<input name="name" required value="${escape(skill?.name)}" placeholder="例如 章节详情弹层验证"></label>
      <label>测试说明<textarea name="body" rows="4" required placeholder="写明测试前提、操作步骤和需要保留的证据">${escape(skill?.body)}</textarea></label>
      <fieldset data-vac>
        <h3>应用与控件</h3>
        <label>Android 应用包名<input name="package" required value="${escape(vac?.package)}" placeholder="com.example.reader"></label>
        <small>按 Android 界面树填写。将原页面上始终可见的控件设为页面标记，供 VaC 确认当前页面。</small>
        <div class="skill-targets"></div>
        <button type="button" data-add-target>＋ 添加控件</button>
        <h3>授权动作</h3>
        <small>只勾选本次测试需要的动作。点击遮罩、下滑等动作需要关联控件。</small>
        <div class="skill-checks">${choices(actions,'action',vac?.actions)}</div>
        <div data-bindings></div>
        <fieldset data-region>
          <strong>坐标授权区域 · 像素</strong>
          <div class="skill-area">${['左','上','右','下'].map((s,i)=>`<label>${s}<input type="number" name="region" min="0" max="16384" required value="${escape(vac?.region?.[i])}"></label>`).join('')}</div>
        </fieldset>
        <h3>附加观察权限</h3>
        <div class="skill-checks">${choices(Object.fromEntries(optional.map(k=>[k,tools[k]])),'observation',skill?.tools)}</div>
        <small>界面树用于核验，默认开启。勾选操作类动作后，只有 VaC 驱动可以执行手势。</small>
      </fieldset>
      <fieldset data-custom-tools>
        <h3>设备观察权限</h3>
        <div class="skill-checks">${choices(Object.fromEntries(['device_ui_tree',...optional].map(k=>[k,tools[k]])),'customObservation',skill?.tools)}</div>
        <small>只勾选需要的工具。连续使用同一设备、服务和应用时保留当前页面。自定义 Agent 不能点击或滑动。</small>
      </fieldset>
      <label class="skill-enable"><input type="checkbox" name="enabled" ${checked(skill?.enabled!==false)}> 启用此 Skill</label>
    </div>
    <section class="skill-review" hidden></section>`,submit,'预览授权');
  const dialog=form.closest('dialog'), heading=form.querySelector('h2');
  const title=heading.textContent, editor=form.querySelector('.skill-editor'), review=form.querySelector('.skill-review');
  const cancel=form.querySelector('footer [type=button]'), primary=form.querySelector('[type=submit]');
  const fields=form.elements, device=form.querySelector('[data-vac]');
  const targets=form.querySelector('.skill-targets'), bindingBox=form.querySelector('[data-bindings]');
  const region=form.querySelector('[data-region]');
  const selected=key=>Array.from(form.querySelectorAll('input[name="'+key+'"]:checked'),e=>e.value);
  const rows=()=>Array.from(targets.children);
  const alias=row=>row.querySelector('[name=alias]').value.trim();
  let sequence=0, pending=null;

  function updateOptions(){
    for(const sel of bindingBox.querySelectorAll('select')){
      const current=sel.value;
      sel.innerHTML=option('','请选择控件',current)+rows().map((row,i)=>
        option(row.dataset.uid,alias(row)||('控件 '+(i+1)),current)).join('');
    }
  }
  function addTarget(name='',spec={}){
    const row=document.createElement('div');
    row.className='skill-target';
    row.dataset.uid=String(++sequence);
    row.innerHTML=`<div class="settings-line"><label><input type="radio" name="screen" value="${sequence}" ${checked(name===vac?.screen || (!vac && !targets.children.length))} required> 页面标记</label>
      <button type="button" data-remove>移除</button></div>
      <div class="skill-pair"><label>控件名称<input name="alias" required maxlength="100" value="${escape(name)}" placeholder="例如 弹层"></label>
      <label>定位方式<select name="selector">${option('id','resource-id',spec.id?'id':'')}${option('description','content-desc',spec.description?'description':'')}</select></label></div>
      <label>定位值<input name="locator" required value="${escape(spec.id||spec.description)}" placeholder="填入界面树中的完整标识或描述"></label>`;
    targets.append(row);
    row.querySelector('[name=alias]').oninput=updateOptions;
    row.querySelector('[data-remove]').onclick=()=>{
      if(targets.children.length===1) return;
      row.remove();updateOptions();
      if(targets.children.length===1) targets.querySelector('[data-remove]').hidden=true;
    };
    targets.querySelector('[data-remove]').hidden=targets.children.length===1;
    updateOptions();
    return row;
  }
  const byAlias=name=>rows().find(r=>alias(r)===name)?.dataset.uid;
  for(const [key,spec] of Object.entries(vac?.targets||{'':{}})) addTarget(key,spec);
  form.querySelector('[data-add-target]').onclick=()=>addTarget().querySelector('[name=alias]').focus();

  for(const [action,[key,from,to]] of Object.entries(links)){
    const group=document.createElement('fieldset');
    group.dataset.link=action;
    group.innerHTML=`<div class="settings-line"><strong>${actions[action]}</strong><button type="button">＋ 添加关联</button></div>`;
    bindingBox.append(group);
    function addPair(source,destination){
      const line=document.createElement('div');
      line.className='skill-link';
      line.innerHTML=`<label>${from}<select required></select></label><span>→</span><label>${to}<select required></select></label>
        <button type="button" aria-label="移除关联">移除</button>`;
      group.append(line);
      line.querySelector('button').onclick=()=>line.remove();
      updateOptions();
      if(source){
        const [a,b]=line.querySelectorAll('select');
        a.value=byAlias(source);b.value=byAlias(destination);
      }
    }
    for(const [name,spec] of Object.entries(vac?.targets||{})) if(spec[key]) addPair(name,spec[key]);
    // 已有关联还可能用于页面判定。取消动作授权时仍保留这些控件关系。
    if(group.querySelector('.skill-link')) group.dataset.original='true';
    group.querySelector('button').onclick=()=>addPair();
  }
  function sync(){
    device.hidden=device.disabled=fields.role.value!=='real_test';
    const observations=form.querySelector('[data-custom-tools]');
    observations.hidden=observations.disabled=!device.disabled;
    const allowed=selected('action');
    for(const group of bindingBox.children){
      const required=allowed.includes(group.dataset.link);
      group.hidden=group.disabled=!required && !group.dataset.original;
      if(required && !group.querySelector('.skill-link')) group.querySelector('button').click();
    }
    region.hidden=region.disabled=!vac?.region && !allowed.some(a=>a==='tap'||a==='swipe');
  }
  fields.role.onchange=sync;
  for(const box of form.querySelectorAll('[name=action]')) box.onchange=sync;
  sync();

  function config(){
    const controls=new Map(), keys=new Map();
    for(const row of rows()){
      const name=alias(row);
      if(!name||controls.has(name)) throw new Error('控件名称不能为空或重复');
      keys.set(row.dataset.uid,name);
      controls.set(name,{[row.querySelector('select').value]:row.querySelector('[name=locator]').value.trim()});
    }
    for(const group of bindingBox.children){
      if(group.disabled) continue;
      const [key]=links[group.dataset.link];
      const pairs=group.querySelectorAll('.skill-link');
      if(!pairs.length && selected('action').includes(group.dataset.link)) throw new Error('请为「'+actions[group.dataset.link]+'」添加关联');
      for(const pair of pairs){
        const [source,dest]=Array.from(pair.querySelectorAll('select'),sel=>keys.get(sel.value));
        if(!source||!dest||source===dest) throw new Error('请选择两个不同的关联控件');
        if(controls.get(source)[key]) throw new Error('同一控件不能重复绑定「'+actions[group.dataset.link]+'」');
        controls.get(source)[key]=dest;
      }
    }
    const result={package:fields.package.value.trim(),screen:keys.get(fields.screen.value),targets:Object.fromEntries(controls),actions:selected('action')};
    if(!result.actions.length) throw new Error('请至少勾选一个允许的动作');
    if(!region.disabled) result.region=Array.from(region.querySelectorAll('input'),input=>Number(input.value));
    return result;
  }

  function showReview(active){
    editor.hidden=active;review.hidden=!active;
    heading.textContent=active?'确认 Skill 授权':title;
    cancel.textContent=active?'返回编辑':'取消';
    primary.textContent=active?'确认保存':'预览授权';
    form.querySelector('[role=status]').textContent='';
    dialog.scrollTop=0;
  }
  cancel.onclick=()=>{
    if(!pending) return dialog.close();
    pending=null;showReview(false);
  };
  async function submit(){
    if(pending){
      const result=await api('/api/verification/resources',pending);
      if(dialog.open) onSaved(result,pending.id);
      return;
    }
    const data={name:fields.name.value.trim(),roles:skill?.roles||[fields.role.value],
      enabled:fields.enabled.checked,body:fields.body.value};
    if(!device.disabled) Object.assign(data,{vac:config(),observations:selected('observation')});
    else data.observations=selected('customObservation');
    const request={kind:'skills',id:fields.id.value.trim(),create,revision:skill?.revision||'',fields:data};
    const preview=await api('/api/verification/skills/preview',request);
    if(!dialog.open) return false;
    pending=request;
    review.innerHTML=`<div class="resource-refs"><strong>${escape(request.id)} · ${data.enabled?'已启用':'已停用'}</strong>
      <p>${permissions(skill,preview.skill,escape)}</p></div>
      <dl>${skillDetails(preview.skill,escape)}</dl>
      <details><summary>查看 SKILL.md</summary><pre>${escape(preview.markdown)}</pre></details>`;
    showReview(true);
    return false;
  }
}
