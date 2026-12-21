(() => {
  'use strict';
  const root = document.getElementById('listing-workbench');
  const $ = id => document.getElementById('ls-' + id);
  const form = $('input'), editor = $('editor');
  const labels = {title:'标题', bullets:'要点（每行一条）', description:'描述', attributes:'属性（JSON）', keywords:'关键词（每行一条）'};
  const states = {GENERATING:'正在生成', GENERATION_FAILED:'生成失败', DRAFT:'待修订', VALIDATED:'待审校',
    REVIEW_REQUIRED:'待审批', APPROVED:'已批准', SUPERSEDED:'历史版本'};
  const issues = {NAME_REQUIRED:'缺少商品名称', REQUIRED:'缺少必填值', PROOF_MISSING:'缺少证明来源或版本',
    AUTHORIZATION_MISSING:'缺少授权', AUTHORIZED_IMAGE_REQUIRED:'缺少已授权图片', WRONG_SKU:'规格不符',
    VARIANT_MISMATCH:'变体属性不符', NUMBER_OR_UNIT_CHANGED:'数值或单位改变', LANGUAGE_MISMATCH:'语言不符',
    LOCALIZATION_REQUIRED:'缺少译文', FACT_CONFLICT:'事实冲突', SOURCE_VERSION_REQUIRED:'缺少当前内容或版本',
    MAX_LENGTH:'超过长度限制', ENUM:'不在允许值内', FORBIDDEN:'包含禁用词', UNSUPPORTED_CLAIM:'内容无法对应证据',
    SPECIFICATION_REQUIRED:'缺少商品规格', BRAND_RULES_MISSING:'未核对品牌限制', POLICY_UNVERIFIED:'缺少政策版本',
    RULES_UNVERIFIED:'规则待核验'};
  const errors = {INVALID_REQUEST:'请检查必填资料、语言代码和规则格式', LISTING_VERSION_CONFLICT:'版本已变更，请从左侧重新打开',
    LISTING_CONTENT_INVALID:'文案格式不正确，请检查属性和列表', LISTING_REASON_REQUIRED:'请填写驳回原因',
    LISTING_FIELD_LOCKED:'请先解锁并保存版本', ACTION_ROLE_DENIED:'当前账号没有操作权限'};
  const node = (tag, text, cls) => {
    const el = document.createElement(tag);
    if (text !== undefined) el.textContent = text;
    if (cls) el.className = cls;
    return el;
  };
  const row = (...children) => {
    const el = node('div',undefined,'ls-row');
    el.append(...children);
    return el;
  };
  const json = value => JSON.stringify(value,null,2);
  const details = (label,value) => {
    const el = node('details');
    el.append(node('summary',label),node('pre',json(value)));
    return el;
  };
  let csrf, busy = false, activeId, lastRequest, copied;
  async function run(fn) {
    if (busy) return;
    busy = true;
    root.setAttribute('aria-busy','true');
    $('notice').textContent = '正在处理…';
    try {
      await fn();
      $('notice').textContent = '';
    } catch (e) {
      $('notice').textContent = e instanceof SyntaxError ? '请检查 JSON 格式。' : e.message;
    } finally {
      root.removeAttribute('aria-busy');
      busy = false;
    }
  }
  function button(label,fn,primary=false) {
    const el = node('button',label,primary ? 'ls-primary' : '');
    el.type = 'button';
    el.onclick = () => run(fn);
    return el;
  }
  async function api(path,body,key) {
    const res = await fetch('/api/v1/listing/' + path,body ? {method:'POST',body:JSON.stringify(body),
      headers:{'Content-Type':'application/json','X-CSRF-Token':csrf,...(key ? {'Idempotency-Key':key} : {})}} : {});
    if (res.status === 401) return location.replace('/login');
    const data = await res.json();
    if (!res.ok) throw Error(errors[data.error.code] || data.error.code);
    return data;
  }
  async function historyList() {
    const data = await api('drafts');
    $('mode').textContent = data.providerMode === 'replay' ? '回放模式 · 模拟生成和审校' : '模型模式 · 仅限本地草稿';
    $('new').hidden = !data.canCreate;
    $('history').replaceChildren(...data.items.map(item => {
      const el = button(item.sku,async () => show(await api('drafts/' + item.id)));
      el.dataset.id = item.id;
      el.append(node('small',[item.target.storeId,item.target.site,item.target.language,states[item.state]].join(' · ')));
      el.setAttribute('aria-current',String(activeId === item.id));
      return el;
    }));
    if (!data.items.length) $('history').append(node('p','暂无草稿'));
    if (!activeId && form.hidden) {
      if (data.canCreate) start();
      else if (data.items.length) show(await api('drafts/' + data.items[0].id));
      else editor.textContent = '暂无可审阅的草稿。';
    }
  }
  function addProof(kind='attribute',item={},language='') {
    const block = node('div',undefined,'ls-grid ls-proof');
    const select = node('select');
    select.name = 'kind';
    for (const [id,name] of Object.entries({name:'商品名',attribute:'属性',variant:'变体属性',claim:'授权卖点',
      image:'图片引用',keyword:'关键词',voc:'评论参考'})) select.add(new Option(name,id));
    select.value = kind;
    select.setAttribute('aria-label','资料类型');
    block.append(select);
    const inputs = {};
    for (const [key,label] of Object.entries({attribute:'属性名',value:'原文或图片引用',localized:'目标语言译文',
      source:'证明来源',version:'证明版本',authorization:'授权编号'})) {
      const el = node('input');
      el.name = key;
      el.placeholder = label;
      el.setAttribute('aria-label',label);
      el.value = key === 'localized' ? item.localized?.[language] || '' : item[key] || '';
      inputs[key] = el;
      block.append(el);
    }
    select.onchange = () => {
      inputs.attribute.hidden = !['attribute','variant'].includes(select.value);
      inputs.authorization.hidden = !['claim','image'].includes(select.value);
      inputs.localized.hidden = ['image','voc'].includes(select.value);
    };
    select.onchange();
    block.append(button('移除',() => block.remove()));
    $('evidence').append(block);
  }
  function start(data) {
    activeId = null;
    lastRequest = null;
    copied = data;
    for (const el of $('history').children) el.removeAttribute('aria-current');
    editor.replaceChildren();
    form.hidden = false;
    form.reset();
    $('preflight').replaceChildren();
    $('evidence').replaceChildren();
    if (!data) {
      ['name','attribute','image'].forEach(kind => addProof(kind));
      return;
    }
    const fields = form.elements;
    const rules = data.rules || {};
    for (const [k,v] of Object.entries({...data.target,spu:data.spu,sku:data.sku,sourceLanguage:data.sourceLanguage,
      productVersion:data.productVersion,instructions:data.instructions,ruleSource:rules.source,ruleVersion:rules.version,
      forbidden:rules.forbidden,brand:data.brandRestrictions,policies:data.policyRestrictions,policyVersion:data.policyVersion,
      originalVersion:data.original?.version,original:data.original ? json(data.original.content) : '',
      limits:json({required:rules.required,requiredAttributes:rules.requiredAttributes,maxLength:rules.maxLength,enums:rules.enums})}))
      fields[k].value = v ?? '';
    fields.brandChecked.checked = data.brandRestrictions !== null;
    for (const e of data.evidence) addProof(e.kind==='attribute' && Object.hasOwn(data.variant,e.attribute) ?
      'variant' : e.kind,e,data.target.language);
  }
  $('add').onclick = () => addProof();
  $('new').onclick = () => start();
  function inputData() {
    const field = key => form.elements[key].value.trim();
    const list = key => field(key).split(/[,，]/).map(v=>v.trim()).filter(Boolean);
    const target = Object.fromEntries(['storeId','platform','site','category','language'].map(k=>[k,field(k)]));
    if (copied && (copied.sku!==field('sku') || copied.spu!==field('spu') ||
        copied.sourceLanguage!==field('sourceLanguage') || Object.keys(target).some(k=>copied.target[k]!==target[k]))) {
      throw Error('复制的证明与原规格和目标绑定。更换商品、站点、店铺、类目或语言时，请新建并重新核验资料。');
    }
    const evidence = [], variant = Object.create(null);
    for (const block of $('evidence').children) {
      const get = key => block.querySelector('[name="'+key+'"]').value.trim();
      const kind = get('kind'), value = get('value');
      if (!value) continue;
      if (kind === 'variant') variant[get('attribute')] = value;
      evidence.push({id:'E'+(evidence.length+1),kind:kind==='variant'?'attribute':kind,sku:field('sku'),value,
        attribute:['attribute','variant'].includes(kind)?get('attribute'):null,source:get('source')||null,
        version:get('version')||null,authorization:get('authorization')||null,
        localized:get('localized')?{[target.language]:get('localized')}:{}});
    }
    const original = field('originalVersion') || field('original');
    return {target,evidence,variant,spu:field('spu'),sku:field('sku'),productVersion:field('productVersion'),
      sourceLanguage:field('sourceLanguage'),instructions:field('instructions'),
      rules:{...JSON.parse(field('limits')),target,version:field('ruleVersion')||null,source:field('ruleSource')||null,
        forbidden:list('forbidden')},brandRestrictions:form.elements.brandChecked.checked?list('brand'):null,
      policyVersion:field('policyVersion')||null,policyRestrictions:list('policies'),mode:original?'UPDATE':'NEW',
      original:original?{sku:field('sku'),target,version:field('originalVersion'),content:JSON.parse(field('original'))}:null};
  }
  function report(v) {
    const box = node('div',undefined,'ls-check');
    box.append(node('strong',v.valid?'校验通过':'请核对以下项目'));
    for (const i of v.issues) box.append(node('div',[i.field,issues[i.code]||i.code,i.detail,i.limit,i.allowed?.join(' / ')].filter(Boolean).join(' · '),'ls-error'));
    const names = {material:'材质',size:'尺寸',keywords:'关键词来源'};
    if (v.missing.length) box.append(node('p','未提供：'+v.missing.map(key=>names[key] || key).join('、')));
    return box;
  }
  form.onsubmit = e => {
    e.preventDefault();
    run(async () => {
      const data = inputData();
      if (e.submitter?.value !== 'generate') {
        $('preflight').replaceChildren(report(await api('validate',data)));
        return;
      }
      const hash = JSON.stringify(data);
      if (lastRequest?.hash !== hash) lastRequest = {hash,key:Array.from(crypto.getRandomValues(new Uint32Array(4))).join('-')};
      show(await api('drafts',data,lastRequest.key));
      await historyList();
    });
  };
  function show(d) {
    activeId = d.id;
    root.scrollIntoView({block:'start'});
    for (const el of $('history').children) el.setAttribute('aria-current',String(el.dataset.id === activeId));
    form.hidden = true;
    const path = 'drafts/'+d.id;
    const ref = {version:d.version,contentHash:d.contentHash};
    async function action(endpoint,body={}) {
      show(await api(path+'/'+endpoint,{...ref,...body}));
      await historyList();
    }
    const target = d.input.target;
    editor.replaceChildren(row(node('h2',d.input.sku),node('strong',states[d.state])),
      node('p',[target.storeId,target.platform,target.site,target.category,target.language].join(' · ')));
    if (!$('new').hidden) editor.append(button('复制资料新建草稿',()=>start(d.input)));
    editor.append(details('冻结资料与规则',d.input));
    if (!d.content) return;
    const version = node('select');
    version.setAttribute('aria-label','查看版本');
    for (let i=d.latestVersion;i>0;i--) version.add(new Option('版本 '+i,i));
    version.value = d.version;
    version.onchange = () => run(async()=>show(await api(path+'?version='+version.value)));
    editor.append(row(version,node('p',d.createdBy+' · '+new Date(d.createdAt).toLocaleString())),report(d.validation));
    if (Object.keys(d.validation.translations).length)
      editor.append(details('模型译文草稿 · 请对照原文核验',d.validation.translations));
    const inputs={}, locks={}, rewrite={};
    for (const [key,label] of Object.entries(labels)) {
      const value = d.content[key];
      const el = node('textarea'), lock=node('input'), regen=node('input');
      lock.type = regen.type = 'checkbox';
      lock.checked = d.lockedFields.includes(key);
      lock.disabled = !d.canEdit;
      regen.disabled = el.disabled = !d.canEdit || lock.checked;
      el.value = Array.isArray(value)?value.join('\n'):typeof value==='string'?value:json(value);
      el.setAttribute('aria-label',label);
      const a=node('label','锁定','ls-inline'),b=node('label','重新生成','ls-inline');
      a.prepend(lock);
      b.prepend(regen);
      const heading=row(node('strong',label),a);
      if (d.canEdit && key!=='attributes') heading.append(b);
      regen.onchange=()=>{el.disabled=regen.checked;};
      editor.append(heading,el);
      inputs[key]=el;
      locks[key]=lock;
      rewrite[key]=regen;
    }
    editor.append(details('逐字段差异',d.changes),details('主张与证明',d.validation.claimEvidenceMap),
      node('p','内容摘要 '+d.contentHash));
    if (d.review) editor.append(node('strong','A08 · '+d.review.summary),node('p',d.review.issues.join(' / ')));
    if (d.approval) editor.append(details(d.approvalValid?'审批记录':'历史审批或驳回记录',d.approval));
    if (d.canEdit) {
      const instructions=node('input');
      instructions.placeholder='局部改写要求（可选）';
      const save=button('保存新版本',async()=>{
        const changes={},lockedFields=[],selected=[];
        for (const [k,el] of Object.entries(inputs)) {
          if (locks[k].checked) lockedFields.push(k);
          if (rewrite[k].checked) selected.push(k);
          if (el.disabled) continue;
          const val = k==='attributes'?JSON.parse(el.value):Array.isArray(d.content[k])?
            el.value.split('\n').map(t=>t.trim()).filter(Boolean):el.value.trim();
          if (json(val)!==json(d.content[k])) changes[k]=val;
        }
        await action('revisions',{changes,lockedFields,rewrite:selected,instructions:instructions.value});
      },true);
      const actions=row(save);
      if (d.state==='VALIDATED') {
        const review=button('提交 A08 审校',()=>action('review'));
        actions.append(review);
        for (const input of [...Object.values(inputs),...Object.values(locks),...Object.values(rewrite),instructions])
          input.oninput=()=>{review.disabled=true;};
      }
      editor.append(node('p','可组合已有证据原文。保存新版本后需重新审校和审批。'),instructions,actions);
    }
    if (d.canApprove) {
      const note=node('textarea');
      note.placeholder='审批意见（驳回时必填）';
      const decide=decision=>action('approval',{decision,reason:note.value});
      editor.append(note,row(button('驳回',()=>decide('REJECT')),button('批准当前版本',()=>decide('APPROVE'),true)));
    }
  }
  function load() {
    if (root.hidden) return;
    run(async () => {
      const res=await fetch('/auth/session');
      if (!res.ok) return location.replace('/login');
      const auth=await res.json();
      csrf=auth.csrfToken;
      const select=form.elements.storeId;
      if (!select.length) for (const id of auth.identity.storeIds) select.add(new Option(id,id));
      await historyList();
    });
  }
  window.addEventListener('hub-route-change',load);
  load();
})();
