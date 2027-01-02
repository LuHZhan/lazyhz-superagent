import {triggerLabel} from './verification-knowledge.js';
// 只使用当前尝试的持久化记录。设备工具按调用串行留证，异常中断时可能没有报告。
const observe = new Set(['device_screenshot','device_ui_tree','device_logs']);
const names = {
  review_criteria:'Reviewer 独立检查点', review_draft:'Writer 测试程序', review_decision:'Reviewer 审查意见',
  review_preflight:'SA 预检错误', review_evidence:'Reviewer 证据复核',
  review_diagnosis:'Reviewer 诊断意见（不改变机器判定）',
  review_proposal:'Writer 修订建议（未审查、未执行）',
  ontology_build:'项目本体与证据缺口', ontology_snapshot:'项目知识版本与验收范围',
  device_session:'设备版本回执', device_screenshot:'截图', device_ui_tree:'界面树', device_logs:'设备日志',
  program_probe:'Python 试跑', probe_device:'试跑设备回执', program_device:'正式设备回执',
  program_report:'程序报告', program_request:'已审程序摘要',
  vac_request:'核验请求', vac_report:'VaC 报告', vac_step:'动作结果', vac_receipt:'设备回执',
  rule_gap:'规则生成说明', vac_error:'执行异常', vac_source:'原始界面树', vac_focus:'焦点检查', coding_patch:'开发改动',
};
const actions = {
  tap:'点击', type_text:'输入公开文本', swipe:'滑动', back:'返回键', find:'定位', bounds:'读取边界',
  wait_until:'等待可见', require:'确认可见', visible:'读取可见性',
  find_element:'查找元素', read_visibility:'读取可见性', tap_element:'点击元素',
  wait_until_visible:'等待元素出现', tap_outside:'点击外部', open_dialog:'打开弹层',
  check_visibility:'检查可见性', swipe_down:'向下滑动', press_back:'返回',
  read_position:'读取位置', open_detail:'打开详情', return_to_list:'返回列表',
};
export function fileTitle(file){
  return names[file.kind] || names[file.tool] || file.tool || file.kind;
}

export function devicePreparation(step, attempt, run) {
  const device=step?.device;
  if(!device) return {text:'专用设备 · 无独立版本回执',tone:'sub'};
  const target=attempt?.input?.repositories.find(repo=>repo.id===step.repository_id)?.commit_id;
  const proof=run?.artifacts.find(f=>f.attempt_id===attempt?.id && f.kind==='device_session');
  const receipt=proof?.detail;
  const goal=target?'目标 '+target.slice(0,9)+' · ':'';
  if(proof?.damaged) return {text:goal+'设备回执摘要不匹配',tone:'fail'};
  if(receipt){
    const parts=[device];
    if(receipt.recovered_sessions) parts.push('已回收 '+receipt.recovered_sessions+' 个残留会话');
    if(receipt.app_restarted) parts.push('已重启目标应用，保留本地数据');
    if(receipt.reused) parts.push('沿用上一节点的设备会话，保留当前页面');
    const matched=target && receipt.commit_id===target;
    parts.push(goal+'实载 '+receipt.commit_id.slice(0,9));
    if(!matched) parts.push('版本未核实');
    return {text:parts.join(' · '),tone:matched?'pass':'fail',ready:!!matched};
  }
  if(attempt?.status==='failed_execution'){
    return {text:goal+'设备准备失败 · '+attempt.error,tone:'fail'};
  }
  if(run?.waitingDevice && run.attempts.at(-1)?.id===attempt?.id) return {text:'等待设备 · '+device,tone:'sub'};
  const hint=attempt?.status==='running'?'正在准备设备并核对应用版本':
    attempt?'尚无设备版本回执':'新会话会重启应用，连续复用同一会话时保留页面';
  return {text:goal+hint,tone:'sub'};
}

export function collectChecks(attempt, files){
  if(!attempt) return [];
  const calls=[];
  let call;
  for(const f of files){
    if(f.attempt_id!==attempt.id || !f.kind.startsWith('vac_')) continue;
    const d=f.detail;
    if(f.kind==='vac_request'){
      call={id:f.id,criterion:d?.criterion_id,request:d?.data,steps:[],records:[]};
      calls.push(call);
    }
    if(!call) continue;
    call.records.push(f);
    if(f.damaged) call.error='原始记录摘要不匹配';
    if(f.kind==='vac_step') call.steps.push(d?.data);
    if(f.kind==='vac_error') call.error=d?.data.reason || '执行异常';
    if(f.kind==='vac_report' && d) {
      call.report=d;
      call.records=call.records.filter(row=>d.references.includes(row.id));
      call=null;
    }
  }
  // 现场证据保留 Tester 的原文。节点结果不能当成所有验收项的独立判定。
  for(const item of attempt.output?.evidence||[]){
    const records=files.filter(f=>f.attempt_id===attempt.id && observe.has(f.tool) && item.references.includes(f.id));
    if(records.length) calls.push({id:records[0].id+'-'+item.criterion_id,criterion:item.criterion_id,item,records});
  }
  for(const c of calls){
    c.status=c.error?'failed_execution':c.item?'observation':c.report?.result ||
      (attempt.status==='running'?'running':attempt.status==='cancelled'?'cancelled':'failed_execution');
  }
  return calls;
}

export function evidenceView({$, escapeText, icon, labels, shade, path}){
  const esc=value=>escapeText(String(value));
  const json=value=>'<pre>'+esc(JSON.stringify(value,null,2))+'</pre>';
  const label=status=>status==='observation'?'现场证据':labels[status];
  const tone=status=>status==='observation'?'idle':shade(status);
  const value=v=>v===null || v===undefined?'未知':esc(JSON.stringify(v));
  const buttons=[...$('vacViewer').querySelectorAll('[data-view]')];
  let programs=[], calls=[], criteria=[], reviews=[], current, piece, attempt;
  function link(f,original=false){
    const href=path()+'verification/artifacts/'+encodeURIComponent(f.id);
    const label=original?'打开原文件 ↗':esc(fileTitle(f))+' · '+esc(f.id.slice(0,8));
    const preview=original?'':` data-preview="${esc(f.id)}"`;
    return `<a target="_blank" rel="noopener" href="${href}"${preview}>${label}</a>`;
  }
  function preview(file){
    const content=$('nodeViewContent');
    $('nodeViewTitle').textContent=fileTitle(file)+' · '+file.id.slice(0,8);
    content.innerHTML=`<div>${link(file,true)}　<span class="sub">${file.size} B</span></div>
      ${file.summary?`<div><b>摘要</b><p>${esc(file.summary)}</p></div>`:''}
      <div class="original"></div>`;
    content.scrollTop=0;
    $('nodeView').showModal();
    showOriginal(file,content.querySelector('a').href,content.querySelector('.original'));
  }
  function steps(c){
    if(!c.request) return '';
    const items=c.request.steps.map((s,i)=>{
      const state=i<c.steps.length?'pass':i===c.steps.length && !c.report?tone(c.status):'idle';
      return `<li class="${state}"><i>${icon(state)}</i><div><b>${esc(actions[s.action]||s.action)}</b>
        <code>${esc(s.action)}${s.target?' · '+esc(s.target):''}</code></div></li>`;
    });
    return `<ol class="vac-steps">${items.join('')}</ol>`;
  }
  function verdict(c){
    if(c.error) return `<p class="fail">执行异常 · ${esc(c.error)}</p>`;
    if(c.item) return `<div class="vac-result"><p>预期　${esc(c.item.expected)}</p><p>实测　${esc(c.item.observed)}</p></div>`;
    if(!c.report) return `<p class="sub">${c.status==='running'?'正在核验，等待最终观测':'调用未完成，没有业务判定'}</p>`;
    const rows=c.report.assertions.map(r=>`<div class="vac-assert"><code>${esc(r.target)}.${esc(r.property)}</code>
      <span>预期 <b>${value(r.expected)}</b></span><span>实测 <b>${value(r.observed)}</b></span>
      <b class="${tone(r.result)}">${esc(label(r.result))}</b></div>`);
    return `<div class="vac-result"><div class="vac-head"><b>VaCOracle 判定</b><span class="sub">调用已完成</span></div>
      ${rows.join('')}${c.report.result==='inconclusive'||!rows.length?'<p>'+esc(c.report.summary)+'</p>':''}</div>`;
  }
  function open(id,view){
    current=calls.find(c=>c.id===id);
    if(!current) return;
    const c=current;
    piece=view || (c.item || c.error?'records':c.report?'report':'request');
    $('vacMeta').textContent=[c.criterion,criteria.find(ac=>ac.id===c.criterion)?.description,label(c.status)].filter(Boolean).join(' · ');
    const versions=(attempt.input?.repositories||[]).map(r=>r.id+' @ '+r.commit_id.slice(0,9));
    $('vacVersion').textContent=['第 '+attempt.attempt_no+' 次尝试',...versions].join(' · ');
    for(const b of buttons){
      b.hidden=b.dataset.view==='request'?!c.request:b.dataset.view==='report'?!c.report:false;
      b.setAttribute('aria-pressed',String(b.dataset.view===piece));
    }
    const body=$('vacBody');
    body.innerHTML=piece==='request'?json({criterion_id:c.criterion,request:c.request}):
      piece==='report'?verdict(c)+json(c.report):verdict(c)+c.records.map(f=>
        `<details data-material="${esc(f.id)}"><summary>${esc(fileTitle(f))} · ${esc(f.id.slice(0,8))}</summary>
          <div>${link(f,true)}<div class="original"></div></div></details>`).join('');
    body.scrollTop=0;
    if(!$('vacViewer').open) $('vacViewer').showModal();
  }
  $('vacBody').addEventListener('toggle',e=>{
    const el=e.target;
    if(!el.open || !el.dataset.material) return;
    const box=el.querySelector('.original');
    if(box.childNodes.length) return;
    const file=current.records.find(f=>f.id===el.dataset.material);
    showOriginal(file,el.querySelector('a').href,box);
  },true);
  function ontologyDetails(data){
    const links=Object.entries(data.coverage).map(([id,ref])=>
      `<p><b>${esc(id)}</b>　${esc(ref.screen)} · ${esc(ref.target)} · ${esc(ref.trigger||'仅核对状态')}</p>`);
    const gaps=Object.entries(data.gaps).map(([id,reason])=>`<p><b>${esc(id)}</b>　${esc(reason)}</p>`);
    const pages=Object.entries(data.pages).map(([screen,page])=>{
      const items=Object.entries(page.instances).map(([name,item])=>{
        const sources=item.sources.map(source=>esc(source.path)+' L'+esc(source.line)).join('、');
        const seen=data.observations[screen]?.[name]===true?'准备时已定位':'准备时未确认';
        return `<p><b>${esc(item.label||name)}</b> · ${esc(item.class)} · ${seen}<br>
          <code>${esc(name)} → ${esc(item.id||item.description)}</code><br>${sources}</p>`;
      });
      return `<details open><summary>${esc(screen)} · v${esc(data.versions[screen])} ·
        ${data.reused.includes(screen)?'复用':'新发布'}</summary>${items.join('')}</details>`;
    });
    return `${links.length?'<h3>本次验收关联</h3>'+links.join(''):''}
      ${gaps.length?'<h3>证据缺口</h3>'+gaps.join(''):''}${pages.join('')}
      <details><summary>完整定义与来源摘要</summary>${json(data)}</details>`;
  }
  async function showOriginal(file,href,box){
    if(file.damaged){box.textContent='摘要不匹配，请核对原始记录';return;}
    if(file.mime_type==='image/png'){
      const image=new Image();
      image.alt='本次设备截图';
      image.onerror=()=>{box.textContent='截图读取失败，可通过上方链接查看原始记录';};
      image.src=href;
      box.append(image);
      return;
    }
    box.textContent='读取中…';
    try{
      if(file.detail){box.innerHTML=json(file.detail);return;}
      const response=await fetch(href);
      if(!response.ok) throw Error('无法读取本次依据');
      const pre=document.createElement('pre');
      if(file.mime_type.startsWith('application/json')){
        const data=await response.json();
        if(file.kind==='ontology_snapshot'){
          box.innerHTML='<h3>项目知识 v'+esc(data.version)+'</h3>'+
            Object.entries(data.dependencies).map(([key,n])=>'<p>'+esc(key)+' · 本体 v'+esc(n)+
              (data.frameworks?.[key]?' · 项目声明 '+esc(data.frameworks[key]):'')+'</p>').join('')+
            Object.values(data.resolved).map(record=>{
              const sources=Object.values(record.evidence).filter(e=>e.path).map(e=>esc(e.path)+' L'+esc(e.line));
              return '<p><b>'+esc(record.id)+'</b> · '+esc(record.term.definition)+'<br>'+sources.join('、')+'</p>';
            }).join('')+
            Object.entries(data.gaps).map(([key,reason])=>'<p>'+esc(key)+' · '+esc(reason)+'</p>').join('')+json(data);
          return;
        }
        if(file.kind==='ontology_build'){
          box.innerHTML=ontologyDetails(data);
          return;
        }
        pre.textContent=data.data?.xml || JSON.stringify(data,null,2);
      }else pre.textContent=await response.text();
      box.replaceChildren(pre);
    }catch(error){box.textContent=error.message;}
  }
  $('closeVac').onclick=()=>$('vacViewer').close();
  $('vacViewer').onclose=()=>{current=null;$('vacBody').replaceChildren();};
  for(const b of buttons) b.onclick=()=>open(current.id,b.dataset.view);
  function update(a,files,items){
    attempt=a;
    criteria=items;
    reviews=a?files.filter(f=>f.attempt_id===a.id && f.kind.startsWith('review_')):[];
    programs=a?files.filter(f=>f.attempt_id===a.id && (f.kind.startsWith('program_') || f.kind==='probe_device')):[];
    calls=collectChecks(a,files);
    if(!current) return;
    const next=calls.find(c=>c.id===current.id);
    if(!next) $('vacViewer').close();
    else if(next.status!==current.status || next.records.length!==current.records.length) open(current.id,piece);
  }
  function reviewHistory(){
    if(!reviews.length) return '';
    const decisions={execute:'批准执行',changes_requested:'退回修改',confirm:'认可原判',test_defect:'测试缺陷',
      product_defect:'产品差异',inconclusive:'证据不足',unavailable:'诊断未完成'};
    const entries=reviews.map(f=>{
      const d=f.damaged?null:f.detail;
      const detail=d?.points ? Object.entries(d.points).map(([k,v])=>k+' · '+v.join(' / ')).join('\n')
        : d?.program?.source ? [d.program.start,d.program.design,d.program.source,d.digest].join('\n\n')
        : d?.program ? JSON.stringify(d.program,null,2) : d?.reason;
      const status=[d?.revision?'第 '+d.revision+' 版':'',decisions[d?.decision],d?.digest?.slice(0,10)].filter(Boolean);
      const trial=d?.program?.probe_id && programs.find(p=>p.kind==='program_probe' && p.id===d.program.probe_id);
      const session=d?.session?'会话 '+d.session.slice(-8):'';
      return `<details><summary>${esc(fileTitle(f))}　${esc(status.join(' · '))}</summary>
        <p class="sub">${esc(session)}　${link(f)}</p>
        ${trial?`<p>送审试跑　${link(trial)}</p>`:''}
        <pre>${esc(f.damaged?'记录摘要不匹配':detail||'记录不可用')}</pre></details>`;
    });
    return `<section class="vac-card vac-reviews"><strong>本次程序与独立审查</strong>
      <p class="sub">Runtime 执行已审程序并独立判定。通过后直接提交结果，失败或证据不足时另附诊断意见。</p>
      ${entries.join('')}</section>`;
  }
  function panel(a, criterionId){
    const review=reviewHistory();
    if(programs.length){
      const report=programs.find(f=>f.kind==='program_report');
      const data=report?.detail?.receipt;
      const observations=Object.entries(data?.checks||{}).filter(([id])=>!criterionId || criterionId===id)
        .map(([id,c])=>`<p><b>${esc(id)}</b>　${esc(c.observed)}</p>`).join('');
      const byId=new Map(programs.map(f=>[f.id,f]));
      const deviceEvents=(events,kind)=>(events||[]).map(event=>{
        const f=byId.get(event.ref);
        return `<li>${esc(actions[event.action]||event.action)} ${esc(event.args.join(', '))}　${f?.kind===kind?link(f):'回执缺失'}</li>`;
      });
      const stages=programs.filter(f=>f.kind==='program_probe').map((f,index)=>{
        const trial=f.detail?.receipt;
        const events=deviceEvents(trial?.events,'probe_device');
        const message=f.damaged?'试跑记录摘要不匹配':trial?.error||trial?.log;
        return `<details><summary>第 ${index+1} 次 · ${events.length} 份设备回执</summary>
          <p>${link(f)}</p>${message?`<pre>${esc(message)}</pre>`:''}<ol>${events.join('')}</ol></details>`;
      });
      const receipts=deviceEvents(data?.events,'program_device');
      const state=report?.damaged?'报告摘要不匹配':a?.error||data?.error||a?.output?.summary||'正在探索或等待审核';
      return review+`<section class="vac-card"><strong>Python 沙箱验证</strong>
        <details><summary>探索试跑 · ${stages.length}</summary>${stages.join('')}</details>
        <p>${report?link(report):''}　${esc(state)}</p>${observations}
        ${receipts.length?`<details><summary>正式执行回执 · ${receipts.length}</summary><ol>${receipts.join('')}</ol></details>`:''}
        ${criterionId?'<button type="button" data-all-checks>查看全部核验记录</button>':''}</section>`;
    }
    if(criterionId){
      const matches=calls.filter(c=>c.criterion===criterionId);
      const heading=`<div class="vac-filter"><strong>${esc(criterionId)}</strong>
        <button type="button" data-all-checks>查看全部核验记录</button></div>`;
      return heading+(matches.length?cards(matches):'<p class="empty">此项暂无核验记录</p>')+review;
    }
    if(!calls.length){
      const msg=a?.error || a?.output?.uncertainty?.reason || (a?.status==='running'?'正在准备 VaC 规则':'本次尝试还没有核验记录');
      return review+'<p class="empty">'+esc(msg)+'</p>';
    }
    return review+cards(calls);
  }
  function cards(records){
    return records.map(c=>{
      const title=criteria.find(ac=>ac.id===c.criterion)?.description;
      return `<section class="vac-card">
        <div class="vac-head"><code>${esc(c.criterion||'—')}</code><strong>${esc(title||'核验记录')}</strong>
        <span class="badge ${tone(c.status)}">${esc(label(c.status))}</span></div>
        ${c.request?.ontology?`<p class="sub">项目本体　${esc(c.request.ontology.screen)} · v${esc(c.request.ontology.version)}
          · ${esc(c.request.ontology.target)}${c.request.ontology.trigger?' · '+esc(triggerLabel(c.request.ontology.trigger)):''}</p>`:''}
        ${steps(c)}${verdict(c)}
        <div class="vac-links">${c.request?`<button data-call="${esc(c.id)}" data-part="request">核验请求</button>`:''}
        ${c.report?`<button data-call="${esc(c.id)}" data-part="report">核验报告</button>`:''}
        <button data-call="${esc(c.id)}" data-part="records">原始依据 · ${c.records.length}</button></div>
        </section>`;
    }).join('');
  }
  function criterion(id){
    const data=programs.find(f=>f.kind==='program_report')?.detail?.receipt;
    const measured=data?.checks[id];
    if(measured && !data.error && attempt?.output){
      const status=measured.passed===null?'inconclusive':measured.passed?'pass':'fail';
      return {status,tone:tone(status),body:`<p>${esc(label(status))} · ${esc(measured.observed)}</p>`};
    }
    const list=calls.filter(c=>c.criterion===id);
    if(!list.length) return null;
    const c=list.find(c=>c.status==='fail') || list.find(c=>c.status==='failed_execution') ||
      list.find(c=>c.status==='inconclusive') || list.find(c=>c.status==='running') || list.at(-1);
    const title=c.error || c.item?.observed || c.report?.summary;
    return {status:c.status, tone:tone(c.status), body:`<button class="vac-check" data-call="${esc(c.id)}">
      ${esc(label(c.status))}${title?' · '+esc(title):''}　›</button>`};
  }
  return {update, panel, criterion, link:f=>link(f), open, preview, reviewHistory};
}
