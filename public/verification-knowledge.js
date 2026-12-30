// 维护请求、编辑中的规格和已确认验收清单分别管理。只提交逻辑标识。
export function knowledgeLabel(entry) {
  const {terms, relations, constraints} = entry.counts;
  return 'v' + entry.version + ' · ' + terms + ' 个术语 · ' + relations + ' 条关系 · ' + constraints + ' 条约束';
}

export function triggerLabel(trigger) {
  if (!trigger) return '只核对状态';
  if (typeof trigger === 'string') return trigger;
  if (trigger.action === 'back') return '返回键';
  if (trigger.action === 'swipe') {
    const direction = {up:'上',down:'下',left:'左',right:'右'}[trigger.direction];
    return '从 ' + trigger.target + ' 向' + direction + '滑动';
  }
  return '点击 ' + trigger.target + (trigger.exclude ? '（排除 ' + trigger.exclude + '）' : '');
}

export function specLabel(spec) {
  const property = spec.property === 'visible' ? '可见' : '位置不变';
  return [spec.step_id, '页面 ' + spec.screen, ...spec.prepare.map(name=>'点击 ' + name),
    triggerLabel(spec.trigger), spec.target + ' ' + property + ' = ' + (spec.expected ? '是' : '否')].join(' → ');
}

export function buildSpec(input, targets) {
  const prepare = input.prepare.split(/[,，]/).map(v=>v.trim()).filter(Boolean);
  if (prepare.length>29 || prepare.some(name=>!targets.includes(name))) {
    throw Error('准备步骤最多 29 个，请填写已发布的控件名。');
  }
  if (![input.screen,input.target].every(name=>targets.includes(name))) throw Error('请选择页面和核对目标。');
  if (!['true','false'].includes(input.expected)) throw Error('请确认预期。');
  let trigger = null;
  if (input.action) {
    const target = input.action==='back' ? input.target : input.touch;
    if (!targets.includes(target)) throw Error('请选择已发布的触发控件。');
    trigger = {action:input.action==='outside'?'tap':input.action,target};
    if (input.action==='outside') {
      if (target===input.target) throw Error('外部点击区域不能是被排除的核对目标。');
      trigger.exclude = input.target;
    }
    if (input.action==='swipe') trigger.direction = input.direction;
  }
  if (prepare.includes(input.target) || prepare.includes(trigger?.target)) throw Error('准备阶段不能提前操作核对或触发目标。');
  return {step_id:input.step,screen:input.screen,target:input.target,prepare,trigger,
    property:input.property,expected:input.expected==='true'};
}

export function knowledgeEditor($, publish) {
  const maintenance = $('knowledgeDialog'), editor = $('specDialog');
  $('cancelKnowledge').onclick = ()=>maintenance.close();
  $('cancelSpec').onclick = ()=>editor.close();
  function openKnowledge(knowledge) {
    const select = $('knowledgeRepo');
    select.replaceChildren(...Object.keys(knowledge.repositories).map(key=>new Option(key,key)));
    function refresh() {
      const current = knowledge.repositories[select.value];
      $('knowledgeStatus').textContent = current.error || (current.version
        ? '当前版本 ' + knowledgeLabel(current) + (current.targets.length ? ' · 可用控件 ' + current.targets.join('、') : '')
        : '尚未初始化。请按实际技术栈选择依赖。');
      $('knowledgeFocus').value = '';
      $('domainChoices').replaceChildren(...knowledge.domains.map(name=>{
        const label = document.createElement('label');
        const checkbox = document.createElement('input');
        checkbox.type = 'checkbox';
        checkbox.value = name;
        checkbox.checked = Object.hasOwn(current.dependencies,name);
        const declared = current.frameworks?.[name];
        const latest = knowledge.domainVersions?.[name];
        const pinned = current.dependencies[name];
        const available = latest && latest!==pinned ? ' · 可用 v'+latest : '';
        label.append(checkbox,name+(pinned?' · 已用 v'+pinned:'')+available
          +(declared?' · 项目声明 '+declared:''));
        return label;
      }));
      update();
    }
    const domains = ()=>[...$('domainChoices').querySelectorAll('input:checked')].map(input=>input.value);
    const update = ()=>{
      $('publishDomains').disabled = !domains().length;
      $('publishKnowledge').disabled = !!knowledge.repositories[select.value].error || !domains().length;
    };
    $('domainChoices').onchange = update;
    select.onchange = refresh;
    refresh();
    $('publishDomains').onclick = ()=>{
      const names = domains();
      const previous = Object.fromEntries(names.map(name=>[name,knowledge.domainVersions?.[name] ?? null]));
      maintenance.close();
      publish({domains:names,previous},true);
    };
    $('knowledgeForm').onsubmit = event=>{
      event.preventDefault();
      const repository_id = select.value;
      const previous = knowledge.repositories[repository_id].version;
      maintenance.close();
      publish({repository_id,previous,domains:domains(),focus:$('knowledgeFocus').value.trim()});
    };
    maintenance.showModal();
  }

  function editSpec(item, steps, knowledge, save) {
    const spec = item.vac, trigger = spec?.trigger;
    const field = key=>$('spec'+key);
    const step = field('Step'), action = field('Action');
    field('Description').textContent = item.description;
    field('Error').textContent = '';
    step.replaceChildren(...steps.map(s=>new Option(s.repository_id+' · '+s.name,s.id)));
    if (spec) step.value = spec.step_id;
    let targets = [];
    function refresh() {
      const repo = steps.find(s=>s.id===step.value)?.repository_id;
      const entry = knowledge?.repositories[repo];
      targets = entry?.targets || [];
      field('Status').textContent = targets.length
        ? '知识 v'+entry.version+' · '+targets.join('、')
        : '此节点没有可用控件。请检查节点或在「项目知识」中维护映射。';
      const original = step.value===spec?.step_id;
      for (const [key,current] of [['Screen',spec?.screen],['Target',spec?.target],['Touch',trigger?.target]]) {
        const select = field(key);
        select.replaceChildren(new Option('请选择',''),...targets.map(name=>new Option(name,name)));
        if (original && targets.includes(current)) select.value = current;
      }
      field('Prepare').value = original?spec.prepare.join(', '):'';
    }
    function toggle() {
      const touch = ['tap','outside','swipe'].includes(action.value);
      field('TouchField').hidden = !touch;
      field('Touch').required = touch;
      field('DirectionField').hidden = action.value!=='swipe';
    }
    step.onchange = refresh;
    action.value = trigger?.exclude?'outside':trigger?.action || '';
    action.onchange = toggle;
    field('Direction').value = trigger?.direction || 'down';
    field('Property').value = spec?.property || 'visible';
    field('Expected').value = spec?String(spec.expected):'';
    refresh();
    toggle();
    $('clearSpec').hidden = !spec;
    $('clearSpec').onclick = ()=>{editor.close();save(null);};
    $('specForm').onsubmit = event=>{
      event.preventDefault();
      let value;
      try {
        value = buildSpec({step:step.value,screen:field('Screen').value,target:field('Target').value,
          prepare:field('Prepare').value,action:action.value,touch:field('Touch').value,
          direction:field('Direction').value,property:field('Property').value,expected:field('Expected').value}, targets);
      } catch (error) {
        field('Error').textContent = error.message;
        return;
      }
      editor.close();
      save(value);
    };
    editor.showModal();
  }
  return {openKnowledge,editSpec};
}
