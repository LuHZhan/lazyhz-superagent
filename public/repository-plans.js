// 仓库方案属于 SA，任务只引用仓库和方案 ID。
import {editSkill,skillDetails} from './skill-editor.js';
import {confirmPlanChange} from './verification.js';

const roles = {coding_test:'编码测试', real_test:'VaC 测试', custom:'自定义 Agent', human:'人工验收'};
const kinds = {environments:'Docker 环境', services:'Metro 服务', devices:'MuMu 设备', skills:'Skill'};
const escape = value => String(value ?? '').replaceAll('&','&amp;').replaceAll('<','&lt;')
  .replaceAll('>','&gt;').replaceAll('"','&quot;');
const option = (value, label, current) =>
  `<option value="${escape(value)}"${current===value?' selected':''}>${escape(label)}</option>`;
const link = (type, id) => id ? `<button class="resource-link" data-resource="${type}" data-key="${escape(id)}">${escape(id)}</button>` : '—';

export async function mountPlans(container, page, {api,setSettingsTab,openTask,tasks,origin}) {
  const endpoint='/api/verification/plans';
  const marker=document.createElement('p');
  marker.textContent='正在读取本机配置…';
  container.replaceChildren(marker);
  let {repositories,resources,installations,resourceRevision,resourceToml,lockedResources,busyDevices,rolePrompts,ontologyPrompts,sandboxPrompts,reviewPrompt}=await api(endpoint);
  if(!container.contains(marker)) return;
  let repo=repositories[0], planId='', index=0, settings=false, kind='all', resourceId='';
  const $=id=>container.querySelector('#'+id);
  const plan=()=>repo.config?.plans[planId];
  function selectRepo(next) {
    repo=next;
    planId=repo.config?.default_plan || Object.keys(repo.config?.plans||{})[0] || '';
    index=0;
  }
  if(origin){
    repo=repositories.find(r=>r.project===origin.project && r.id===origin.repoId);
    if(!repo) throw Error('该仓库已不在当前项目中，请返回任务重新选择。');
  }
  if(repo) selectRepo(repo);
  if(origin?.planId && Object.hasOwn(repo.config?.plans||{},origin.planId)) planId=origin.planId;

  function modal(title, body, submit, action='保存') {
    const dialog=document.createElement('dialog');
    dialog.className='settings-modal';
    dialog.innerHTML=`<form><h2>${escape(title)}</h2>${body}
      <p class="error" role="status"></p><footer><button type="button">${submit?'取消':'关闭'}</button>
      ${submit?`<button class="primary" type="submit">${action}</button>`:''}</footer></form>`;
    container.append(dialog);
    const form=dialog.querySelector('form');
    form.querySelector('footer button').onclick=()=>dialog.close();
    dialog.onclose=()=>dialog.remove();
    form.onsubmit=async e=>{
      e.preventDefault();
      if(!submit) return;
      const button=form.querySelector('[type=submit]');
      if(button.disabled) return;
      button.disabled=true;
      try {
        const done=await submit(Object.fromEntries(new FormData(form)));
        if(done!==false) dialog.close();
      }
      catch(error){form.querySelector('[role=status]').textContent=error.message;}
      finally {button.disabled=false;}
    };
    dialog.showModal();
    return form;
  }

  async function save(config, next=planId, position=0, syncStep) {
    const target=repo;
    const result=await api(endpoint,{project:target.project,repository:target.id,revision:target.revision,config,syncStep});
    Object.assign(target,result);
    if(target!==repo || !container.isConnected) return;
    planId=Object.hasOwn(repo.config.plans,next)?next:Object.keys(repo.config.plans)[0]||'';
    index=position;
    render();
  }

  function manage(mode) {
    const current=plan(), create=mode!=='edit', copy=mode==='copy';
    const title=copy?'复制方案':create?'新建方案':'管理方案';
    const form=modal(title,`
      <label>方案 ID<input name="id" pattern="[A-Za-z0-9_\\-]{1,80}" required
        value="${create?'':escape(planId)}" ${create?'':'readonly'} placeholder="例如 basic"></label>
      <label>方案名称<input name="name" maxlength="80" required value="${escape(copy?current.name+' 副本':create?'':current.name)}"></label>
      <label><input type="checkbox" name="enabled" ${create || current.enabled!==false?'checked':''}> 启用方案</label>
      <label><input type="checkbox" name="preferred" ${!create && repo.config.default_plan===planId?'checked':''}> 设为默认</label>
      ${create?'<p>首个节点固定为编码测试。</p>':'<button class="remove" type="button" data-delete>删除方案</button>'}`,
      async values=>{
        const doc=structuredClone(repo.config);
        const key=values.id;
        if(create && Object.hasOwn(doc.plans,key)) throw Error('方案 ID 已存在');
        let nodes=current?.steps;
        if(create && !copy) {
          const code='code-'+crypto.randomUUID().slice(0,8);
          doc.steps[code]={role:'coding_test',name:'编码测试',execute:true,write:false};
          nodes=[code];
        }
        Object.defineProperty(doc.plans,key,{value:{name:values.name.trim(),enabled:!!values.enabled,steps:nodes},enumerable:true,configurable:true});
        if(values.preferred && values.enabled) doc.default_plan=key;
        else if(doc.default_plan===key) delete doc.default_plan;
        await save(doc,key);
      });
    const enabled=form.elements.enabled, preferred=form.elements.preferred;
    enabled.onchange=()=>{ preferred.disabled=!enabled.checked; if(!enabled.checked) preferred.checked=false; };
    enabled.onchange();
    if(!create) form.querySelector('[data-delete]').onclick=async()=>{
      if(!confirm('删除方案「'+current.name+'」？已有验证记录会保留。')) return;
      const doc=structuredClone(repo.config);
      delete doc.plans[planId];
      if(doc.default_plan===planId) delete doc.default_plan;
      try {await save(doc);} catch(error){form.querySelector('[role=status]').textContent=error.message;}
    };
  }

  function deviceBinding(doc, sequence, at) {
    for(let i=at;i>=0;i--){
      const step=doc.steps[sequence[i]];
      if(step.role!=='real_test' && !(step.role==='custom' && resources.skills[step.skill]?.tools?.length)) break;
      if(step.device) return step;
    }
    return null;
  }

  function editNode(adding) {
    const doc=structuredClone(repo.config), sequence=doc.plans[planId].steps;
    const key=adding?null:sequence[index], base=doc.steps[key]||{role:'human'};
    const shared=Object.entries(doc.plans).filter(([id,p])=>id!==planId && p.steps.includes(key));
    const select=(type,field,label,items=Object.keys(resources[type]),emptyLabel='')=>
      `<label>${label}<select name="${field}" ${emptyLabel?'':'required'}>
      ${option('',emptyLabel||'请选择',base[field])}
      ${resourceOptions(type,items,base[field],role.value)}</select></label>`;
    const form=modal(adding?'添加节点':'编辑节点配置',`
      <label>节点名称<input name="name" maxlength="80" required value="${escape(adding?'':base.name||roles[base.role])}"></label>
      <label>节点类型<select name="role">${Object.entries(roles).filter(([r])=>(r==='coding_test')===(!adding && index===0))
        .map(([r,n])=>option(r,n,base.role)).join('')}</select></label>
      <div data-fields></div>
      <label>补充 Prompt<textarea name="prompt" maxlength="12000" rows="4">${escape(base.prompt)}</textarea></label>
      ${shared.length?`<label><input name="sync" type="checkbox"> 同步更新共用节点的方案 · ${escape(shared.map(([,p])=>p.name).join('、'))}</label>`:''}`,
      async values=>{
        if(['coding_test','custom'].includes(values.role) && !Object.hasOwn(values,'environment'))
          throw new Error('当前环境不可用，请选择其他环境或沿用仓库默认环境');
        const {sync,...node}=values;
        if(node.role==='real_test' && values.sandbox){
          node.sandbox=true;
          node.skill='';
          node.device_actions=Array.from(form.querySelectorAll('[data-action]:checked'),box=>box.dataset.action);
          if(!node.environment) throw new Error('请指定 Python 测试环境');
          if(node.device_actions.includes('type_text') && !node.device_actions.includes('ui_tree')) throw new Error('文本输入需要同时授权界面树以核对焦点');
          if(!node.device_actions.some(a=>['screenshot','ui_tree'].includes(a))) throw new Error('请至少授权截图或界面树');
        }
        if(node.role==='real_test' && !Object.hasOwn(node,'skill'))
          throw new Error('原 Skill 不可用，请明确选择「使用 SA 内置能力」或其他预设');
        if(!node.environment) delete node.environment;
        if(node.role!=='human') node.execute=node.role==='coding_test' || !!values.execute;
        if(node.role==='real_test' && !node.sandbox) node.ontology=!!values.ontology;
        if(node.role==='coding_test') node.write=repo.test_paths.length?!!values.write:!!base.write;
        const next=adding || (shared.length && !sync)?'node-'+crypto.randomUUID().slice(0,8):key;
        const changed=structuredClone(doc);
        changed.steps[next]=node;
        const at=adding?sequence.length:index;
        changed.plans[planId].steps[at]=next;
        await save(changed,planId,at,sync?key:undefined);
      });
    const role=form.elements.role;
    const previous=deviceBinding(doc,sequence,(adding?sequence.length:index)-1);
    const deviceFields=()=>select('services','service','Metro 服务')+select('devices','device','MuMu 设备')+
      `<label>应用包名<input name="package" required value="${escape(base.package)}"></label>
       <label>Scheme<input name="scheme" required value="${escape(base.scheme)}"></label>`;
    role.onchange=()=>{
      const code=role.value==='coding_test', real=role.value==='real_test', human=role.value==='human';
      const methods=Object.keys(resources.skills).filter(k=>resources.skills[k].roles.includes(role.value));
      const missing=real && base.role===role.value && base.skill && !methods.includes(base.skill);
      form.querySelector('[data-fields]').innerHTML=human?'':`
        ${real?'':select('environments','environment','Docker 环境',undefined,'沿用仓库默认环境')}
        ${code?'':select('skills','skill',real?'项目 Skill（可选）':'项目 Skill',methods,real?'使用 SA 内置能力':'')+'<button type="button" class="resource-link" data-create-skill>＋ 新建 Skill</button>'}
        ${real?`<label><input name="sandbox" type="checkbox" ${base.sandbox?'checked':''}> Python 沙箱测试</label>
          <fieldset data-sandbox-options hidden disabled>
            ${select('environments','environment','Python 环境')}
            <p>Tester 可以在审核前实际操作设备。只授权本次必要的动作。</p>
            ${Object.entries({screenshot:'截图',ui_tree:'界面树',tap:'点击',swipe:'滑动',back:'返回',type_text:'输入公开文本（英文与数字，会留档）'}).map(([action,label])=>
              `<label><input type="checkbox" data-action="${action}" ${(base.device_actions||['screenshot','ui_tree']).includes(action)?'checked':''}> ${label}</label>`).join('')}
          </fieldset>`:''}
        ${real?deviceFields():'<div data-custom-binding></div>'}
        ${real?`<p class="muted" data-vac-mode></p>
          <label><input name="ontology" type="checkbox" ${base.ontology?'checked':''}> 使用已发布的项目知识</label>
          <p class="muted">请在任务的「项目知识」中独立初始化，在验收清单里确认 VaC 规格。运行时只查询固定版本。</p>`:
          `<label><input name="execute" type="checkbox" ${code?'checked disabled':(role.value!==base.role||base.execute!==false)?'checked':''}> 执行测试命令${code?'（必需）':''}</label>`}
        ${code?`<label><input name="write" type="checkbox" ${repo.test_paths.length?(base.write?'checked':''):'disabled'}> 允许在仓库指定目录补充测试</label>
          <p class="muted">${repo.test_paths.length?'写入范围　'+repo.test_paths.map(escape).join('、'):'仓库未配置测试写入范围，此节点只读。'}</p>`:''}`;
      if(!code && !human){
        const selectSkill=form.elements.skill;
        if(real){
          if(missing){
            const previous=new Option(base.skill+'（不可用）','',true,true);
            previous.disabled=true;
            selectSkill.add(previous);
            previous.selected=true;
          }
          selectSkill.onchange=()=>{
            const preset=resources.skills[selectSkill.value]?.vac;
            form.querySelector('[data-vac-mode]').textContent=selectSkill.selectedOptions[0]?.disabled
              ?'原 Skill 不可用。请明确改用内置能力或更换预设。':selectSkill.value
              ?'仅使用所选 Skill 登记的控件与动作。SA 执行规则并判定结果。'
              :'Writer 阅读受测代码并观察设备，Reviewer 独立审查。SA 只在指定应用内执行已审程序。';
            if(preset && (!base.package || selectSkill.value!==base.skill)) form.elements.package.value=preset.package;
          };
          const toggleMode=()=>{
            const enabled=form.elements.sandbox.checked;
            const fields=form.querySelector('[data-sandbox-options]');
            fields.hidden=fields.disabled=!enabled;
            for(const field of [selectSkill, form.elements.ontology]){
              field.disabled=enabled;
              field.closest('label').hidden=enabled;
            }
            form.querySelector('[data-create-skill]').hidden=enabled;
            form.elements.ontology.closest('label').nextElementSibling.hidden=enabled;
            form.querySelector('[data-vac-mode]').hidden=enabled;
          };
          form.elements.sandbox.onchange=toggleMode;
          toggleMode();
          if(!base.sandbox) selectSkill.onchange();
        }else{
          const binding=form.querySelector('[data-custom-binding]');
          selectSkill.onchange=()=>{
            const tools=resources.skills[selectSkill.value]?.tools||[];
            if(!tools.length){binding.replaceChildren();return;}
            binding.innerHTML=`<p>可用设备工具　${escape(tools.join('、'))}</p>
              ${previous?`<label><input type="checkbox" data-inherit ${base.device?'':'checked'}> 沿用上一节点的设备配置 · ${escape(previous.device)} / ${escape(previous.service)}</label>`:''}
              <p class="muted">连续使用同一设备、服务和应用时保留页面。新会话会重启应用。</p>
              <div data-device-fields>${deviceFields()}</div>`;
            const inherit=binding.querySelector('[data-inherit]');
            if(inherit){
              const fields=binding.querySelector('[data-device-fields]');
              inherit.onchange=()=>{
                fields.hidden=inherit.checked;
                for(const field of fields.querySelectorAll('input,select')) field.disabled=inherit.checked;
              };
              inherit.onchange();
            }
          };
          selectSkill.onchange();
        }
        form.querySelector('[data-create-skill]').onclick=()=>skillForm(true,role.value,key=>{
          const saved=resources.skills[key];
          const choice=new Option(saved.name+' · '+key,key);
          choice.disabled=!saved.enabled;
          selectSkill.add(choice);
          if(saved.enabled){
            selectSkill.value=key;
            selectSkill.dispatchEvent(new Event('change'));
          }
        });
      }
      if(adding && !form.elements.name.value) form.elements.name.placeholder=roles[role.value];
    };
    role.onchange();
  }

  function applyPlan(){
    const eligible=tasks().filter(t=>t.projectId===repo.project &&
      t.repositories.some(r=>r.repoId===repo.id && r.status==='ready'));
    if(!eligible.length) return modal('应用到任务','<p>当前项目还没有使用此仓库且工作区已就绪的任务。</p>');
    const locked=new Set(eligible.filter(t=>t.verificationActive).map(t=>t.id));
    const form=modal('应用到任务',`<label>任务<select name="task">${eligible.map(t=>
      option(t.id,'#'+t.issue+' · '+t.title+(locked.has(t.id)?'（已锁定）':''),origin?.taskId)).join('')}</select></label>
      <p aria-live="polite"></p>`,
      async ({task})=>{
        if(locked.has(task)) return openTask(task,'verification');
        const url='/api/tasks/'+encodeURIComponent(task)+'/verification';
        const current=await api(url);
        if(current.locked) return openTask(task,'verification');
        const choice=current.choices.find(r=>r.id===repo.id);
        if(current.project!==repo.project || !choice?.plans.some(p=>p.id===planId)) throw Error('该任务不支持此方案，请重新选择');
        if(!confirmPlanChange(current,true)) return false;
        const selections=current.selections;
        const entry=selections.find(g=>g.repository_id===repo.id);
        if(entry) entry.plan_id=planId;
        else selections.push({repository_id:repo.id,plan_id:planId,supplement:''});
        await api(url+'/plan',{selections,revision:current.planRevision});
        openTask(task,'verification');
      },'确认应用');
    const select=form.elements.task;
    select.onchange=()=>{
      const viewing=locked.has(select.value);
      form.querySelector('[aria-live]').textContent=viewing
        ? '本轮验证已锁定。可以查看进度和结果，当前方案不会被替换。'
        : `将该任务中 ${repo.id} 的方案改为「${plan().name}」，保留其他仓库的选择。保存后进入 Test，等待确认。`;
      form.querySelector('[type=submit]').textContent=viewing?'查看测试':'确认应用';
    };
    select.onchange();
  }

  function planView(){
    if(!repo) return '<p>尚未登记仓库，请先在 .sa/repositories.toml 中配置。</p>';
    const doc=repo.config, current=plan();
    const toolbar=`<div class="settings-line"><h1>测试配置 · ${escape(repo.id)}</h1>
        ${origin?'<button id="returnToTest">返回任务 Test</button>':''}
        <button id="viewToml">预览 TOML</button>
        <button id="applyPlan" class="primary" ${current && current.enabled!==false?'':'disabled'}>应用到任务</button></div>
      <p class="muted">${escape(repo.project)}　 /　 ${escape(repo.branch)}　 /　 默认环境 ${resourceLink('environments',repo.environment)}</p>
      <div class="settings-card settings-line"><strong>切换仓库</strong>
        ${repositories.map((r,i)=>`<button data-repo="${i}" aria-pressed="${r===repo}">${escape(r.id)}</button>`).join('')}</div>
      <div class="settings-line settings-tabs"><button id="planTab" aria-pressed="${!settings}">测试方案</button>
        <button id="repoTab" aria-pressed="${settings}">仓库设置</button></div>`;
    if(!settings && repo.error) return toolbar+`<p class="error">${escape(repo.error)}</p>`;
    const paths=repo.test_paths.map(p=>`<code>${escape(p)}</code>`).join(' ')||'未配置，测试只读';
    if(settings) return toolbar+`<div class="settings-grid repository-settings"><section class="settings-card">
      <h2>仓库设置 · 只读</h2><dl><dt>所属项目</dt><dd>${escape(repo.project)}</dd>
      <dt>仓库 ID</dt><dd>${escape(repo.id)}</dd><dt>基线分支</dt><dd>${escape(repo.branch)}</dd>
      <dt>默认环境</dt><dd>${resourceLink('environments',repo.environment)}</dd><dt>测试写入范围</dt><dd>${paths}</dd>
      <dt>默认方案</dt><dd>${doc?escape(doc.plans[doc.default_plan]?.name||'无'):'方案读取失败'}</dd></dl>
      <p class="muted">基线分支、默认环境和测试写入范围沿用仓库配置，测试方案与任务均不能修改。</p></section>
      <section class="settings-card"><h2>本机配置文件</h2><p>仓库设置</p><code>.sa/repositories.toml</code>
      <p>测试方案</p><code>.sa/verification-plans/${escape(repo.id)}.toml</code>
      <p><button id="previewRepo">预览仓库配置</button></p></section></div>`;
    const list=Object.entries(doc.plans).map(([id,p])=>`<button class="settings-item" data-plan="${id}" aria-pressed="${id===planId}">
      ${escape(p.name)}<small>${p.enabled===false?'已停用':id===doc.default_plan?'默认':''}</small></button>`).join('');
    const head=`<div class="settings-grid"><div><section class="settings-card">
      <div class="settings-line"><h2>方案列表</h2><button id="newPlan">＋ 新建</button></div>
      ${list||'<p class="muted">暂无方案</p>'}</section>
      <section class="settings-card"><h2>测试写入范围</h2><p>${paths}</p><p class="muted">范围由仓库指定，仅首个编码测试节点可在范围内补充测试。</p></section></div>`;
    if(!current) return toolbar+head+'<section class="settings-card"><h2>新建仓库测试方案</h2><p>每套方案从编码测试开始，按顺序执行所选节点。</p></section></div>';
    index=Math.min(index,current.steps.length-1);
    const issues=current.steps.map((_,i)=>nodeIssue(current.steps,i));
    const status=current.enabled===false?'已停用':issues.some(Boolean)?'待配置':'配置就绪';
    const nodes=current.steps.map((k,i)=>{
      const s=doc.steps[k];
      return `<button data-node="${i}" aria-pressed="${i===index}" title="双击编辑节点配置"><small>${String(i+1).padStart(2,'0')} · ${roles[s.role]}</small>
        <strong>${escape(s.name||roles[s.role])}</strong>
        ${issues[i]?'<small class="config-warning">待配置</small>':`<small>${escape(s.device||s.skill||(s.role==='human'?'人工提交':s.environment||repo.environment))}</small>`}</button>`;
    }).join('<span>→</span>');
    return toolbar+head+`<section class="settings-card">
      <div class="settings-line"><h2>${escape(current.name)} <small class="plan-state" data-state="${status}">${status}</small></h2>
        ${current.enabled!==false && planId!==doc.default_plan?'<button id="setDefault">设为默认</button>':''}
        <button id="copyPlan">复制</button><button id="managePlan">管理方案</button><button id="addNode">＋ 添加节点</button></div>
      <div class="settings-flow">${nodes}</div>
      <div id="nodeDetails">${nodeDetails()}</div></section></div>`;
  }

  // 方案卡片只检查配置引用。设备占用会排队，实际启动仍由 SA 核验。
  function nodeIssue(sequence,at){
    const step=repo.config.steps[sequence[at]];
    const problem=(type,id)=>{
      const reason=unavailable(type,id,step.role);
      return reason?`${kinds[type]}「${id}」${reason}`:'';
    };
    if(step.role==='human') return '';
    if(step.role!=='real_test' || step.sandbox){
      const env=problem('environments',step.environment||repo.environment);
      if(env || step.role==='coding_test') return env;
    }
    const skill=resources.skills[step.skill];
    if(step.role==='custom' || step.skill){
      const error=problem('skills',step.skill);
      if(error) return error;
      if(!skill.roles.includes(step.role)) return `Skill「${step.skill}」不适用于${roles[step.role]}`;
      if(step.role==='custom' && !skill.tools.length) return step.device?'Skill 未声明设备工具，请重新保存节点配置':'';
    }
    const binding=deviceBinding(repo.config,sequence,at);
    if(!binding) return '请指定设备和 Metro 服务，或紧接使用设备的节点';
    if(step.role==='real_test' && step.skill && skill.vac.package!==binding.package) return '应用包名与 Skill 的 VaC 配置不一致';
    return problem('services',binding.service)||problem('devices',binding.device);
  }

  function nodeDetails(){
    const sequence=plan().steps;
    const step=repo.config.steps[sequence[index]];
    const binding=deviceBinding(repo.config,sequence,index);
    const issue=nodeIssue(sequence,index);
    const skill=Object.hasOwn(resources.skills,step.skill)?resources.skills[step.skill]:null;
    const tools=skill?.tools?.filter(tool=>tool!=='device_action')||[];
    const service=resources.services[binding?.service], device=resources.devices[binding?.device];
    const envId=step.role==='real_test'?service?.environment:step.environment||repo.environment;
    const env=resources.environments[envId];
    const write=step.role==='coding_test' && step.write && repo.test_paths.length;
    const header=`<div class="settings-line"><h2>${escape(step.name||roles[step.role])}</h2>
        ${index?`<button id="earlier" ${index===1?'disabled':''}>前移</button>
          <button id="later" ${index===sequence.length-1?'disabled':''}>后移</button>
          <button id="removeNode">移除</button>`:''}<button class="primary" id="editNode">编辑节点配置</button></div>`;
    if(step.role==='human') return header+`<div class="settings-info"><div><h3>验收方式</h3>
        <p>由本人查看前序结果并提交结论和依据。此节点不启动 Agent。</p></div>
        <div><h3>人工验收说明</h3><pre>${escape(step.prompt||'未填写补充说明')}</pre></div></div>`;
    return header+`${issue?`<p class="config-warning" role="status">${escape(issue)}。请检查节点配置。</p>`:''}
      <div class="settings-info">
        <div><h3>执行资源与权限</h3>
          ${envId?`<p>${step.role==='real_test'?'Metro 环境':'执行环境'}　${resourceLink('environments',envId)}</p>`:''}
          ${env?`<p>容器镜像　<code>${escape(env.image)}</code></p>
            <p>资源配额　${escape(env.cpus)} CPU · ${escape(env.memory_mb)} MB${env.network==='none'?' · 离线':''}</p>`:''}
          ${binding?`<p>Metro 服务　${resourceLink('services',binding.service)}${service?' · 端口 '+escape(service.container_port):''}</p>
            <p>MuMu 设备　${resourceLink('devices',binding.device)}${step.device?'':' · 沿用上一节点配置'}</p>
            ${device?`<p>实例 ${escape(device.vm_index)} · ADB ${escape(device.adb_server_port)}</p>`:''}
            <p>应用包名　${escape(binding.package)}</p><p>Scheme　${escape(binding.scheme)}</p>`:''}
          ${step.skill?`<p>项目 Skill　${resourceLink('skills',step.skill,step.role)}${skill?' · '+escape(skill.name):''}</p>`:''}
          ${step.role==='custom' && tools.length?`<p>观察工具　${escape(tools.join('、'))}</p>`:''}
          ${step.sandbox?`<p>Python 沙箱　${resourceLink('environments',step.environment)}</p>
          <p>试跑与正式执行授权　${escape(step.device_actions.join('、'))}</p>`:step.ontology?'<p>控件定位　项目知识 · 按已确认规格和固定版本执行</p>':
            step.role==='real_test' && !step.skill?'<p>控件定位　SA 内置能力 · AI 根据代码指定控件</p>':''}
          ${step.role==='real_test' && !issue?'<p>测试者编写程序，Reviewer 审查和批准执行。SA 独立判定，只有失败或证据不足时才请 Reviewer 诊断。</p>':''}
          <p>仓库权限　${write?'仅可补充测试':'只读'}</p>
          ${write?`<p>测试写入　${repo.test_paths.map(path=>`<code>${escape(path)}</code>`).join(' ')}</p>`:''}
          ${step.role==='real_test'?'':`<p>执行命令　${step.role==='coding_test'?'必需':step.execute===false?'关闭':'允许'}</p>`}
        </div><div><h3>节点 Prompt</h3>
          ${step.ontology?`<details><summary>独立维护指令（测试时不运行）</summary><pre>${escape(ontologyPrompts.builder)}</pre></details>`:''}
          <p>${step.sandbox?'Tester · 探索和编写程序':step.role==='real_test'?'Writer · 编写程序':'固定角色指令'}</p><pre>${escape(step.sandbox?sandboxPrompts.tester:step.ontology?ontologyPrompts.tester:rolePrompts[step.role])}</pre>
          ${skill?`<p>Skill 正文</p><pre>${escape(skill.body)}</pre>`:''}
          <p>补充 Prompt</p><pre>${escape(step.prompt||'无')}</pre>
          ${step.role==='real_test' && reviewPrompt?`<p>Reviewer · 执行前审查与异常诊断</p><pre>${escape(step.sandbox?sandboxPrompts.reviewer:reviewPrompt)}</pre>`:''}</div></div>`;
  }

  function unavailable(type,id,role){
    if(!Object.hasOwn(resources[type],id)) return '未登记';
    const item=resources[type][id];
    if(item.enabled===false) return '已停用';
    if(type==='skills' && role!=='custom' && item.roles.includes('real_test') && !item.vac) return '待配置 VaC';
    if(type==='devices' && !item.installation) return '未找到安装';
    if(type==='services' && unavailable('environments',item.environment)) return '环境不可用';
    return '';
  }

  function resourceLink(type,id,role){
    if(!Object.hasOwn(resources[type],id)) return escape(id)+' · 未登记';
    const reason=unavailable(type,id,role);
    return link(type,id)+(reason?' · '+reason:'');
  }

  function resourceOptions(type,items,current,role){
    if(type==='environments' && current && !items.includes(current)) items=[...items,current];
    return items.map(id=>{
      const reason=unavailable(type,id,role);
      return reason?`<option value="" disabled ${id===current?'selected':''}>${escape(id)}（${reason}）</option>`
        :option(id,type==='skills'?resources.skills[id].name+' · '+id:id,current);
    }).join('');
  }

  function references(type,key){
    const refs=[];
    for(const r of repositories){
      if(type==='environments' && r.environment===key) refs.push(r.project+' / '+r.id+' · 开发默认环境');
      const field={skills:'skill',services:'service',devices:'device',environments:'environment'}[type];
      for(const p of Object.values(r.config?.plans||{})){
        if(p.steps.some(id=>{
          const node=r.config.steps[id];
          return type==='environments' && ['coding_test','custom'].includes(node.role)
            ? (node.environment||r.environment)===key :node[field]===key;
        })) refs.push(r.id+' / '+p.name);
      }
    }
    if(type==='environments') for(const [id,s] of Object.entries(resources.services)){
      if(s.environment===key) refs.push('Metro · '+id);
    }
    return refs;
  }

  function refreshResources(result){
    const before=repo;
    ({repositories,resources,installations,resourceRevision,resourceToml,lockedResources,busyDevices,rolePrompts,ontologyPrompts,sandboxPrompts,reviewPrompt}=result);
    repo=repositories.find(r=>r.id===before?.id && r.project===before?.project)||repositories[0];
    if(repo && !repo.config?.plans[planId]) selectRepo(repo);
  }

  function skillForm(create,role,selectSkill){
    editSkill({modal,api,escape,option,role,id:create?'':resourceId,skill:create?null:resources.skills[resourceId],
      refs:create?[]:references('skills',resourceId),
      onSaved(result,key){
        if(!container.isConnected) return;
        if(selectSkill){
          // 保留打开节点时的方案修订，避免覆盖其他窗口在此期间保存的方案。
          resources.skills=result.resources.skills;
          return selectSkill(key);
        }
        refreshResources(result);
        resourceId=key;
        render();
      }});
  }

  function editResource(create,copyFrom=''){
    if(kind==='skills') return skillForm(create);
    const type=kind, isDevice=type==='devices', isEnv=type==='environments';
    const item=create && !copyFrom?{}:resources[type][resourceId];
    const refs=create?[]:references(type,resourceId);
    const choices=Object.entries(installations);
    const fields=isEnv?`
      <label>Docker 镜像<input name="image" required maxlength="241" value="${escape(item.image)}" placeholder="例如 lazyhz/castloop-node:24"></label>
      <small>使用本机已有镜像，SA 不会自动拉取。普通测试命令禁止联网。</small>
      <div class="resource-fields">
        <label>CPU 核数<input type="number" name="cpus" min="0.1" max="64" step="any" required value="${escape(item.cpus??1)}"></label>
        <label>内存 (MB)<input type="number" name="memory_mb" min="64" max="65536" required value="${escape(item.memory_mb??512)}"></label>
      </div>`:isDevice?`
      <label>MuMu 安装目录<select name="installation" required>
        ${option('',choices.length?'请选择本机安装':'未发现可用安装','')}
        ${choices.map(([id,label])=>option(id,label,item.installation || (create && choices.length===1?id:''))).join('')}
      </select></label>
      <small>${choices.length?'仅可选择 Windows 已发现或 SA 已登记的安装。':'请安装 MuMu，或在 .sa/environments.toml 中登记设备安装目录后刷新。'}</small>
      <div class="resource-fields">
        <label>实例编号<input type="number" name="vm_index" min="0" required value="${escape(item.vm_index??0)}"></label>
        <label>ADB 服务端口<input type="number" name="adb_server_port" min="1" max="65535" required value="${escape(item.adb_server_port??5038)}"></label>
      </div>
      <small>SA 在运行时按实例查询设备端口。这里只填写本机 ADB 服务端口。</small>`:`
      <label>Docker 环境<select name="environment" required>
        ${option('','请选择已登记环境','')}
        ${resourceOptions('environments',Object.keys(resources.environments),item.environment||(resources.environments.default?'default':''))}
      </select></label>
      <label>Metro 端口<input type="number" name="container_port" min="1" max="65535" required value="${escape(item.container_port??8081)}"></label>
      <small>仅可从 127.0.0.1 访问，服务容器禁止出站。</small>`;
    const form=modal(copyFrom?'复制为测试环境':(create?'登记':'编辑')+' '+kinds[type],`
      ${copyFrom?`<div class="resource-refs"><strong>来源 · ${escape(copyFrom)}</strong><p>仅复制配置，保留原环境的运行限制。保存后，在测试节点或 Metro 服务中选择新环境即可使用。</p></div>`:''}
      ${refs.length?`<div class="resource-refs"><strong>直接引用 · ${refs.length}</strong><p>${refs.map(escape).join('<br>')}</p></div>`:''}
      <label>${copyFrom?'新环境':'资源'} ID<input name="id" required maxlength="${isEnv?64:80}" ${create?'':'readonly'}
        value="${escape(copyFrom?copyFrom.slice(0,59)+'-test':create?'':resourceId)}"
        placeholder="${isEnv?'castloop-test':isDevice?'mumu-0':'castloop-metro'}"></label>
      ${fields}
      <label><input type="checkbox" name="enabled" ${item.enabled!==false?'checked':''}> 启用此资源</label>`,
      async values=>{
        const fields=isEnv?{image:values.image.trim(),cpus:Number(values.cpus),memory_mb:Number(values.memory_mb)}:isDevice
          ? {installation:values.installation,vm_index:Number(values.vm_index),adb_server_port:Number(values.adb_server_port)}
          : {environment:values.environment,container_port:Number(values.container_port)};
        fields.enabled=!!values.enabled;
        const result=await api('/api/verification/resources',{
          kind:type,id:values.id.trim(),create,revision:resourceRevision,
          ...(copyFrom?{copy_from:copyFrom}:{}),
          fields:!isEnv && !create && !fields.enabled && !(isDevice?values.installation:values.environment)?{enabled:false}:fields
        });
        if(!container.contains(form)) return;
        refreshResources(result);
        resourceId=values.id.trim();
        render();
      },copyFrom?'创建副本':'保存资源');
    const syncAvailability=()=>{
      const disableOnly=!create && !form.elements.enabled.checked;
      form.elements.installation?.toggleAttribute('required',!disableOnly);
      form.elements.environment?.toggleAttribute('required',!disableOnly);
      form.querySelector('[type=submit]').disabled=isDevice && !choices.length && !disableOnly;
    };
    form.elements.enabled.onchange=syncAvailability;
    syncAvailability();
  }

  function newResource(){
    if(kind!=='all') return editResource(true);
    modal('登记测试资源',`<label>资源类型<select name="type">
      ${Object.entries(kinds).map(([k,label])=>option(k,label,'devices')).join('')}
      </select></label>`,({type})=>{
        kind=type;
        resourceId='';
        render();
        editResource(true);
      },'下一步');
  }

  function resourceStatus(type,id){
    if(type==='devices' && busyDevices.includes(id)) return '占用中';
    return unavailable(type,id);
  }

  function resourceView(){
    const entries=Object.entries(kinds).flatMap(([type,label])=>Object.entries(resources[type]).map(([id,item])=>
      ({type,label,id,item,state:resourceStatus(type,id)})));
    const ready=entries.filter(row=>!row.state).length;
    const busy=entries.filter(row=>row.state==='占用中').length;
    const tabs={all:'全部',...kinds};
    const head=`<div class="settings-line"><h1>测试资源</h1><button id="backConfig">返回测试配置</button>
      <button id="previewResources">预览 TOML</button>
      <button id="refreshResources">刷新状态</button>
      <button class="primary" id="newResource">＋ ${kind==='skills'?'新建 Skill':'登记资源'}</button></div>
      <div class="resource-stats">
        <div>资源总数<strong>${entries.length}</strong></div>
        <div>配置可用<strong>${ready}</strong></div>
        <div>MuMu 设备占用<strong>${busy}</strong></div>
        <div>待配置 / 停用<strong>${entries.length-ready-busy}</strong></div>
      </div>
      <div class="settings-tabs settings-line">${Object.entries(tabs).map(([k,label])=>
        `<button data-kind="${k}" aria-pressed="${k===kind}">${label} · ${k==='all'?entries.length:Object.keys(resources[k]).length}</button>`).join('')}</div>`;
    if(kind==='all'){
      return head+`<section class="settings-card">
        <input type="search" id="resourceSearch" placeholder="搜索资源 ID、类型或配置…" aria-label="查找资源">
        <div class="resource-row resource-labels"><span>资源名称</span><span>核心配置</span><span>状态</span><span>操作</span></div>
        ${entries.map(({type,label,id,item,state})=>{
          const detail=type==='environments'?`${item.image} · ${item.cpus} CPU · ${item.memory_mb} MB`:
            type==='services'?`${item.environment} · 容器端口 ${item.container_port}`:
            type==='devices'?`实例 ${item.vm_index} · ADB ${item.adb_server_port}`:
            `${item.name} · ${item.roles.map(r=>roles[r]).join('、')}`;
          const locked=Object.hasOwn(lockedResources[type],id);
          return `<div class="resource-row" data-resource-row>
            <div><strong>${escape(id)}</strong><small>${label}</small></div>
            <span>${escape(detail)}</span><span>${state||'可用'}${locked?'<small>配置已锁定</small>':''}</span>
            <button data-resource="${type}" data-key="${escape(id)}" aria-label="查看${label} ${escape(id)}">查看配置</button>
          </div>`;
        }).join('')}
        <p class="muted" id="resourceEmpty" ${entries.length?'hidden':''}>${entries.length?'没有匹配的资源':'尚未登记测试资源'}</p>
      </section>`;
    }
    const rows=resources[kind], keys=Object.keys(rows);
    if(!Object.hasOwn(rows,resourceId)) resourceId=keys[0]||'';
    const locks=lockedResources[kind];
    const locked=id=>Object.hasOwn(locks,id);
    const occupied=id=>kind==='devices' && busyDevices.includes(id);
    const status=id=>resourceStatus(kind,id)||(locked(id)?'配置已锁定':'');
    const taskList=tasks();
    const lockNames=locked(resourceId)?locks[resourceId].map(id=>{
      const task=taskList.find(t=>t.id===id);
      return escape(task?.issue?'#'+task.issue:task?.title||id);
    }):[];
    const refs=references(kind,resourceId);
    const item=Object.hasOwn(rows,resourceId)?rows[resourceId]:null;
    const isEnv=kind==='environments', isSkill=kind==='skills';
    const shared=isEnv && repositories.some(r=>r.environment===resourceId);
    const names={type:'类型',installation:'MuMu 安装目录',vm_index:'实例编号',adb_server_port:'ADB 服务端口',
      driver:'驱动',environment:'Docker 环境',container_port:'Metro 端口',publish_host:'监听地址',
      allow_outbound:'出站访问',image:'镜像',memory_mb:'内存 (MB)',cpus:'CPU',network:'网络'};
    const details=isSkill&&item?skillDetails(item,escape):Object.entries(item||{}).filter(([k])=>k!=='enabled').map(([k,v])=>{
      let value=escape(Array.isArray(v)?v.join('、'):v);
      if(k==='environment') value=resourceLink('environments',v);
      if(k==='network' && v==='none') value='离线（none）';
      if(k==='installation') value=escape(installations[v]||'未找到安装，请核对本机配置');
      if(k==='allow_outbound') value=v?'允许':'禁止';
      return `<dt>${names[k]||escape(k)}</dt><dd>${value}</dd>`;
    }).join('');
    return head+`<div class="settings-grid"><section class="settings-card"><h2>${kinds[kind]}</h2>
        <input type="search" id="resourceSearch" placeholder="查找资源" aria-label="查找资源">
        ${keys.map(id=>{
          const reason=status(id);
          return `<button class="settings-item" data-resource="${kind}" data-key="${escape(id)}" aria-pressed="${resourceId===id}">${escape(id)}${reason?' · '+reason:''}</button>`;
        }).join('')}
      </section><section class="settings-card">
      <div class="settings-line"><h2>${escape(resourceId||'尚未配置')}</h2>
      ${item?`<small>${shared?'开发环境 · 只读':status(resourceId)||'已启用'}</small>
        ${isEnv?`<button id="copyResource" class="${shared?'primary':''}">复制为测试环境</button>`:''}
        ${shared||locked(resourceId)?'':'<button id="editResource">编辑资源</button>'}`:''}</div>
      ${shared && item?'<p class="muted">开发仓库正在使用此环境。测试可直接沿用，修改镜像或配额前请先复制。</p>':''}
      ${lockNames.length?`<p class="muted">任务 ${lockNames.join('、')} 已锁定配置，验证结束后刷新状态。${kind==='devices'&&!occupied(resourceId)?'当前未占用模拟器。':''}</p>`:''}
      ${occupied(resourceId)?'<p class="muted">此 MuMu 实例正在运行测试。其他任务到达 VaC 测试节点时会自动排队。</p>':''}
      ${details?`<dl>${details}</dl>`:`<p>${isSkill?'VaC 测试默认使用内置能力。可在此新建控件预设或自定义 Agent Skill。':'请登记'+kinds[kind]+'，再到仓库方案中选择。'}</p>`}
      <h3>直接引用</h3><p>${refs.map(escape).join('<br>')||'暂无引用'}</p></section></div>`;
  }

  function previewConfig(){
    const form=modal('本地配置预览 · 只读',`
      <div class="settings-tabs settings-line">
        <button type="button" data-preview="plan">测试方案</button>
        <button type="button" data-preview="repo">仓库配置</button>
      </div>
      <code></code><p class="muted"></p><pre tabindex="0"></pre>`);
    const source={base_branch:repo.branch,environment:repo.environment,test_paths:repo.test_paths};
    const section='[projects.'+JSON.stringify(repo.project)+'.repositories.'+JSON.stringify(repo.id)+']';
    const fields=Object.entries(source).map(([key,value])=>key+' = '+JSON.stringify(value));
    const tabs=form.querySelectorAll('[data-preview]');
    const show=tab=>{
      const plan=tab==='plan';
      for(const button of tabs) button.setAttribute('aria-pressed',String(button.dataset.preview===tab));
      form.querySelector('code').textContent=plan?'.sa/verification-plans/'+repo.id+'.toml':'.sa/repositories.toml';
      form.querySelector('.muted').textContent=plan
        ?repo.error || (repo.toml?'请在方案或节点表单中修改。':'尚未保存测试方案。')
        :'仅展示当前仓库与测试相关的生效值。';
      form.querySelector('pre').textContent=plan?repo.toml||'':[section,...fields].join('\n');
    };
    for(const button of tabs) button.onclick=()=>show(button.dataset.preview);
    show(settings?'repo':'plan');
  }

  async function move(offset){
    const doc=structuredClone(repo.config), seq=doc.plans[planId].steps;
    if(!index || (offset && (!seq[index+offset] || index+offset===0))) return;
    if(!offset && !confirm('从当前方案移除这个节点？')) return;
    const [id]=seq.splice(index,1);
    if(offset) seq.splice(index+offset,0,id);
    await save(doc,planId,index+offset);
  }

  function render(nodeOnly=false){
    if(nodeOnly){
      // 保留节点按钮，单击选择后仍能接收原生双击，横向滚动位置也不变。
      for(const item of container.querySelectorAll('[data-node]')){
        item.setAttribute('aria-pressed',String(Number(item.dataset.node)===index));
      }
      $('nodeDetails').innerHTML=nodeDetails();
    }else container.innerHTML=page==='resources'?resourceView():planView();
    const actions={
      newResource,editResource:()=>editResource(false),
      copyResource:()=>editResource(true,resourceId),
      newPlan:()=>manage('create'),copyPlan:()=>manage('copy'),managePlan:()=>manage('edit'),
      setDefault:()=>save({...repo.config,default_plan:planId},planId,index),
      applyPlan,editNode:()=>editNode(false),addNode:()=>editNode(true),
      returnToTest:()=>openTask(origin.taskId,'verification'),
      earlier:()=>move(-1),later:()=>move(1),removeNode:()=>move(0),
      repoTab:()=>{settings=true;render();},planTab:()=>{settings=false;render();},
      backConfig:()=>{page='plans';setSettingsTab(page);render();},
      refreshResources:async()=>{
        const button=$('refreshResources');
        button.disabled=true;
        try{
          const result=await api(endpoint);
          if(!button.isConnected || container.querySelector('dialog[open]')) return;
          refreshResources(result);
          render();
        }finally{button.disabled=false;}
      },
      viewToml:previewConfig,previewRepo:previewConfig,
      previewResources:()=>modal('测试资源预览 · 只读',`<code>.sa/environments.toml</code>
        <p class="muted">仅展示 Docker 环境、Metro 服务和设备的生效配置，隐藏本机安装路径。</p>
        <pre tabindex="0">${escape(resourceToml||'尚未登记测试资源。')}</pre>`),
    };
    for(const [id,fn] of Object.entries(actions)){
      if($(id)) $(id).onclick=async()=>{try{await fn();}catch(error){modal('操作失败','<p>'+escape(error.message)+'</p>');}};
    }
    for(const item of container.querySelectorAll('button[data-repo],button[data-plan],button[data-node],button[data-kind],button[data-resource]')){
      if(item.hasAttribute('data-node')) item.ondblclick=()=>$('editNode').click();
      item.onclick=()=>{
        const d=item.dataset;
        if(d.repo!==undefined) selectRepo(repositories[Number(d.repo)]);
        if(d.plan){planId=d.plan;index=0;}
        if(d.node!==undefined){
          index=Number(d.node);
          return render(true);
        }
        if(d.kind){kind=d.kind;resourceId='';}
        if(d.resource){kind=d.resource;resourceId=d.key;page='resources';setSettingsTab(page);}
        render();
      };
    }
    if($('resourceSearch')) $('resourceSearch').oninput=e=>{
      const query=e.target.value.trim().toLowerCase();
      for(const row of container.querySelectorAll('.settings-item,[data-resource-row]')) row.hidden=!row.textContent.toLowerCase().includes(query);
      if($('resourceEmpty')) $('resourceEmpty').hidden=!!container.querySelector('[data-resource-row]:not([hidden])');
    };
  }
  render();
}
