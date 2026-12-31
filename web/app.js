/* S&OP workbench: all business records are persisted by the local service. */
const $ = (s, root = document) => root.querySelector(s);
const $$ = (s, root = document) => [...root.querySelectorAll(s)];
// Resolve from the loaded script so both standalone / and the IIS /sop/ mount work.
const serviceBase = (() => {
  if (typeof location === 'undefined') return ''; // Standalone unit-test context.
  const script = document.currentScript?.src;
  const directory = new URL('.', script || location.href).pathname;
  return directory === '/' ? '' : directory.replace(/\/$/, '');
})();
const frameAccount = typeof window === 'undefined' ? null : window.sopFrameAccount;
const access = {gateway:!!serviceBase,canWrite:!serviceBase && !frameAccount,canManageModels:false,user:'',message:serviceBase?'正在连接业务服务…':''};
const hasTrustedOperator = () => !!frameAccount || access.gateway || !!access.user;
const writeActions = new Set(['correct-record','weekly-keep','weekly-edit','committee-backfill','grid-save','manage-products','new-model','new-product','rename-model','edit-first','bulk-plan','export-plan','import-plan','detail-edit','edit-receipts','edit-meeting-date','create-snapshot','view-save','view-delete','view-import-local']);
const readOnlyMessage = '当前服务暂停写入或连接校验未通过，请稍后重试或联系维护人员。';
function serviceUrl(path) {
  if (typeof path !== 'string' || !path.startsWith('/api/') || /[\\\r\n]/.test(path)) throw new Error('无效的业务接口地址');
  return serviceBase + path;
}
function requireWrite() {
  if (access.canWrite) return;
  const error = new Error(access.message || readOnlyMessage);
  error.definite = true;
  throw error;
}
async function serviceFetch(path, options = {}, writeProbe = false) {
  const method = (options.method || 'GET').toUpperCase();
  const mutating = !['GET','HEAD'].includes(method);
  if (mutating && !(writeProbe && path === '/api/write-access')) requireWrite();
  if (frameAccount) {
    const identity = frameAccount.current;
    if (!identity) throw new Error('等待门户账号。');
    options = {...options, headers:{...options.headers, 'Sop-Frame-Identity':encodeURIComponent(JSON.stringify(identity))}};
  }
  let response;
  try { response = await fetch(serviceUrl(path), {credentials:'same-origin',...options}); }
  catch (cause) {
    const error = new Error('无法连接SOP业务服务，请确认计划工作台仍在运行后重试。');
    error.connection = true; error.cause = cause; throw error;
  }
  if (mutating && response.status === 403 && access.gateway) {
    if (!writeProbe && ['model_admin_required','correction_forbidden'].includes((await response.clone().json().catch(() => null))?.code)) return response;
    access.canManageModels = false;
    access.canWrite = false; access.message = readOnlyMessage; applyAccessControls();
    if (!writeProbe) {const error = new Error(readOnlyMessage);error.definite = true;throw error;}
  }
  return response;
}
function applyAccessControls() {
  const banner = $('#access-status');
  if (banner) {
    banner.hidden = (!access.gateway && !frameAccount) || access.canWrite;
    banner.textContent = access.canWrite ? '' : access.message || readOnlyMessage;
    banner.classList.toggle('read-only', !access.canWrite);
  }
  $$('[data-action],[data-edit],[data-catalog-edit],[data-catalog-bind],[data-catalog-retire],[data-catalog-delete],#generation-filter,#edit-dialog button[type="submit"]').forEach(control => {
    const mutating = writeActions.has(control.dataset?.action) || control.hasAttribute?.('data-edit') || control.hasAttribute?.('data-catalog-edit') || control.hasAttribute?.('data-catalog-bind') || control.hasAttribute?.('data-catalog-retire') || control.hasAttribute?.('data-catalog-delete') || control.id === 'generation-filter' || control.type === 'submit';
    const unavailable = mutating && !access.canWrite;
    if (unavailable) {
      if (!control.disabled) control.dataset.accessDisabled = 'true';
      control.disabled = true;
      control.title = readOnlyMessage;
    } else if (control.dataset?.accessDisabled === 'true') {
      control.disabled = false; delete control.dataset.accessDisabled;
    }
  });
  if (hasTrustedOperator()) $$('input[id$="-owner"]').forEach(control => {control.value = access.user;control.readOnly = true;control.setAttribute('aria-readonly','true');});
}
async function initializeAccess() {
  access.canManageModels = false;
  try {
    if (frameAccount) {
      access.message = '等待门户账号。';
      applyAccessControls();
      await frameAccount.ready;
    }
    const signal = typeof AbortSignal !== 'undefined' && AbortSignal.timeout ? AbortSignal.timeout(5000) : undefined;
    const response = await serviceFetch('/api/session', {signal});
    if (!response.ok) throw new Error('登录信息暂不可用');
    const session = await response.json();
    if (!session || !['gateway','console'].includes(session.mode) || (serviceBase && session.mode !== 'gateway') || typeof session.canWrite !== 'boolean') throw new Error('登录信息暂不可用');
    if (frameAccount && (!frameAccount.current || session.user !== frameAccount.current.account))
      throw new Error('门户账号与服务端会话不一致。');
    access.gateway = session.mode === 'gateway';
    const nextUser=typeof session.user === 'string' ? session.user.trim() : '';
    if(nextUser!==access.user){
      viewsRestored=false;
      tableViews={views:[],active:''};
      selectedView='';
      viewNameDraft=null;
    }
    access.user=nextUser;
    if (access.user) owner = access.user;
    access.canWrite = !access.gateway && session.canWrite;
    if (access.gateway) {
      if (!access.user.trim()) throw new Error('登录信息暂不可用');
      if (session.canWrite) {
        const check = await serviceFetch('/api/write-access', {method:'POST',headers:{'Content-Type':'application/json'},body:'{}',signal}, true);
        if (check.ok) {const permitted = await check.json();access.canWrite = permitted.canWrite === true || permitted.ok === true;}
      }
      access.message = access.canWrite ? '' : readOnlyMessage;
    }
    access.canManageModels = access.canWrite && session.canManageModels === true;
  } catch (error) {
    // A root-only legacy console has no session API. Subpath deployments fail closed.
    access.canWrite = !serviceBase && !access.gateway && !frameAccount;
    access.message = '暂时无法确认登录信息或服务状态，当前仅允许查看。请稍后刷新或联系维护人员。';
  }
  applyAccessControls();
  if (frameAccount && !access.user) throw new Error('门户账号与服务端会话未能核对。');
}
const esc = v => String(v ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const fmt = v => v == null ? '—' : Number(v).toLocaleString('zh-CN', {maximumFractionDigits: 2});
const conflictValue = c => v => c.kind==='catalog' ? esc(typeof v==='boolean'?(v?'使用中':'停用'):v??'—') : fmt(v);
const conflictField = c => c.kind==='catalog' ? ({brand:'品牌',model:'车型',version:'版本名称',active:'启用状态'})[c.field]||'目录' : c.month||'';
const pct = v => v == null ? '—' : `${Number(v).toFixed(1)}%`;
const brands = ['智界','享界','尊界','尚界','问界'];
const titles = {planning:'SOP计划表', 'option-split':'选配拆分', reconcile:'资料对账', history:'快照与计委', matching:'计划匹配率', adjustments:'计委调整复盘', 'operation-log':'操作记录'};
const historyAnalysisPages = ['history', 'matching', 'adjustments'];
function topNavPage(name = page) {
  return historyAnalysisPages.includes(name) ? 'history' : name;
}
function syncSubNav() {
  const subNav = $('#sub-nav');
  if (!subNav) return;
  const inGroup = historyAnalysisPages.includes(page);
  subNav.hidden = !inGroup || entryEditing;
  if (!inGroup) return;
  $$('[data-page]', subNav).forEach(b => {
    const current = b.dataset.page === page;
    b.classList.toggle('active', current);
    b.setAttribute('aria-current', current ? 'page' : 'false');
  });
}
const statusText = v => ({official:'正式成绩',incomplete:'数据未齐全',missing:'实绩待维护',pending:'待结算',in_progress:'考核月未结束',settled:'已结算',corrected:'已结算',future:'未到取数日',missing_decision:'缺少计委结论',missing_plan:'计委确认量缺失',undefined_zero:'双零口径待确认',zero_weight:'实际入库总量为 0',complete:'可计分'})[v] || v;
let state, page = 'planning', brand = '', model = '', query = '', target = '', metric = '', range = 'rolling';
let historyRange = 'recent';
let planYear = '';
let optionMix=null, optionMixError='', optionDimension='', optionRange='rolling', optionYear='', optionRequestId=0, optionExpanded=new Set();
// The old toggle text was ambiguous. Reset that saved choice once so the
// corrected model and version lock rows are visible; future choices persist.
const lockPreferenceKey = 'sop-show-locks-v2';
let showLocks = readBrowserPreference(lockPreferenceKey) !== 'false';
const stockPreferenceKey='sop-stock';
let showStock=readBrowserPreference(stockPreferenceKey)==='true';
const demandPreferenceKey = 'sop-show-demand';
let showDemand = readBrowserPreference(demandPreferenceKey) === 'true';
const versionMetricKey='sop-version-metrics-v2';
const legacyVersionMetricKey='sop-version-metrics';
function versionMetrics(config){
  return {locks:config?.locks!==false,demand:config?.demand===true,stock:config?.stock===true};
}
function intersectVersionMetrics(metrics,modelFlags){
  return {
    locks:modelFlags.locks&&metrics.locks,
    demand:modelFlags.demand&&metrics.demand,
    stock:modelFlags.stock&&metrics.stock,
  };
}
function readVersionMetrics(){
  const raw=readBrowserPreference(versionMetricKey);
  if(raw!==null){
    try{return versionMetrics(JSON.parse(raw));}
    catch{return versionMetrics();}
  }
  const modelFlags={locks:showLocks,demand:showDemand,stock:showStock};
  try{return intersectVersionMetrics(versionMetrics(JSON.parse(readBrowserPreference(legacyVersionMetricKey)||'null')),modelFlags);}
  catch{return intersectVersionMetrics(versionMetrics(),modelFlags);}
}
let versionDisplay=readVersionMetrics();
const brandMetricKey='sop-brand-metrics';
function brandMetrics(config){
  const saved=config.brandDisplay;
  return {locks:saved?.locks??(config.showLocks!==false),demand:saved?.demand??(config.showDemand===true),
    stock:saved?.stock??(config.showStock??hasStock())};
}
function readBrandMetrics(){
  let saved;
  try{saved=JSON.parse(readBrowserPreference(brandMetricKey)||'null');}catch{}
  return brandMetrics({brandDisplay:saved,showLocks,showDemand,showStock});
}
let brandDisplay=readBrandMetrics();
const wenjiePreferenceKey = 'sop-show-wenjie';
let showWenjie = readBrowserPreference(wenjiePreferenceKey) === 'true';
const shangjiePreferenceKey = 'sop-show-shangjie';
let showShangjie = readBrowserPreference(shangjiePreferenceKey) === 'true';
const committeePreferenceKey = 'sop-show-committee';
const committeeLevelsPreferenceKey = 'sop-show-committee-levels';
function accountPreferenceKey(key) {
  const account=access.user.replace(/[A-Z]/g,letter=>letter.toLowerCase());
  return account?`${key}:${encodeURIComponent(account)}`:key;
}
function readBrowserPreference(key) {
  try{return localStorage.getItem(accountPreferenceKey(key));}catch{return null;}
}
function writeBrowserPreference(key,value) {
  try{localStorage.setItem(accountPreferenceKey(key),value);return true;}catch{return false;}
}
function committeeVisibilityFromConfig(config, fallback=[false,false,false]) {
  const levels=config?.showCommitteeLevels;
  if(Array.isArray(levels)&&levels.length===3&&levels.every(value=>typeof value==='boolean'))return [...levels];
  if(typeof config?.showCommittee==='boolean')return Array(3).fill(config.showCommittee);
  return [...fallback];
}
function readCommitteeVisibility() {
  const legacy=readBrowserPreference(committeePreferenceKey)==='true';
  try{return committeeVisibilityFromConfig({showCommitteeLevels:JSON.parse(readBrowserPreference(committeeLevelsPreferenceKey)||'null')},Array(3).fill(legacy));}
  catch{return Array(3).fill(legacy);}
}
let showCommitteeLevels=readCommitteeVisibility();
const brandLevelsKey='sop-show-committee-brand-levels';
function readBrandLevels(){
  try{return committeeVisibilityFromConfig({showCommitteeLevels:JSON.parse(readBrowserPreference(brandLevelsKey))},showCommitteeLevels);}
  catch{return [...showCommitteeLevels];}
}
let brandCommitteeLevels=readBrandLevels();
const versionLevelsKey='sop-show-committee-version-levels-v2';
const legacyVersionLevelsKey='sop-show-committee-version-levels';
function readVersionLevels(){
  const raw=readBrowserPreference(versionLevelsKey);
  if(raw!==null){
    try{return committeeVisibilityFromConfig({showCommitteeLevels:JSON.parse(raw)},showCommitteeLevels);}
    catch{return [...showCommitteeLevels];}
  }
  try{
    return committeeVisibilityFromConfig({showCommitteeLevels:JSON.parse(readBrowserPreference(legacyVersionLevelsKey))},showCommitteeLevels)
      .map((on,i)=>showCommitteeLevels[i]&&on);
  }
  catch{return [...showCommitteeLevels];}
}
let versionCommitteeLevels=readVersionLevels();
const visibleCommitteeLevels=scope=>[1,2,3].filter(level=>
  (scope==='brand'||scope==='total'?brandCommitteeLevels:scope==='version'?versionCommitteeLevels:showCommitteeLevels)[level-1]
);
const committeeLevels = ['普通保存','一级计委','二级计委','三级计委'];
function committeeLevelLabel(level,brand=''){
  const base=committeeLevels[Number(level)]||'计委';
  return Number(level)===3&&brand?`${brand}${base}`:base;
}
function committeeBatchKey(item){
  const parts=[item.period,Number(item.level),item.meeting_no??1];
  if(Number(item.level)===3)parts.push(item.brand||'');
  return parts.join('|');
}
function committeeSelectedBrand(draft,models=committeeScopeModels()){
  if(!draft)return '';
  if(draft.scope==='brands')return draft.brands?.length===1?draft.brands[0]:'';
  if(draft.scope==='models'){
    const byValue=new Map(models.map(item=>[item.value,item.brand]));
    const brands=new Set((draft.model_keys||[]).map(value=>byValue.get(value)||'').filter(Boolean));
    return brands.size===1?[...brands][0]:'';
  }
  return '';
}
function normalizeCommitteeDraft(draft,models=committeeScopeModels()){
  if(!draft||Number(draft.level)!==3)return;
  if(draft.scope==='all')draft.scope='brands';
  if(draft.brands?.length>1)draft.brands=[];
  if(draft.model_keys?.length>1){
    const byValue=new Map(models.map(item=>[item.value,item.brand]));
    const brands=new Set(draft.model_keys.map(value=>byValue.get(value)||'').filter(Boolean));
    if(brands.size>1)draft.model_keys=[];
  }
}
function syncCommitteeModelBrandLock(root,draft){
  if(!root)return;
  const inputs=[...root.querySelectorAll('[data-committee-selection][data-committee-brand]')];
  if(!inputs.length)return;
  const singleBrand=Number(draft?.level)===3&&draft?.scope==='models';
  const lockedBrand=singleBrand?(inputs.find(input=>input.checked)?.dataset.committeeBrand||''):'';
  for(const input of inputs)input.disabled=!!lockedBrand&&input.dataset.committeeBrand!==lockedBrand;
}
let bulkExpansion = {versions:null,generations:null}, rowExpansion = new Map();
let selected = null, trendFocusOverride = null, snapshotList = [], currentSnapshot = null;
const expansionActions = {'expand-versions':'versions','expand-generations':'generations'};
let planIndex = new Map(), salesIndex = new Map();
let modelReceipts = new Map(), versionReceipts = new Map();
let receiptMonths = new Set(), earliestReceiptMonth = '', planCatalogGroups = new Map();
let committeeIndex = new Map(), currentCommitteeDecision = null;
let owner = frameAccount ? '' : readBrowserPreference('sop-owner') || '';
let activeRequest = 0;
let generationSwitchPending = false, generationViewError = '', generationErrorKind = 'rules';
let gridDraft=null, entryEditing=false, viewsRestored=false, viewNameDraft=null;
const modelPlanLabel='车型总量（不分版本）';
const isModelPlan=p=>p?.plan_level==='model'||p?.version===modelPlanLabel;
const modelGroupKey=p=>p.parent_generation?JSON.stringify(['member',p.parent_generation,p.brand,p.model]):`${p.brand}|${p.model}`;
function memberData(){return state?.generation_members||{};}
function hierarchicalPlanning(){return !!state?.generation_members;}
function allProducts(){return [...(state?.products||[]),...(memberData().products||[])];}
function allPlans(){return [...(state?.plans||[]),...(memberData().plans||[])];}
function allSales(){return [...(state?.sales||[]),...(memberData().sales||[])];}
function allModelSales(){return [...(state?.model_sales||[]),...(memberData().model_sales||[])];}
function planValue(product,month,field,data=planIndex){const r=data.get(key(product.id,month));return r?.[field]??(field==='sop'&&product.summary_generation&&isModelPlan(product)?r?.auto_sop:null)??null;}
function memberGroups(ps){const names=new Set(ps.map(p=>p.summary_generation).filter(Boolean));return (memberData().groups||[]).filter(g=>names.has(g.summary_generation));}
function childProducts(ps){const names=new Set(ps.map(p=>p.summary_generation).filter(Boolean));return (memberData().products||[]).filter(p=>names.has(p.parent_generation));}
function planChildKind(ps){return hierarchicalPlanning()&&ps.some(p=>p.summary_generation)?'generations':'versions';}
function bulkRowsExpanded(kind){return bulkExpansion[kind]??(!gridDraft&&!!query);}
function planRowExpanded(id,kind){return rowExpansion.get(id)??bulkRowsExpanded(kind);}

function effectivePlanProducts(ps,month,field,data){
  const groups=new Map();for(const p of ps){const k=modelGroupKey(p);if(!groups.has(k))groups.set(k,[]);groups.get(k).push(p);}
  return [...groups.values()].flatMap(group=>{const totals=group.filter(p=>isModelPlan(p)&&((p.summary_generation&&!p.read_only)||planValue(p,month,field,data)!=null));return field==='sop'&&totals.length?totals:group.filter(p=>!isModelPlan(p));});
}
function gridUUID(){
  if(typeof crypto.randomUUID==='function')return crypto.randomUUID();
  const bytes=crypto.getRandomValues(new Uint8Array(16));bytes[6]=(bytes[6]&15)|64;bytes[8]=(bytes[8]&63)|128;
  const hex=[...bytes].map(value=>value.toString(16).padStart(2,'0')).join('');return `${hex.slice(0,8)}-${hex.slice(8,12)}-${hex.slice(12,16)}-${hex.slice(16,20)}-${hex.slice(20)}`;
}
const legacyTableViewKey='sop-table-views-v1';
const migratedTableViewsKey='sop-table-views-imported-v1';
function readLegacyTableViews(){
  try{
    const value=JSON.parse(localStorage.getItem(legacyTableViewKey)||'{}');
    const views=Array.isArray(value.views)?value.views.filter(v=>v&&typeof v.id==='string'&&typeof v.name==='string'&&v.name.trim()&&v.config&&typeof v.config==='object'&&!Array.isArray(v.config)):[];
    return {views,active:views.some(v=>v.id===value.active)?value.active:''};
  }catch{return {views:[],active:''};}
}
let legacyTableViews=readLegacyTableViews();
let tableViews={views:[],active:''},selectedView='',viewStoreStatus='loading',viewRequestPending=false;
const currentHiddenKey='sop-hidden-rows-v1';
function hiddenRowsBase(other=false){
  const active=tableViews.views.find(view=>view.id===tableViews.active);
  if(other&&active)return JSON.stringify([active.id,!!active.config.brand,active.config.otherLayout?.hidden??{}]);
  return active?JSON.stringify([active.id,active.config.hidden??{}]):'';
}
function readHiddenRows(other=false){
  try{
    const stored=JSON.parse(readBrowserPreference(other?currentHiddenKey+'-other':currentHiddenKey)||'null');
    const value=access.user?(stored?.base===hiddenRowsBase(other)?stored.hidden:null):stored;
    return value&&typeof value==='object'&&!Array.isArray(value)?Object.fromEntries(Object.entries(value).filter(([,label])=>typeof label==='string')):null;
  }catch{return null;}
}
let hiddenRows=readHiddenRows()||{};
function persistHiddenRows(){
  const active=tableViews.views.find(v=>v.id===tableViews.active);
  const other=Boolean(active?.config.brand)!==Boolean(brand);
  const value=access.user?{base:hiddenRowsBase(other),hidden:hiddenRows}:hiddenRows;
  return writeBrowserPreference(other?currentHiddenKey+'-other':currentHiddenKey,JSON.stringify(value));
}
function refreshHiddenRows(hiddenLabel=''){const saved=persistHiddenRows();planning();if(!saved)toast('当前行显示已更新，但浏览器未能记住此设置',true);else if(hiddenLabel)toast(`已隐藏「${hiddenLabel}」（不改变合计）`);}
function rowViewKey(level,id){return JSON.stringify([hierarchicalPlanning()?'summary':generationMode(),level,id]);}
function rowHidden(level,id){return Object.hasOwn(hiddenRows,rowViewKey(level,id))||(hierarchicalPlanning()&&['detail','summary'].some(mode=>Object.hasOwn(hiddenRows,JSON.stringify([mode,level,id]))));}
function productHidden(p){return rowHidden('brand',p.brand)||rowHidden('model',modelGroupKey(p))||rowHidden('version',p.id);}
function hideRow(level,id,label){hiddenRows[rowViewKey(level,id)]=label;refreshHiddenRows(label);}
function hiddenControl(level,id,label){return `<button class="row-visibility" type="button" data-hide-level="${level}" data-hide-id="${esc(id)}" data-hide-label="${esc(label)}" aria-label="隐藏${esc(label)}" title="隐藏此组行，不改变合计">${planToolIcon('hide')}</button>`;}
// A named view keeps independent layouts for the overview and brand detail.
let layoutScope='', otherLayout=null;
const overviewDefaults=()=>({showLocks:false,showDemand:false,showStock:false});
function currentLayout(){
  return {hidden:{...hiddenRows},showLocks,showDemand,showStock,brandDisplay:{...brandDisplay},
    versionDisplay:{...versionDisplay},bulkExpansion:{...bulkExpansion},rowExpansion:[...rowExpansion],
    showCommitteeLevels:[...showCommitteeLevels],brandCommitteeLevels:[...brandCommitteeLevels],
    versionCommitteeLevels:[...versionCommitteeLevels],independentDisplayLevels:true};
}
function applyLayout(config){
  ({showLocks,showDemand,showStock,brandDisplay,versionDisplay,showCommitteeLevels,brandCommitteeLevels,versionCommitteeLevels}=savedDisplayOptions(config));
  hiddenRows=config.hidden&&typeof config.hidden==='object'&&!Array.isArray(config.hidden)?compatibleHiddenRows(config.hidden):{};
  const expansion=viewExpansionConfig(config);
  bulkExpansion=expansion.bulkExpansion;rowExpansion=new Map(expansion.rowExpansion);
}
function syncPlanLayout(){
  const scope=brand?'brand':'all';
  if(layoutScope&&layoutScope!==scope){
    const previous=currentLayout();
    applyLayout(otherLayout||(scope==='all'?overviewDefaults():{}));
    otherLayout=previous;
  }
  layoutScope=scope;
}
function viewConfig(){
  return {generation_mode:generationMode(),range,planYear,brand,model,query,showWenjie,showShangjie,
    ...currentLayout(),...(otherLayout?{otherLayout}:{})};
}
function viewExpansionConfig(config){
  const legacy=config.allExpanded===true?true:null;
  const bulk={versions:config.bulkExpansion?.versions??legacy,generations:config.bulkExpansion?.generations??legacy};
  const rows=Array.isArray(config.rowExpansion)
    ? config.rowExpansion.filter(item=>Array.isArray(item)&&typeof item[0]==='string'&&typeof item[1]==='boolean')
    : (Array.isArray(config.expanded)?config.expanded:[]).map(id=>[id,true]);
  return {bulkExpansion:bulk,rowExpansion:rows};
}
function compatibleHiddenRows(saved){
  const result={};
  for(const [key,label] of Object.entries(saved||{})){
    if(typeof label!=='string')continue;
    let parts;
    try{parts=JSON.parse(key);}catch{continue;}
    if(!Array.isArray(parts)||parts.length!==3)continue;
    const children=hierarchicalPlanning()&&parts[0]==='detail'&&parts[1]==='model'?(memberData().products||[]).filter(p=>`${p.brand}|${p.model}`===parts[2]):[];
    if(children.length)for(const child of children)result[JSON.stringify(['summary','model',modelGroupKey(child)])]=label;
    else result[key]=label;
  }
  return result;
}
function savedDisplayOptions(config){
  const locks=config.showLocks!==false;
  const demand=config.showDemand===true;
  const stock=config.showStock??hasStock();
  const committee=committeeVisibilityFromConfig(config);
  const independent=config.independentDisplayLevels===true;
  const rawVersion=versionMetrics(config.versionDisplay);
  const rawVersionCommittee=committeeVisibilityFromConfig({showCommitteeLevels:config.versionCommitteeLevels},committee);
  return {
    showLocks:locks,
    showDemand:demand,
    showStock:stock,
    brandDisplay:brandMetrics(config),
    versionDisplay:independent?rawVersion:intersectVersionMetrics(rawVersion,{locks,demand,stock}),
    showWenjie:config.showWenjie??(config.brand==='问界'),
    showShangjie:config.showShangjie??(config.brand==='尚界'),
    showCommitteeLevels:committee,
    versionCommitteeLevels:independent?rawVersionCommittee:rawVersionCommittee.map((on,i)=>committee[i]&&on),
    brandCommitteeLevels:committeeVisibilityFromConfig({showCommitteeLevels:config.brandCommitteeLevels},committee),
    independentDisplayLevels:true,
  };
}
function restoreViewConfig(config){
  range=config.range==='annual'?'annual':'rolling';planYear=String(config.planYear||'');brand=String(config.brand||'');model=String(config.model||'');query=String(config.query||'');
  layoutScope=brand?'brand':'all';
  otherLayout=config.otherLayout||null;
  applyLayout(config);
  ({showWenjie,showShangjie}=savedDisplayOptions(config));
  writeBrowserPreference(brandLevelsKey,JSON.stringify(brandCommitteeLevels));
  writeBrowserPreference(versionLevelsKey,JSON.stringify(versionCommitteeLevels));
  writeBrowserPreference(stockPreferenceKey,String(showStock));
  writeBrowserPreference(brandMetricKey,JSON.stringify(brandDisplay));
  writeBrowserPreference(versionMetricKey,JSON.stringify(versionDisplay));
  writeBrowserPreference(demandPreferenceKey,String(showDemand));
  writeBrowserPreference(lockPreferenceKey,String(showLocks));
  writeBrowserPreference(wenjiePreferenceKey,String(showWenjie));
  writeBrowserPreference(shangjiePreferenceKey,String(showShangjie));
  writeBrowserPreference(committeeLevelsPreferenceKey,JSON.stringify(showCommitteeLevels));
}
function applyLoadedView(id){
  const view=tableViews.views.find(v=>v.id===id);
  selectedView=view?.id||'';
  viewNameDraft=null;
  if(view)restoreViewConfig(view.config);
}
function restoreDefaultView(){
  const workingHidden=readHiddenRows();
  applyLoadedView(tableViews.active);
  if(workingHidden!==null)hiddenRows=compatibleHiddenRows(workingHidden);
  const alternate=readHiddenRows(true);
  if(alternate!==null)otherLayout={...(otherLayout||(brand?overviewDefaults():{})),hidden:alternate};
}
const builtInViewId='builtin-default';
function availableTableViews(data){
  if(!data||!Array.isArray(data.views)||typeof data.active!=='string')throw new Error('视图数据暂不可用');
  const views=[...data.views];
  if(!views.some(v=>v.name==='默认')){
    views.unshift({id:builtInViewId,builtin:true,name:'默认',owned:false,config:{
      range:'rolling',planYear:state?.current_month?.slice(0,4)||'',generation_mode:generationMode(),
      brand:'',model:'',query:'',hidden:{},...overviewDefaults()
    }});
  }
  return {views,active:data.active||views.find(v=>v.name==='默认').id};
}
function acceptTableViews(data){
  tableViews=availableTableViews(data);
}
async function fetchTableViews(){
  if(!access.user){viewStoreStatus='unidentified';return false;}
  viewStoreStatus='loading';
  try{
    acceptTableViews(await api('/api/user-views'));
    viewStoreStatus='ready';
    return true;
  }catch{
    viewStoreStatus='unavailable';
    return false;
  }
}
async function restoreInitialView(){
  if(viewsRestored)return;
  viewsRestored=true;
  showLocks=readBrowserPreference(lockPreferenceKey)!=='false';
  showStock=(readBrowserPreference(stockPreferenceKey)??String(hasStock()))==='true';
  showDemand=readBrowserPreference(demandPreferenceKey)==='true';
  versionDisplay=readVersionMetrics();
  brandDisplay=readBrandMetrics();
  showWenjie=readBrowserPreference(wenjiePreferenceKey)==='true';
  showShangjie=readBrowserPreference(shangjiePreferenceKey)==='true';
  showCommitteeLevels=readCommitteeVisibility();
  brandCommitteeLevels=readBrandLevels();
  versionCommitteeLevels=readVersionLevels();
  hiddenRows={};
  await fetchTableViews();
  restoreDefaultView();
  if(!layoutScope){
    layoutScope='all';
    applyLayout({...overviewDefaults(),hidden:hiddenRows});
  }
  // Start in M+6 without overwriting a named view's saved calendar year.
  range='rolling';
}
function sharedViewOptions(current){
  return '<option value="">当前视图</option>'+tableViews.views.map(v=>
    opt(v.id,v.owned===false&&!v.builtin?`${v.name} · ${v.owner}`:v.name,current)).join('');
}
async function refreshSharedViews(){
  if(viewStoreStatus!=='ready'||viewRequestPending||!access.user)return;
  const previous=tableViews;
  const data=await api('/api/user-views');
  if(previous!==tableViews||viewRequestPending)return;
  const latest=availableTableViews(data);
  if(JSON.stringify(previous.views)===JSON.stringify(latest.views))return;
  tableViews=latest;
  // Refresh the menu without replacing the name input, filters or the plan draft.
  const control=$('#saved-table-view');
  if(!control)return;
  const current=control.value;
  const active=tableViews.views.find(v=>v.id===selectedView);
  if(selectedView&&!active){
    selectedView='';
    if(viewNameDraft===null)$('#table-view-name').value='';
    $('[data-action="view-delete"]').disabled=true;
    $('[data-action="view-save"]').textContent='保存视图';
  }
  const before=previous.views.find(v=>v.id===current);
  const unchanged=current&&active&&JSON.stringify(before?.config)===JSON.stringify(active.config);
  control.innerHTML=sharedViewOptions(unchanged?current:'');
}
function viewControls(){
  const entries=Object.entries(hiddenRows).filter(([k])=>{try{return hierarchicalPlanning()||JSON.parse(k)[0]===generationMode();}catch{return false;}});
  const active=tableViews.views.find(v=>v.id===selectedView);
  const saved=active&&{...active.config,...viewExpansionConfig(active.config),...savedDisplayOptions(active.config)};
  const applied=saved&&Object.entries(viewConfig()).every(([key,value])=>JSON.stringify(saved[key])===JSON.stringify(value));
  const busy=viewStoreStatus!=='ready'||viewRequestPending;
  const disabled=busy||!access.canWrite?' disabled':'';
  const shared=active?.owned===false&&!active.builtin;
  const migration=!disabled&&hasLegacyTableViews()?button('导入本机视图','view-import-local','small text-action'):'';
  const retry=viewStoreStatus==='unavailable'?button('重试读取视图','view-retry','small text-action'):'';
  const options=sharedViewOptions(applied?selectedView:'');
  return `<div class="saved-view-strip" role="group" aria-label="保存视图与恢复隐藏行" aria-busy="${viewRequestPending}">
    <div class="field inline-field view-field"><label for="table-view-name">视图</label><div class="view-combobox">
      <input id="table-view-name" aria-label="视图名称" maxlength="60" value="${esc(viewNameDraft??(active?.builtin?'':active?.name)??'')}" placeholder="${active?.builtin?'默认':'视图名称'}"${disabled}>
      <select id="saved-table-view" aria-label="选择已存视图" title="切换已存视图"${busy?' disabled':''}>${options}</select>
    </div></div>
    ${button(shared?'另存视图':'保存视图','view-save','small text-action',disabled)}
    ${button('删除视图','view-delete','small text-action muted-action',disabled||(!active||active.owned===false?'disabled':''))}
    ${migration}${retry}
    <div class="row-restore-actions">
    ${button(`${planToolIcon('restore')}恢复隐藏行${entries.length?`（${entries.length}）`:''}`,'rows-restore','small text-action',entries.length?'':'disabled')}
    ${entries.length?`<select id="restore-hidden-row" aria-label="恢复单行"><option value="">恢复单行</option>${entries.map(([key,label])=>opt(key,label,'')).join('')}</select>`:''}</div></div>`;
}
function hasLegacyTableViews(){
  return !!access.user&&legacyTableViews.views.length>0&&readBrowserPreference(migratedTableViewsKey)!=='true';
}
async function updateTableViews(payload,finish,message){
  if(viewRequestPending)return;
  if(viewStoreStatus!=='ready')throw new Error('请先读取登录账号的视图');
  requireWrite();
  viewRequestPending=true;
  if(page==='planning')gridRender();
  try{
    const result=await api('/api/user-views',payload);
    acceptTableViews(result);
    finish(result);
    toast(typeof message==='function'?message(result):message);
  }finally{
    viewRequestPending=false;
    if(page==='planning')gridRender();
  }
}
async function saveTableView(){
  const name=$('#table-view-name').value.trim();
  if(!name)throw new Error('请填写视图名称');
  viewNameDraft=name;
  const shared=tableViews.views.some(v=>v.id===selectedView&&v.owned===false&&!v.builtin);
  return updateTableViews({action:shared?'copy':'save',name,config:viewConfig()},()=>{
    selectedView=tableViews.active;
    viewNameDraft=null;
    persistHiddenRows();
  },'视图已保存，全员可见');
}
async function applyTableView(id=selectedView){
  if(!access.canWrite){
    applyLoadedView(id);
    gridRender();
    return;
  }
  return updateTableViews({action:'select',id:id===builtInViewId?'':id},()=>{
    applyLoadedView(tableViews.active);
    persistHiddenRows();
  },id?'已应用保存的视图':'已切换到当前视图');
}
async function deleteTableView(){
  if(!tableViews.views.some(v=>v.id===selectedView&&v.owned!==false))return;
  return updateTableViews({action:'delete',id:selectedView},()=>{
    applyLoadedView(tableViews.active);
    persistHiddenRows();
  },'已删除视图');
}
async function importLegacyTableViews(){
  if(!hasLegacyTableViews())return;
  const previousActive=tableViews.active;
  return updateTableViews({action:'import',...legacyTableViews},()=>{
    writeBrowserPreference(migratedTableViewsKey,'true');
    // Preserve local copies of names that already existed on the server.
    if(writeBrowserPreference(legacyTableViewKey,JSON.stringify(legacyTableViews))){
      try{localStorage.removeItem(legacyTableViewKey);}catch{/* The migration marker still prevents another prompt. */}
    }
    legacyTableViews={views:[],active:''};
    if(tableViews.active&&tableViews.active!==previousActive){
      applyLoadedView(tableViews.active);
      persistHiddenRows();
    }
  },result=>result.imported?`已导入 ${result.imported} 个视图`:'没有需要导入的新视图');
}
async function retryTableViews(){
  if(viewRequestPending||viewStoreStatus==='loading')return;
  viewRequestPending=true;
  try{
    if(await fetchTableViews())restoreDefaultView();
    else toast('暂时无法读取当前账号的视图',true);
  }finally{
    viewRequestPending=false;
    if(page==='planning')gridRender();
  }
}
function gridLocked(){return !!(gridDraft?.saving||gridDraft?.uncertain);}
function gridRow(id){return gridDraft?.rows.get(id);}
function gridRender(){const scroll=$('.plan-card .table-scroll'),position=scroll?{left:scroll.scrollLeft,top:scroll.scrollTop}:null;planning();const next=$('.plan-card .table-scroll');if(next&&position){next.scrollLeft=position.left;next.scrollTop=position.top;}}
function gridLabel(row){
  const changed=row.version!==row.original.version;
  return `<div class="grid-row-labels version-labels"><label><span class="visually-hidden">版本</span><input${changed?' class="changed"':''} data-grid-id="${esc(row.id)}" data-grid-field="version" value="${esc(row.version)}" maxlength="200" aria-label="版本 ${esc(row.original.version)}" ${gridLocked()?'disabled':''}></label></div>`;
}
function toggleModel(id){
  const kind=planChildKind(state.products.filter(p=>modelGroupKey(p)===id));
  const open=!planRowExpanded(id,kind);
  if(open===bulkRowsExpanded(kind))rowExpansion.delete(id);
  else rowExpansion.set(id,open);
  gridRender();
  $$('[data-expand]').find(control=>control.dataset.expand===id)?.focus({preventScroll:true});
}
function setPlanExpansion(kind,expanded){
  bulkExpansion[kind]=expanded;
  const generationRows=new Set(hierarchicalPlanning()?state.products.filter(p=>p.summary_generation).map(modelGroupKey):[]);
  for(const id of rowExpansion.keys()){
    if((generationRows.has(id)?'generations':'versions')===kind)rowExpansion.delete(id);
  }
}
function togglePlanExpansion(action){
  const kind=expansionActions[action];
  setPlanExpansion(kind,!bulkRowsExpanded(kind));
  gridRender();
  $(`[data-action="${action}"]`)?.focus({preventScroll:true});
}
function gridReceipt(row,month){
  return month<state.current_month?(row.isModel?modelReceipts.get(key(row.group,month)):versionReceipts.get(key(row.id,month))):null;
}
function gridBaseline(row,month){
  return confirmedReceipt(gridReceipt(row,month))??row.baselines[month]?.sop??null;
}
function gridCellChanged(row,month,value){
  try{value=gridQuantity(value);}catch{return true;}
  if(value!==gridBaseline(row,month))return true;
  return !!(gridDraft.historicalReceiptCorrection && month<state.current_month && value!=null && value!==''
    && confirmedReceipt(gridReceipt(row,month))==null);
}
function gridCell(row,month){
  const edited=Object.hasOwn(row.values,month),value=edited?row.values[month]:gridBaseline(row,month)??'';
  const label=month<state.current_month?'实际入库量':'SOP计划量';
  return `<input class="grid-quantity${edited&&gridCellChanged(row,month,value)?' changed':''}" data-grid-id="${esc(row.id)}" data-grid-month="${month}"${row.isModel?` data-grid-model="${esc(row.model)}"`:''} inputmode="numeric" value="${esc(value)}" aria-label="${esc(row.isModel?row.model:row.version)} ${month} ${label}" placeholder="${gridPlaceholder(row,month)}" ${gridLocked()?'disabled':''}>`;
}
function committeeScopeModels(){
  const options=new Map();
  for(const product of allProducts()){
    if(product.read_only||product.active===false)continue;
    const key=modelGroupKey(product);
    options.set(key,{
      value:key,key,brand:product.brand.trim(),model:product.model.trim(),
      parent:product.parent_generation,summary:!!product.summary_generation,
    });
  }
  return [...options.values()].sort((a,b)=>a.brand.localeCompare(b.brand,'zh-CN')||a.model.localeCompare(b.model,'zh-CN'));
}
function committeeScopeOptions(scope,models=committeeScopeModels()){
  if(scope==='brands')return [...new Set(models.map(item=>item.brand))].map(brand=>({value:brand,label:brand}));
  return models.map(({value,brand,model,parent,summary})=>({
    value,label:[brand,model,parent?`单代际 · ${parent}`:summary?'汇总代际':''].filter(Boolean).join(' · '),
  }));
}
function pruneCommitteeSelection(){
  const decision=gridDraft?.committee;
  if(!decision)return;
  const models=committeeScopeModels();
  for(const scope of ['brands','models']){
    const field=scope==='brands'?'brands':'model_keys';
    const choices=new Set(committeeScopeOptions(scope,models).map(item=>item.value));
    decision[field]=decision[field].filter(value=>choices.has(value));
  }
}
function committeeSelectionControls(draft=gridDraft.committee,models=null){
  if(!draft?.level&&!models)return '';
  const list=models||committeeScopeModels();
  if(draft.scope==='all')return `<span class="committee-scope-total">已选 ${list.length} 个车型</span>`;
  if(!['brands','models'].includes(draft.scope))return '';
  const options=committeeScopeOptions(draft.scope,list),selected=new Set(draft[draft.scope==='brands'?'brands':'model_keys']);
  const count=options.filter(item=>selected.has(item.value)).length;
  const isLevel3=Number(draft.level)===3;
  const isBrandRadio=isLevel3&&draft.scope==='brands';
  const lockedBrand=isLevel3&&draft.scope==='models'?committeeSelectedBrand(draft,list):'';
  const brandByValue=isLevel3&&draft.scope==='models'?new Map(list.map(item=>[item.value,item.brand])):null;
  const legend=draft.scope==='brands'?(isLevel3?'品牌（单选）':'品牌'):(isLevel3?'车型及年款（限同品牌）':'车型及年款');
  return `<fieldset class="committee-options"${gridLocked()?' disabled':''}><legend>${legend} · 已选 <span id="grid-committee-count">${count}</span></legend><div class="committee-options-list">${options.length?options.map(item=>{
    const itemBrand=brandByValue?.get(item.value)||'';
    const disabled=lockedBrand&&itemBrand!==lockedBrand?' disabled':'';
    const brandAttr=isLevel3&&draft.scope==='models'?` data-committee-brand="${esc(itemBrand)}"`:'';
    const type=isBrandRadio?'radio" name="committee-brand-choice':'checkbox';
    return `<label><input type="${type}" data-committee-selection${brandAttr} value="${esc(item.value)}"${selected.has(item.value)?' checked':''}${disabled}>${esc(item.label)}</label>`;
  }).join(''):'<span>暂无可选范围</span>'}</div></fieldset>`;
}
function committeeFields(draft=gridDraft.committee,source=null){
  if(!draft)return '';
  const disabled=gridLocked()?' disabled':'';
  const levelField=`<label class="field inline-field">决策标签<select id="grid-committee-level"${disabled}>${committeeLevels.map((label,i)=>opt(String(i),source&&!i?'选择级别':label,String(draft.level))).join('')}</select></label>`;
  if(!draft.level&&!source)return levelField;
  const availableMonths=source?.months||state.committee.plan_months;
  const startOptions=availableMonths.map(month=>opt(month,shortMonth(month),draft.start_month)).join('');
  const endOptions=availableMonths.filter(month=>month>=draft.start_month).map(month=>opt(month,shortMonth(month),draft.end_month)).join('');
  const scopes=[['','选择范围'],...(Number(draft.level)===3?[]:[['all','全部']]),['brands','按品牌'],['models','按车型']];
  return `${levelField}<label class="field inline-field">决策期次<input type="month" id="grid-committee-period" value="${esc(draft.period)}" max="${esc(state.committee.current_period)}"${disabled}></label><label class="field inline-field">会议次数<input type="number" id="grid-meeting-no" min="1" step="1" required value="${esc(draft.meeting_no)}"${disabled}></label><label class="field inline-field">实际决议日期<input type="date" id="grid-meeting-date" value="${esc(draft.meeting_date)}" max="${esc(state.now?.slice(0,10)||'')}" required${disabled}></label><label class="field inline-field">决策范围<select id="grid-committee-scope"${disabled}>${scopes.map(([value,label])=>opt(value,label,draft.scope)).join('')}</select></label>
    <div class="toolbar" role="group" aria-label="计划月份范围"><label class="field inline-field">计划起月<select id="grid-committee-start" required${disabled}><option value="">选择月份</option>${startOptions}</select></label>
    <label class="field inline-field">计划止月<select id="grid-committee-end" required${gridLocked()||!draft.start_month?' disabled':''}><option value="">选择月份</option>${endOptions}</select></label></div>`;
}
function committeePayload(draft=gridDraft.committee,source=null){
  if(!draft?.level)return null;
  if(!/^\d{4}-(0[1-9]|1[0-2])$/.test(draft.period)||draft.period>state.committee.current_period){
    $('#grid-committee-period')?.focus();
    throw new Error('请选择有效的决策期次');
  }
  const {level,period,scope,start_month,end_month,base_revision}=draft;
  if(!['all','brands','models'].includes(scope)){
    $('#grid-committee-scope')?.focus();
    throw new Error('请选择决策范围');
  }
  if(level===3&&scope==='all'){
    $('#grid-committee-scope')?.focus();
    throw new Error('三级计委只能选择单个品牌或同一品牌下的车型');
  }
  const availableMonths=source?.months||state.committee.plan_months;
  if(!availableMonths.includes(start_month)){
    $('#grid-committee-start')?.focus();
    throw new Error('请选择计委决策的计划起月');
  }
  if(!availableMonths.includes(end_month)||end_month<start_month){
    $('#grid-committee-end')?.focus();
    throw new Error('请选择有效的计划止月，止月不能早于起月');
  }
  if(!draft.meeting_date||draft.meeting_date>state.now?.slice(0,10)){
    $('#grid-meeting-date')?.focus();
    throw new Error('请填写有效的实际决议日期');
  }
  if(!Number.isSafeInteger(draft.meeting_no)||draft.meeting_no<1){
    $('#grid-meeting-no')?.focus();
    throw new Error('会议次数须为正整数');
  }
  const request={level,period,meeting_no:draft.meeting_no,scope,start_month,end_month,base_revision,meeting_date:draft.meeting_date};
  if(scope==='all')return request;
  const field=scope==='brands'?'brands':'model_keys';
  const models=source?.models||committeeScopeModels();
  const choices=new Map(scope==='brands'
    ? committeeScopeOptions(scope,models).map(({value})=>[value,value])
    : models.map(({value,key})=>[value,key??value]));
  if(!draft[field].length||draft[field].some(value=>!choices.has(value))){
    $('[data-committee-selection]')?.focus();
    throw new Error(scope==='brands'?'请选择本次确认的品牌':'请选择本次确认的车型及年款');
  }
  const selected=[...new Set(draft[field].map(value=>choices.get(value)))];
  if(level===3){
    if(scope==='brands'&&selected.length!==1){
      $('[data-committee-selection]')?.focus();
      throw new Error('三级计委只能选择一个品牌');
    }
    if(scope==='models'){
      const brandByValue=new Map(models.map(item=>[item.value,item.brand]));
      const selectedBrands=new Set(draft.model_keys.map(value=>brandByValue.get(value)||'').filter(Boolean));
      if(selectedBrands.size!==1){
        $('[data-committee-selection]')?.focus();
        throw new Error('三级计委只能选择同一品牌下的车型');
      }
    }
  }
  return {...request,[field]:selected};
}
function gridDraftStats(){
  if(!gridDraft)return {editedCells:0,editedLabels:0,total:0};
  let editedCells=0,editedLabels=0;
  for(const row of gridDraft.rows.values()){
    if(!row.isModel&&row.version.trim()!==row.original.version)editedLabels++;
    for(const [m,v] of Object.entries(row.values)){
      if(gridCellChanged(row,m,v))editedCells++;
    }
  }
  return {editedCells,editedLabels,total:editedCells+editedLabels};
}
function gridDraftSummaryText(){
  const s=gridDraftStats();
  if(!s.total)return '尚未修改';
  return [s.editedCells&&`${s.editedCells} 项数值修改`,s.editedLabels&&`${s.editedLabels} 项名称修改`].filter(Boolean).join(' · ');
}
function updateGridDraftSummary(){
  const el=typeof document!=='undefined'?$('#grid-draft-summary'):null;
  if(!el||!gridDraft)return;
  const s=gridDraftStats();
  el.textContent=gridDraftSummaryText();
  el.className=`badge ${s.total?'blue':'neutral'} grid-draft-summary`;
}
function gridToolbar(){
  if(!gridDraft)return '';
  const correction=`<label class="checkbox-label"><input type="checkbox" id="grid-historical-receipt-correction"${gridDraft.historicalReceiptCorrection?' checked':''}${gridLocked()?' disabled':''}>按实际入库量修正</label>`;
  const stats=gridDraftStats();
  const summary=`<span id="grid-draft-summary" class="badge ${stats.total?'blue':'neutral'} grid-draft-summary" aria-live="polite">${esc(gridDraftSummaryText())}</span>`;
  return `<section class="grid-toolbar" aria-label="维护"><div class="toolbar"><label class="field inline-field">维护人<input id="grid-owner" maxlength="100" value="${esc(gridDraft.owner)}" ${gridLocked()?'disabled':''} ${access.gateway?'readonly aria-readonly="true"':''}></label><label class="field inline-field">调整原因<input id="grid-reason" maxlength="200" value="${esc(gridDraft.reason)}" ${gridLocked()?'disabled':''}></label>${correction}${committeeFields()}${summary}</div><div id="grid-committee-options">${committeeSelectionControls()}</div><div id="grid-error" class="inline-error" role="alert">${esc(gridDraft.error||'')}</div></section>`;
}
function gridQuantity(value){if(value==null||String(value).trim()==='')return null;if(!/^\d+$/.test(String(value).trim()))throw new Error('计划量只能填写非负整数，留空表示待维护');const number=Number(value);if(!Number.isSafeInteger(number)||number>1e12)throw new Error('计划量超出允许范围');return number;}
function gridPayload(){
  const changes=[],catalog_changes=[],entries=[];const fail=(row,field,message)=>{const element=$(`[data-grid-id="${row.id}"][${field.startsWith('20')?'data-grid-month':'data-grid-field'}="${field}"]`);element?.setAttribute('aria-invalid','true');element?.focus();throw new Error(message);};
  if(!gridDraft.owner.trim())throw new Error('请填写维护人');
  for(const row of gridDraft.rows.values()){
    if(row.virtual&&!Object.values(row.values).some(value=>value!==''&&value!=null))continue;
    if(!row.isModel&&!row.version.trim())fail(row,'version','请填写版本名称');
    const plans=[];
    for(const [month,value] of Object.entries(row.values)){
      let sop;try{sop=gridQuantity(value);}catch(error){fail(row,month,error.message);}
      if(!gridCellChanged(row,month,sop))continue;
      if(month<state.current_month){
        if(!gridDraft.historicalReceiptCorrection){
          $('#grid-historical-receipt-correction')?.focus();
          throw new Error(`${month} 的历史计划量已修改，请勾选“按实际入库量修正”后保存`);
        }
        if(sop===null)fail(row,month,'实际入库量必须填写非负整数');
      }
      const cell={month,sop};
      if(month<state.current_month)cell.receipt_revision=gridReceipt(row,month)?.revision??0;
      if(row.isNew)plans.push(cell);
      else changes.push({...cell,product_id:row.id,revision:row.baselines[month]?.revision||0});
    }
    if(row.virtual&&!plans.length)continue;
    if(row.isNew)entries.push({client_id:row.id,brand:row.brand.trim(),model:row.model.trim(),version:row.isModel?modelPlanLabel:row.version.trim(),...(row.isModel?{plan_level:'model'}:{}),...(row.parent_generation?{parent_generation:row.parent_generation}:{}),plans});
    else if(!row.isModel&&row.version.trim()!==row.original.version){
      catalog_changes.push({id:row.id,revision:row.original.revision||0,version:row.version.trim()});
    }
  }
  const committee=committeePayload();
  return {request_id:gridUUID(),owner:gridDraft.owner.trim(),reason:gridDraft.reason.trim(),generation_mode:gridDraft.mode,
    generation_rule_signature:gridDraft.signature,changes,catalog_changes,entries,
    ...(gridDraft.historicalReceiptCorrection?{historical_receipt_correction:state.current_month}:{}),...(committee?{committee}:{})};
}
async function saveGrid(){
  if(!gridDraft||gridDraft.saving)return;let payload;try{payload=gridDraft.request||gridPayload();if(!payload.changes.length&&!payload.catalog_changes.length&&!payload.entries.length&&!payload.committee)return toast('没有需要保存的修改');}catch(error){gridDraft.error=error.message;$('#grid-error').textContent=error.message;return;}
  gridDraft.request=payload;gridDraft.saving=true;gridDraft.error='';gridRender();
  try{const response=await serviceFetch('/api/plans/batch-edit',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});let result;try{result=await response.json();}catch{throw new Error('无法确认保存结果，请重试确认；草稿已保留');}
    if(!response.ok){const error=new Error(result.error||'保存失败');error.definite=response.status>=400&&response.status<500&&response.status!==408&&response.status!==429;throw error;}
    if(!result.ok)throw new Error('无法确认保存结果，请重试确认');
    owner=payload.owner;gridDraft=null;
    writeBrowserPreference('sop-owner',owner);
    await load();
    const summary=[];
    if(result.saved_count)summary.push(`已保存计划${result.saved_count}项`);
    if(result.historical_count){
      summary.push(`已补录历史计划${result.historical_count}项`);
      if(!result.saved_count)summary.push('当前计划量未变');
    }
    if(result.created_count)summary.push(`新增${result.created_count}行`);
    if(result.committee){
      summary.push(committeeLevelLabel(result.committee.level,result.committee.brand)+'已留存');
      notifyCommitteeUpdate();
    }
    toast(summary.join(' · ')||'已保存');
  }catch(error){
    if(!gridDraft){
      showGenerationError('已保存，页面刷新失败，请点击刷新数据','connection');
      return;
    }
    gridDraft.saving=false;
    gridDraft.uncertain=!error.definite;
    gridDraft.error=error.message+(error.definite?'；修改仍保留，可取消后刷新核对。':'；保存结果尚未确认，请重试原请求，避免重复新增。');
    if(error.definite)gridDraft.request=null;
    gridRender();
  }
}
const committeeKey = (level,modelKey,month) => JSON.stringify([level,modelKey,month]);
const key = (id, month) => `${id}|${month}`;
function shift(month, n) { const [y,m] = month.split('-').map(Number); const d = new Date(Date.UTC(y,m-1+n,1)); return d.toISOString().slice(0,7); }
function shortMonth(m) { return `${m.slice(0,4)}.${m.slice(5)}`; }
function dateText(t) { return t ? String(t).replace('T',' ').replace(/\.\d+/,'').replace(/\+08:00|Z/g,'').slice(0,19) : '尚未维护'; }
function toast(msg, error = false) {
  const el=$('#toast'),dialog=$('#edit-dialog');
  const parent=dialog?.open?dialog:document.body;
  if(el.parentNode!==parent)parent.append(el);
  el.textContent=msg;
  el.className='toast visible'+(error?' error':'');
  el.showPopover?.();
  clearTimeout(toast.timer);
  toast.timer=setTimeout(()=>{
    el.hidePopover?.();
    el.className='toast';
  },5000);
}
async function api(path, body) {
  const response = await serviceFetch(path, body === undefined ? {} : {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body)});
  let data;
  try { data = await response.json(); }
  catch (cause) {
    const error = new Error(`业务服务响应未能完整读取${response.status?`（${response.status}）`:''}，请确认连接和服务状态后重试。`);
    error.connection = true; error.status = response.status; error.cause = cause; throw error;
  }
  if (!response.ok) {
    const error = new Error(data.error || data.message || `请求失败（${response.status}）`);
    error.status = response.status; error.data = data; throw error;
  }
  return data;
}
function indexData() {
  planIndex = new Map(allPlans().map(p=>[key(p.product_id,p.month),p]));
  salesIndex = new Map(allSales().map(p=>[`${key(p.product_id,p.month)}|${p.metric}`,p.value]));
  modelReceipts = new Map((state.receipt_actuals||[]).map(r=>[key(r.model_key,r.month),r]));
  versionReceipts = new Map((state.version_receipt_actuals||[]).map(r=>[key(r.product_id,r.month),r]));
  receiptMonths = new Set();
  earliestReceiptMonth = '';
  for(const records of [modelReceipts,versionReceipts]){
    for(const record of records.values()){
      if(record.month>=state.current_month)continue;
      if(!earliestReceiptMonth||record.month<earliestReceiptMonth)earliestReceiptMonth=record.month;
      if(confirmedReceipt(record)!=null)receiptMonths.add(record.month);
    }
  }
  planCatalogGroups = new Map();
  for(const p of allProducts().filter(p=>!p.read_only)){
    const id=modelGroupKey(p);
    if(!planCatalogGroups.has(id))planCatalogGroups.set(id,[]);
    planCatalogGroups.get(id).push(p.id);
  }
  committeeIndex = new Map((state.committee?.amounts||[]).map(r=>[
    committeeKey(r.level,r.current_model_key||r.model_key||modelGroupKey(r),r.month),r,
  ]));
}
let loadSequence=0;
async function load(render = true, canApply = null) {
  if(gridDraft||entryEditing)throw new Error('请先保存或取消表内修改，再刷新数据');
  const ticket=++loadSequence;
  const freshState=await api('/api/state');
  if(ticket!==loadSequence||(canApply&&!canApply()))return;
  if (!Array.isArray(freshState?.products)) throw new Error('未能读取车型数据，请刷新重试。');
  if(gridDraft||entryEditing)throw new Error('请先保存或取消表内修改，再刷新数据');
  await applyState(freshState,render);
}
async function applyState(freshState,render=true) {
  state=freshState;optionRequestId++;optionMix=null;optionMixError='';generationViewError=state.generation_view?.error||'';generationErrorKind='rules';indexData();
  const headerDates = $('#source-dates');
  if (headerDates) headerDates.innerHTML = sourceDates();
  await restoreInitialView();
  target ||= state.current_month; metric = 'locked_orders';
  if(render) await renderPage();
  applyAccessControls();
  if(render&&state.weekly_maintenance)syncWeeklyReminder(state.now);
}
function generationMode() { return state?.generation_view?.mode||state?.settings?.generation_mode||'detail'; }
function generationModeLabel(mode=generationMode()) { return mode==='summary'?'汇总代际':'单代际'; }
function generationStatusChanged(view) {
  if(!view)return false;
  const previous=state?.generation_view||{};
  return ['mode','rule_signature','error'].some(field=>(view[field]||'')!==(previous[field]||''));
}
function showGenerationError(message,kind=generationErrorKind) {
  generationViewError=message;generationErrorKind=kind;
  syncProductScope();
  const title=kind==='connection'?'业务服务连接中断':'代际范围暂不可用';
  const guidance=kind==='connection'?'请确认计划工作台服务仍在运行，连接恢复后点击“刷新数据”；页面也会自动重试。确认当前口径前暂停编辑。':'请修正规则后点击“刷新数据”；页面也会自动重试。';
  if(page==='history'||page==='adjustments'||page==='operation-log')return;
  clearPageTools();
  $('#app').innerHTML=`<section class="card empty-state" role="alert"><h1>${title}</h1><p>${esc(message)}</p><p>${guidance}</p></section>`;
}
async function reloadGenerationState() {
  for(let attempt=0;attempt<3;attempt++) {
    try { await load();return; }
    catch(error) {
      if(!error.connection||attempt===2)throw error;
      await new Promise(resolve=>setTimeout(resolve,400*(attempt+1)));
    }
  }
}
function generationWarnings() {
  const notes=(state.generation_view?.warnings||[]).map(item=>typeof item==='string'?item:item.message).filter(Boolean);
  return notes.length?`<div class="callout subtle" role="status"><p><strong>${generationModeLabel()}范围提示：</strong>${notes.map(esc).join('；')}</p></div>`:'';
}
async function changeGenerationMode(value,control) {
  requireWrite();
  if(generationSwitchPending)return;
  if(gridDraft){control.value=generationMode();throw new Error('请先保存或取消表内修改，再切换车型口径');}
  if(!['detail','summary'].includes(value))throw new Error('请选择单代际或汇总代际');
  if(value===generationMode())return;
  generationSwitchPending=true;syncProductScope();control.disabled=true;
  const app=$('#app');app.inert=true;app.setAttribute('aria-busy','true');
  try {
    const result=await api('/api/settings',{generation_mode:value});
    if(result.ok===false)throw new Error(result.error||result.message||'代际范围切换失败');
    model='';query='';selected=null;rowExpansion.clear();
    await load();
    toast(`已切换为${generationModeLabel()}`);
  } catch(error) {
    // A lost response can follow a successful save. Re-read the authoritative
    // mode before showing another editable table or restoring the selector.
    try {
      await reloadGenerationState();
      if(error.connection&&generationMode()===value)toast(`已重新连接并确认当前口径为${generationModeLabel()}`);
      else toast(error.message,true);
    } catch(recoveryError) {
      showGenerationError('无法确认当前代际范围，请刷新重试。'+recoveryError.message,recoveryError.connection?'connection':'rules');
      toast(recoveryError.message,true);
    }
  } finally {
    generationSwitchPending=false;syncProductScope();control.disabled=!access.canWrite;control.value=generationMode();
    app.inert=false;app.removeAttribute('aria-busy');
    $('#generation-filter')?.focus({preventScroll:true});
  }
}
function compareBrands(a,b) {
  const rank=b=>brands.includes(b)?brands.indexOf(b):brands.length;
  return rank(a)-rank(b)||(a<b?-1:a>b?1:0);
}
function sortedProducts(ps) { return [...ps].sort((a,b)=>compareBrands(a.brand,b.brand)); }
function brandIncluded(name,includeWenjie,includeShangjie){
  return (name!=='问界'||includeWenjie)&&(name!=='尚界'||includeShangjie);
}
function excludedBrandNote(includeWenjie,includeShangjie){
  const excluded=['问界','尚界'].filter(name=>!brandIncluded(name,includeWenjie,includeShangjie));
  return excluded.length?'（不含'+excluded.join('、')+'）':'';
}
function visibleBrands() {
  return [...new Set([...brands,...state.products.map(p=>p.brand)])]
    .filter(name=>page!=='planning'||brandIncluded(name,showWenjie,showShangjie)).sort(compareBrands);
}
function products({includeWenjie=page!=='planning'||showWenjie,includeShangjie=page!=='planning'||showShangjie,applyFilters=true}={}) {
  const term=applyFilters && page==='planning' ? query.trim() : '';
  const matches=scopeSearch(term);
  const matchesProduct=p=>matches(p.brand,p.model,p.version);
  const memberMatches=term ? new Set((memberData().products||[]).filter(matchesProduct).map(p=>p.parent_generation)) : new Set();
  return sortedProducts(state.products.filter(p=>brandIncluded(p.brand,includeWenjie,includeShangjie)&&(!applyFilters||((!brand||p.brand===brand)&&(!model||p.model===model)&&(!term||matchesProduct(p)||memberMatches.has(p.summary_generation))))));
}

function setOptionalBrandVisibility(name,visible) {
  if(name==='问界'){
    showWenjie=visible;writeBrowserPreference(wenjiePreferenceKey,String(visible));
  } else if(name==='尚界'){
    showShangjie=visible;writeBrowserPreference(shangjiePreferenceKey,String(visible));
  }
}
function normalizePlanningFilters() {
  if(!brandIncluded(brand,showWenjie,showShangjie)){brand='';model='';query='';}
  const ps=products({includeWenjie:showWenjie,includeShangjie:showShangjie,applyFilters:false});
  if(model&&!ps.some(p=>p.model===model&&(!brand||p.brand===brand)))model='';
  if(selected&&!ps.some(p=>p.id===selected))selected=null;
}
function planMonths() {
  const known=[...new Set([state.current_month,state.plan_end,earliestReceiptMonth,...allSales().map(s=>s.month),...allModelSales().map(s=>s.month),...allPlans().map(p=>p.month),...(state.history_months||[]),...(state.months||[])])].filter(Boolean).sort();
  if(!known.length)return [];
  const first=`${known[0].slice(0,4)}-01`,last=known.at(-1),result=[];
  for(let month=first;month<=last;month=shift(month,1))result.push(month);
  return result;
}
let renderIndexes=null;
function isPlanMonthOpen(month) {
  return (!state.plan_end||month<=state.plan_end)&&(renderIndexes?renderIndexes.months.has(month):planMonths().includes(month));
}
function productApplies(p,month) { return (!p.start_month||month>=p.start_month)&&(!p.end_month||month<=p.end_month); }
function productPlanAvailable(p,month) {
  if(p.read_only)return false;
  const past=month<state.current_month;
  const row=past?planIndex.get(key(p.id,month)):null;
  const receipt=past&&(isModelPlan(p)?modelReceipts.get(key(modelGroupKey(p),month)):versionReceipts.get(key(p.id,month)));
  return (p.active!==false||past)&&(productApplies(p,month)||row?.sop!=null||row?.forecast!=null||confirmedReceipt(receipt)!=null);
}
function canEditProduct(p,month) {
  return month>=state.current_month&&isPlanMonthOpen(month)&&productPlanAvailable(p,month);
}
function yearMonths(year=planYear) { return Array.from({length:12},(_,i)=>`${year}-${String(i+1).padStart(2,'0')}`); }
function planYears() { return [...new Set([state.current_month,...planMonths(),...(state.model_sales||[]).map(s=>s.month)].filter(Boolean).map(m=>m.slice(0,4)))].sort(); }
function sopCalendarYears(){
  const current=Number(state.current_month.slice(0,4));
  // July and August only extend M+6. The next full year opens in September.
  const last=current+(Number(state.current_month.slice(5,7))>=9?1:0);
  const first=2022;
  return Array.from({length:last-first+1},(_,i)=>String(first+i));
}
function selectPlanYear(year) {
  planYear=year;
}
function metricLabel() { return (state.meta.metrics||[]).find(m=>m.id===metric)?.label || metric; }
function months() { return range==='rolling' ? Array.from({length:12},(_,i)=>shift(state.current_month,i-5)) : yearMonths(); }
function historyMonths() { if(historyRange==='all') return [...new Set(state.sales.map(s=>s.month))].filter(m=>m<state.current_month).sort(); return state.history_months || [-3,-2,-1].map(n=>shift(state.current_month,n)); }
function productGenerations(p) { return p.source_generations?.length?p.source_generations:p.generation?[p.generation]:[]; }
function sourceDates() {
  const meta = state.meta || {};
  const cutoff = meta.exact_cutoff_date || meta.data_through || meta.latest_month || '';
  const salesDate = /^\d{4}-\d{2}$/.test(cutoff) ? shortMonth(cutoff) + '（月表）' : cutoff || '待确认';
  const latest = latestVersionLockMonth();
  return [[ '销量截至', salesDate ], ['计划至', state.plan_end && shortMonth(state.plan_end)],
    ['版本锁单来源月', latest && shortMonth(latest)]]
    .filter(([, value]) => value)
    .map(([label, value]) => `<span>${label} <strong>${esc(value)}</strong></span>`).join('');
}
function latestVersionLockMonth() {
  return (state.sales||[]).filter(r=>r.metric==='locked_orders'&&r.value!=null).map(r=>r.month).sort().at(-1)||'';
}
function modelSale(generation,month){
  if(renderIndexes)return renderIndexes.modelSales.get(JSON.stringify([generation,month,metric]));
  return allModelSales().find(r=>r.generation===generation&&r.month===month&&r.metric===metric);
}
function sumSales(ps,month, data=salesIndex,allowModelTotals=ps.length>1) {
  let value=0,modelReference=false,referenceConflict=false,summaryKnown=0,summaryTotal=0;
  const parents=allowModelTotals?ps.filter(p=>isModelPlan(p)&&(p.summary_generation||p.model_lock_generation)):[];
  const parentKeys=new Set(parents.map(modelGroupKey));
  for(const parent of parents){summaryTotal++;const ref=modelSale(parent.summary_generation||parent.model_lock_generation,month);if(ref?.value!=null){value+=ref.value;summaryKnown++;modelReference=true;}}
  ps=ps.filter(p=>!isModelPlan(p)&&!parentKeys.has(modelGroupKey(p)));
  const groups=new Map(),modelScoped=new Set(),known=new Set(),references=[];
  ps.forEach(p=>productGenerations(p).forEach(g=>{if(!groups.has(g))groups.set(g,[]);groups.get(g).push(p);}));
  for(const [generation,group] of groups){
    const complete=allowModelTotals&&metric==='locked_orders'&&group.length===(renderIndexes
      ?renderIndexes.generationSizes.get(generation)
      :allProducts().filter(p=>!isModelPlan(p)&&productGenerations(p).includes(generation)).length);
    if(complete)group.forEach(p=>modelScoped.add(p.id));
    const ref=complete?modelSale(generation,month):null;
    if(ref?.value!=null)references.push({group,ref});
  }
  for(const entry of references){
    const overlaps=references.some(other=>other!==entry&&entry.group.some(p=>other.group.some(q=>q.id===p.id)));
    if(overlaps){referenceConflict=true;continue;}
    value+=entry.ref.value;entry.group.forEach(p=>known.add(p.id));modelReference=true;
  }
  ps.filter(p=>!modelScoped.has(p.id)).forEach(p=>{const v=data.get(`${key(p.id,month)}|${metric}`);if(v!=null){value+=v;known.add(p.id);}});
  return {value:known.size+summaryKnown?value:null,known:known.size+summaryKnown,total:ps.length+summaryTotal,...(modelReference?{model_reference:true}:{}),...(referenceConflict?{reference_conflict:true}:{})};
}
function sumPlan(ps,month,field,data=planIndex) {
  ps=effectivePlanProducts(ps,month,field,data);
  ps=ps.filter(p=>(productApplies(p,month)&&(p.active!==false||p.end_month||month<state.current_month))||data.get(key(p.id,month))?.[field]!=null);
  const vals=ps.map(p=>planValue(p,month,field,data)); const known=vals.filter(v=>v!=null);
  const partial=ps.some(p=>{const r=data.get(key(p.id,month));return p.summary_generation&&isModelPlan(p)?r?.sop==null&&!!(r?.auto_partial||r?.partial):r?.partial;});
  // Blanks contribute nothing. A single plan value makes the subtotal a mix, even when it is zero.
  const isReceipt=known.length>0&&data!==planIndex&&ps.every((p,i)=>vals[i]==null||data.get(key(p.id,month))?.isReceipt);
  return {value:known.length?known.reduce((a,b)=>a+b,0):null, known:known.length, total:ps.length,
    ...(partial?{partial:true}:{}),...(isReceipt?{isReceipt:true}:{})};
}
function confirmedReceipt(record){
  return record?.status==='settled'||record?.status==='corrected'?record.quantity??null:null;
}
function pendingReceipt(record){
  return record?.status==='pending'&&record.quantity!=null?record.quantity:null;
}
function pendingReceiptSummary(ps,month,includeModelTotals=true){
  if(month>=state.current_month)return {pending:false,total:null};
  let count=0,total=0;
  const add=value=>{if(value!=null){count++;total+=value;}};
  if(!includeModelTotals){
    for(const p of ps){
      const rec=versionReceipts.get(key(p.id,month));
      if(confirmedReceipt(rec)==null)add(pendingReceipt(rec));
    }
    return {pending:count>0,total:count>0?total:null};
  }
  const groups=new Map();
  for(const p of ps){
    const id=modelGroupKey(p);
    if(!groups.has(id))groups.set(id,[]);
    groups.get(id).push(p);
  }
  for(const [id,group] of groups){
    const ids=new Set(group.map(p=>p.id)),catalog=planCatalogGroups.get(id);
    const complete=catalog?.length&&catalog.every(pid=>ids.has(pid));
    if(complete){
      const rec=modelReceipts.get(key(id,month));
      if(confirmedReceipt(rec)!=null)continue;
      const value=pendingReceipt(rec);
      if(value!=null){add(value);continue;}
    }
    const parent=complete&&group.find(p=>p.summary_generation&&isModelPlan(p)&&!p.read_only);
    const children=parent&&planIndex.get(key(parent.id,month))?.sop==null?childProducts([parent]):[];
    if(children.length){
      const sub=pendingReceiptSummary(children,month,true);
      if(sub.pending)add(sub.total);
      continue;
    }
    const included=!complete?group.filter(p=>!isModelPlan(p)):group;
    for(const p of included){
      const rec=versionReceipts.get(key(p.id,month));
      if(confirmedReceipt(rec)==null)add(pendingReceipt(rec));
    }
  }
  return {pending:count>0,total:count>0?total:null};
}
function displayedSop(ps,month,includeModelTotals=true,draft=null){
  const useReceipts=month<state.current_month&&receiptMonths.has(month);
  if(!useReceipts&&!draft)return sumPlan(ps,month,'sop');
  const displayPlans={get(id){
    if(draft?.cells.has(id))return draft.cells.get(id);
    const sop=useReceipts?confirmedReceipt(versionReceipts.get(id)):null;
    return sop==null?planIndex.get(id):{sop,isReceipt:true};
  }};
  if(!includeModelTotals)return sumPlan(ps,month,'sop',displayPlans);
  const groups=new Map();
  for(const p of ps){
    const id=modelGroupKey(p);
    if(!groups.has(id))groups.set(id,[]);
    groups.get(id).push(p);
  }
  const quantities=[];
  for(const [id,group] of groups){
    const ids=new Set(group.map(p=>p.id)),catalog=planCatalogGroups.get(id);
    const complete=catalog?.length&&catalog.every(pid=>ids.has(pid));
    const groupEdited=Boolean(useReceipts&&draft?.editedGroups?.has(id)&&!draft?.models.has(id));
    const actual=complete&&draft?.models.has(id)?draft.models.get(id)
      :useReceipts&&complete&&!groupEdited?confirmedReceipt(modelReceipts.get(key(id,month))):null;
    if(actual!=null){
      quantities.push({value:actual,known:1,total:1,isReceipt:!draft?.models.has(id)});
      continue;
    }
    const parent=complete&&group.find(p=>p.summary_generation&&isModelPlan(p)&&!p.read_only);
    const children=parent&&(displayPlans.get(key(parent.id,month))?.sop==null||groupEdited)?childProducts([parent]):[];
    if(children.length){
      const q=displayedSop(children,month,true,draft);
      if(parent.missing_member_generations?.length)q.partial=true;
      quantities.push(q);
    }else{
      const included=(useReceipts&&!complete)||groupEdited?group.filter(p=>!isModelPlan(p)):group;
      quantities.push(sumPlan(included,month,'sop',displayPlans));
    }
  }
  const known=quantities.filter(q=>q.value!=null);
  return {value:known.length?known.reduce((n,q)=>n+q.value,0):null,
    known:quantities.reduce((n,q)=>n+q.known,0),total:quantities.reduce((n,q)=>n+q.total,0),
    ...(known.length&&known.every(q=>q.isReceipt)?{isReceipt:true}:{}),
    ...(quantities.some(q=>q.partial)?{partial:true}:{})};
}
function quantity(q, pending='待维护') {
  if(q.value==null)return q.reference_conflict?'<span class="missing" title="关联的新旧来源在同月都有车型锁单，请核对来源">来源冲突</span>':`<span class="missing">${pending}</span>`;
  const note=[q.model_reference?'源表交车锁单数量行，车型原值':'',q.reference_conflict?'同一版本的新旧来源同月冲突，冲突部分未汇总':'',q.partial||q.known<q.total?'仅已知项合计，仍有缺项':''].filter(Boolean).join('；');
  return note?`<span title="${note}" aria-label="${fmt(q.value)}，${note}">${fmt(q.value)}</span>`:fmt(q.value);
}
function opt(value,label,current) { return `<option value="${esc(value)}" ${value===current?'selected':''}>${esc(label)}</option>`; }
function clearPageTools() {
  for (const panel of [$('#page-tools'), $('#plan-period'), $('#primary-actions'), $('#plan-options')]) {
    if (!panel) continue;
    if (panel.hidePopover && panel.matches(':popover-open')) panel.hidePopover();
    panel.replaceChildren();
  }
}
function pageHeading(name=page) {
  return `<h1 class="visually-hidden${name==='planning'?' plan-title':''}">${titles[name]}</h1>`;
}
function button(text,action,cls='secondary',extra='') { if (writeActions.has(action)&&!access.canWrite) extra+=' disabled title="'+esc(readOnlyMessage)+'"'; return `<button type="button" class="button ${cls}" data-action="${action}" ${extra}>${text}</button>`; }
function selectedPanel(ps) {
  const picked=selected?ps.filter(p=>p.id===selected):ps;
  const dates=[...historyMonths(),state.current_month], aggregate=dates.map(m=>sumSales(picked,m)),totals=aggregate.map(q=>q.value);
  const max=Math.max(1,...totals.filter(v=>v!=null));
  return `<div class="two-col page-section"><section class="card"><div class="panel-head"><div><h2>历史锁单参考</h2><p>${selected?esc(picked[0]?.version||'已选版本'):'当前筛选范围'} · ${esc(metricLabel())}</p></div></div><div class="bar-chart" role="img" aria-label="最近三个月及本月订单参考">${dates.map((m,i)=>`<div class="bar-column"><span class="bar-value">${fmt(totals[i])}${aggregate[i].known<aggregate[i].total&&totals[i]!=null?'*':''}</span><div class="bar-track"><div class="bar ${i===dates.length-1?'current':''}" style="height:${totals[i]==null?0:Math.max(2,totals[i]/max*100)}%"></div></div><span>${shortMonth(m)}${i===dates.length-1?' 累计':''}</span></div>`).join('')}</div></section><section class="card"><div class="panel-head"><div><h2>品牌维护进度</h2><p>${shortMonth(target)} · SOP计划</p></div><span class="badge neutral">${ps.length} 个版本</span></div><div class="brand-progress">${brands.filter(b=>!brand||brand===b).map(b=>{
    const bp=ps.filter(p=>p.brand===b);const done=bp.filter(p=>{const v=planIndex.get(key(p.id,target));return v?.sop!=null;}).length;
    const latest=bp.map(p=>planIndex.get(key(p.id,target))).filter(Boolean).sort((a,b)=>b.updated_at.localeCompare(a.updated_at))[0];
    return `<div class="progress-row"><strong>${b}</strong><div><div class="progress-label"><span>${done}/${bp.length} 已维护</span><span>${latest?esc(latest.owner):'等待维护'}</span></div><div class="progress-track"><i style="width:${bp.length?done/bp.length*100:0}%"></i></div></div><span class="badge ${done===bp.length&&bp.length?'good':'warn'}">${done===bp.length&&bp.length?'已齐全':'待补齐'}</span></div>`;
  }).join('')}</div></section></div>`;
}
function annualQuantity(ps,visibleMonths,field,allowModelTotals=ps.length>1,quantityAt=m=>field==='locks'?sumSales(ps,m,salesIndex,allowModelTotals):displayedSop(ps,m,allowModelTotals)) {
  const quantities=visibleMonths.map(quantityAt).filter(q=>q.total>0);
  const known=quantities.filter(q=>q.value!=null),partial=known.some(q=>q.partial||q.known<q.total);
  return {value:known.length?known.reduce((sum,q)=>sum+q.value,0):null,knownMonths:known.length,totalMonths:quantities.length,partial,complete:quantities.length>0&&known.length===quantities.length&&!partial,model_reference:known.some(q=>q.model_reference)};
}
function annualCell(ps,visibleMonths,field,planYear='',allowModelTotals=ps.length>1) {
  const q=annualQuantity(ps,visibleMonths,field,allowModelTotals);
  const title=[planYear?`${planYear}年1—12月${field==='locks'?'锁单':'SOP计划'}，含视图外月份`:'',q.model_reference?'含车型汇总锁单':''].filter(Boolean).join('；');
  return `<td class="annual-total number${planYear?' calendar-plan':''}"${planYear?` data-plan-year="${planYear}"`:''}${title?` title="${title}"`:''}>${q.value==null?'':`<strong>${fmt(q.value)}</strong>`}</td>`;
}
function calendarPlanCell(ps,year,field,allowModelTotals=ps.length>1) {
  return annualCell(ps,yearMonths(year),field,year,allowModelTotals);
}
function calendarPlanHeader(year) {
  return `<th scope="col" class="annual-total calendar-plan" data-plan-year="${year}" title="${year}年1—12月总计，包含视图外月份">${year}总计</th>`;
}
function planMonthHeaders(visible,rolling,year,ps) {
  const receiptColumn=m=>ps&&m<state.current_month&&receiptMonths.has(m)&&displayedSop(ps,m).isReceipt;
  return `${visible.map((m,i)=>`<th scope="col" class="${m===state.current_month?'selected-month':''}${m<state.current_month?' past-month':''}${receiptColumn(m)?' receipt-actual':''}" title="${m}${m<state.current_month?' · 已过去月份':''}${isPlanMonthOpen(m)?'':' · SOP未开放'}">${rolling?shortMonth(m):`${Number(m.slice(5))}月`}${rolling?`<span class="month-tag">${i<5?`M${i-5}`:i===5?'本月':`M+${i-5}`}</span>`:m===state.current_month?'<span class="month-tag">本月</span>':''}</th>${rolling&&m.endsWith('-12')?calendarPlanHeader(m.slice(0,4)):''}`).join('')}${rolling?'':`<th scope="col" class="annual-total">${year}总计</th>`}`;
}
function planMetricRow(ps,label,level,id,visibleMonths,field,{isOpen=false,showName=true,rowSpan=1,blockStart=false}={}) {
  const one=level==='version', p=one?ps[0]:null;
  const cls=(level==='total'?'total-row':level==='brand'?'group-row':one?'version-row':'model-row')+(ps.some(p=>p.parent_generation)?' generation-member-row':'');
  const isLock=field==='locks';
  let labelContent=`<strong>${esc(label)}</strong>`;
  if(one){
    labelContent=`<button class="row-link" data-detail="${esc(p.id)}">${esc(label)}</button>${p.read_only?'<small>自动汇总 · 只读</small>':p.active===false?'<small>已停用</small>':''}${p.name_conflict?'<small class="catalog-alert">同名待区分</small>':''}`;
  } else if(showName && level==='model'){
    const isParentSelected = !ps[0].parent_generation && model===ps[0].model && (!brand||brand===ps[0].brand);
    const parentProduct = ps[0].parent_generation ? state.products.find(item=>item.summary_generation===ps[0].parent_generation) : null;
    const targetBrand = parentProduct ? parentProduct.brand : ps[0].brand;
    const targetModel = parentProduct ? parentProduct.model : ps[0].model;
    const memberAttr = ps[0].parent_generation
      ? ` data-select-generation="${esc(ps[0].generation || (ps[0].brand + ' ' + ps[0].model))}" data-select-member-label="${esc(ps[0].model)}"`
      : '';
    const isMemberSelected = Boolean(ps[0].parent_generation && trendFocusOverride?.generation === (ps[0].generation || (ps[0].brand + ' ' + ps[0].model)));
    labelContent=`<span class="model-name"><span>${esc(label)}</span></span>`;
    const kind=planChildKind(ps);
    const hasDetails=kind==='generations'
      ? childProducts(ps).some(child=>!rowHidden('model',modelGroupKey(child)))
      : ps.some(product=>!isModelPlan(product)&&!productHidden(product));
    if(gridDraft){
      if(hasDetails){
        const action=` title="${isOpen?'收起':'展开'}${kind==='generations'?'单代际':'版本'}"${gridLocked()?' disabled':''}`;
        labelContent=`<button type="button" class="model-name row-toggle" data-expand="${esc(id)}" aria-expanded="${isOpen}"${action}><span>${esc(label)}</span></button>`;
      }
    }else{
      const caret=hasDetails
        ? `<button type="button" class="row-caret" data-expand="${esc(id)}" aria-expanded="${isOpen}" aria-label="${isOpen?'收起':'展开'}${esc(label)}明细" title="${isOpen?'收起':'展开'}明细"></button>`
        : '<span class="row-caret-spacer" aria-hidden="true"></span>';
      labelContent=`<span class="model-name-wrap">${caret}<button type="button" class="model-name-link${isParentSelected||isMemberSelected?' is-selected':''}" data-select-brand="${esc(targetBrand)}" data-select-model="${esc(targetModel)}"${memberAttr} title="查看 ${esc(ps[0].brand+' '+ps[0].model)} 大定/锁单趋势与库存">${esc(label)}</button></span>`;
    }
  }
  const modelComplete=level==='model'&&planCatalogGroups.get(id)?.every(pid=>ps.some(item=>item.id===pid));
  const modelDraft=modelComplete&&gridDraft?gridRow(gridDraft.modelRows.get(id)):null;
  const draftRow=one&&gridDraft?gridRow(p.id):modelDraft;
  const canCorrectHistory=draftRow&&!isLock&&gridDraft.historicalReceiptCorrection;
  const contributors=canCorrectHistory&&draftRow.virtual?allProducts().filter(product=>modelGroupKey(product)===id):[];
  if(draftRow&&one&&field==='sop')labelContent=gridLabel(draftRow);
  if(!gridDraft&&level!=='total'&&showName)labelContent+=hiddenControl(level,id,one?`${p.model} · ${p.version}`:label);
  const nameCell=showName?`<th scope="row" class="sticky-name"${rowSpan>1?` rowspan="${rowSpan}"`:''}>${labelContent}</th>`:'';
  if(field==='demand'||field==='stock')return demandRow(ps,level,visibleMonths,nameCell,cls,field,blockStart);
  const cells=visibleMonths.map(m=>{
    const past=m<state.current_month?' past-month':'';
    let cell;
    if(isLock) {
      const actual=sumSales(ps,m,salesIndex,!one);
      const modelOnly=one&&state.meta?.version_lock_basis==='model_lock_row'&&allModelSales().some(r=>r.generation===p.generation&&r.month===m&&r.value!=null);
      cell=`<td class="history-cell number${past}" title="${m>state.current_month?'尚未发生':modelOnly?'源表仅提供车型锁单数，未分配至版本':actual.value==null?one?'源表暂无该月版本锁单数':'源表暂无该月车型锁单数':one?'源表“版本／数量”行，版本原值':actual.model_reference?'源表“交车锁单／数量”行，车型原值':'当月来源锁单数'}">${quantity(actual,'—')}</td>`;
    } else {
      const q=displayedSop(ps,m,!one);
      const pending=past?pendingReceiptSummary(ps,m,!one):{pending:false,total:null};
      const hasPending=pending.pending;
      const isHistoryPlan=Boolean(past&&q.value!=null&&!q.isReceipt&&!hasPending);
      const open=isPlanMonthOpen(m)&&(!one||productPlanAvailable(p,m));
      const closedLabel=one&&p.read_only?'—':one&&!productApplies(p,m)?'未适用':one&&p.active===false?'—':'未开放';
      const title=hasPending
        ?(q.isReceipt?`含待确认入库量（未结算）：${fmt(pending.total)}，未计入已结算实绩`:q.value!=null?`待确认入库量（未结算）：${fmt(pending.total)}；当前仍按历史SOP计划展示`:`存在待确认入库量（未结算）：${fmt(pending.total)}`)
        :isHistoryPlan?'已过去月份，当前显示历史SOP计划（尚无入库实绩）'
        :q.isReceipt?'已结算实际入库量':past?'已过去月份，计划量只读':open?'':one&&p.read_only?'自动汇总的版本行只读，请展开单代际维护成员计划':one&&p.active===false?'版本已停用，已有计划保留':one&&!productApplies(p,m)?'此月不在版本适用月份内':'此月份不在已开放计划范围内';
      cell=`<td class="sop-cell number${past}${q.isReceipt?' receipt-actual':''}${hasPending?' receipt-pending':''}${isHistoryPlan?' history-plan':''}${open?'':' closed-month'}"${title?` title="${title}"`:''}>${one&&!past&&open&&access.canWrite?`<button class="edit-cell" data-edit="${p.id}" data-month="${m}" aria-label="编辑${esc(p.version)} ${m} SOP计划${q.value==null?'（待维护）':''}" title="${q.value==null?'待维护':'编辑计划量'}">${quantity(q,'—')}</button>`:quantity(q,open?'—':closedLabel)}</td>`;
    }
    if(draftRow&&!isLock){
      const editable=past
        ? canCorrectHistory&&isPlanMonthOpen(m)&&(draftRow.original
          ? productPlanAvailable(draftRow.original,m)
          : confirmedReceipt(gridReceipt(draftRow,m))!=null || contributors.some(product=>productPlanAvailable(product,m)))
        : modelDraft?isPlanMonthOpen(m)&&(!draftRow.original||canEditProduct(draftRow.original,m)):canEditProduct(p,m);
      if(editable){
        const draftReceipt=gridReceipt(draftRow,m);
        const draftConfirmed=confirmedReceipt(draftReceipt)!=null;
        const draftPending=past&&!draftConfirmed&&pendingReceipt(draftReceipt)!=null;
        cell=`<td class="sop-cell number${past}${draftConfirmed?' receipt-actual':''}${draftPending?' receipt-pending':''}">${gridCell(draftRow,m)}</td>`;
      }
    }
    return cell+(range==='rolling'&&m.endsWith('-12')?calendarPlanCell(ps,m.slice(0,4),field,!one):'');
  }).join('');
  return `<tr class="${cls} ${isLock?'metric-lock-row':'metric-plan-row'}${!one&&showName?' summary-start':''}${blockStart?' metric-block-start':''}" data-plan-metric="${field}"${gridDraft&&!isLock?gridTotalLine(ps,level,id,draftRow):''}${one?` data-version="${esc(p.id)}"`:''}>${nameCell}<td class="sticky-metric"><span class="metric-label ${isLock?'lock-label':'plan-label'}">${isLock?'锁单数':'SOP计划量'}</span></td>${cells}${range==='rolling'?'':annualCell(ps,visibleMonths,field,'',!one)}</tr>`;
}
function committeeRows(ps,scope,id,visibleMonths,levels) {
  // Brand and grand totals use the filtered root models, never their expanded detail rows.
  const modelKeys=[...new Set(ps.map(modelGroupKey))];
  const rowClass=scope==='brand'?' group-row':scope==='total'?' total-row':'';
  const scopeAttr=scope==='version'?`data-committee-version="${esc(id)}"`:scope==='model'?`data-committee-model="${esc(id)}"`:scope==='brand'?`data-committee-brand="${esc(id)}"`:'data-committee-total';
  return levels.map(level=>{
    const valueAt=month=>{
      let total=null;
      for(const modelKey of modelKeys){
        const record=committeeIndex.get(committeeKey(level,modelKey,month));
        const amount=scope==='version'?record?.versions?.[id]:record?.sop;
        if(amount!=null)total=(total??0)+amount;
      }
      return total;
    };
    const annual=year=>{
      const values=yearMonths(year).map(valueAt).filter(value=>value!=null);
      return `<td class="annual-total number${range==='rolling'?' calendar-plan':''}" data-plan-year="${year}">${values.length?fmt(values.reduce((total,value)=>total+value,0)):''}</td>`;
    };
    const cells=visibleMonths.map(month=>{
      const value=valueAt(month),past=month<state.current_month?' past-month':'';
      return `<td class="number${past}">${value==null?'':fmt(value)}</td>${range==='rolling'&&month.endsWith('-12')?annual(month.slice(0,4)):''}`;
    }).join('');
    return `<tr class="committee-row${rowClass}" data-committee-level="${level}" ${scopeAttr}><th scope="row" class="sticky-metric">上期${committeeLevels[level]}</th>${cells}${range==='rolling'?'':annual(planYear)}</tr>`;
  }).join('');
}
function demandLookupKey(brand,model,month) {
  const norm=v=>String(v||'').normalize('NFKC').replace(/\s+/g,' ').trim().toLowerCase();
  return JSON.stringify([norm(brand),norm(model),month]);
}
function hasStock(){return !!state?.plan_metrics?.some(r=>r.metric==='monthly_stock');}
function planObservations(){
  const result={stock:new Map(),demand:new Map()};
  for(const r of state.plan_metrics||[]){
    const index=r.metric==='monthly_stock'?result.stock:result.demand;
    index.set(demandLookupKey(r.brand,r.model,r.month),r);
  }
  return result;
}
function demandQuantity(ps,month,field='demand',version=false) {
  const index=(renderIndexes?.observations||planObservations())[field];
  const observed=p=>index.get(demandLookupKey(p.brand,p.model,month));
  if(version)return observed(ps[0])?.versions?.[ps[0].id]??null;
  const groups=new Map();for(const p of ps){const id=modelGroupKey(p);if(!groups.has(id))groups.set(id,[]);groups.get(id).push(p);}
  const valueFor=group=>{
    const lookup=p=>field==='stock'?observed(p):(renderIndexes?renderIndexes.demand.get(demandLookupKey(p.brand,p.model,month)):
      (state.demand_plans||[]).find(r=>demandLookupKey(r.brand,r.model,r.month)===demandLookupKey(p.brand,p.model,month)))??observed(p);
    const row=lookup(group[0]);
    if(row?.quantity!=null)return row.quantity;
    const children=childProducts(group),members=new Map();for(const child of children){const id=modelGroupKey(child);if(!members.has(id))members.set(id,[]);members.get(id).push(child);}
    const values=[...members.values()].map(items=>lookup(items[0])?.quantity).filter(v=>v!=null);
    return values.length?values.reduce((sum,v)=>sum+v,0):null;
  };
  const values=[...groups.values()].map(valueFor).filter(v=>v!=null);
  return values.length?values.reduce((sum,v)=>sum+v,0):null;
}
function demandRow(ps,level,visibleMonths,nameCell='',rowClass='',field='demand',blockStart=false) {
  const stock=field==='stock',value=m=>demandQuantity(ps,m,field,level==='version');
  const yearly=year=>{const values=(stock?[year+"-12"]:yearMonths(year)).map(value).filter(v=>v!=null);return `<td class="annual-total number calendar-plan">${values.length?fmt(values.reduce((sum,v)=>sum+v,0)):''}</td>`;};
  const cls=rowClass||(level==='total'?'total-row':level==='brand'?'group-row':'model-row');
  const cells=visibleMonths.map(m=>`<td class="number${m<state.current_month?' past-month':''}">${quantity({value:value(m)},'—')}</td>${range==='rolling'&&m.endsWith('-12')?yearly(m.slice(0,4)):''}`).join('');
  return `<tr class="${cls} metric-${field}-row${level==='version'?(blockStart?' metric-block-start':''):(nameCell?' summary-start':'')}" data-plan-metric="${field}"${level==='version'?` data-version="${esc(ps[0].id)}"`:''}>${nameCell}<td class="sticky-metric"><span class="metric-label">${stock?'月末库存':'要货计划'}</span></td>${cells}${range==='rolling'?'':yearly(planYear)}</tr>`;
}
function planRow(ps,label,level,id,visibleMonths,isOpen=false) {
  const committeeLevelRows=ps.length&&state.committee?visibleCommitteeLevels(level):[];
  const enabled=level==='brand'||level==='total'?brandDisplay:{locks:showLocks,demand:showDemand,stock:showStock};
  const fields=['locks','demand','sop','stock'].filter(field=>field==='sop'||enabled[field]);
  const rowSpan=fields.length+committeeLevelRows.length;
  return fields.map((field,i)=>planMetricRow(ps,label,level,id,visibleMonths,field,{isOpen,showName:i===0,rowSpan})).join('')+
    (committeeLevelRows.length?committeeRows(ps,level,id,visibleMonths,committeeLevelRows):'');
}
function planVersionRows(ps,visibleMonths) {
  const levels=visibleCommitteeLevels('version');
  const period=range==='rolling'?[...new Set([...visibleMonths,...visibleMonths.filter(m=>m.endsWith('-12')).flatMap(m=>yearMonths(m.slice(0,4)))])]:visibleMonths;
  const fields=[];
  if(versionDisplay.locks)fields.push('locks');
  if(versionDisplay.demand)fields.push('demand');
  fields.push('sop');
  if(versionDisplay.stock)fields.push('stock');
  return fields.map(field=>ps.filter(p=>!isModelPlan(p)&&!productHidden(p)).map((p,i)=>{
    const rows=field==='sop'?levels.filter(level=>period.some(m=>
      committeeIndex.get(committeeKey(level,modelGroupKey(p),m))?.versions?.[p.id]!=null)):[];
    return planMetricRow([p],p.version,'version',p.id,visibleMonths,field,{blockStart:i===0,rowSpan:1+rows.length})+
      (rows.length?committeeRows([p],'version',p.id,visibleMonths,rows):'');
  }).join('')).join('');
}
function planToolIcon(name) {
  const paths={
    hide:'<path d="m3 3 18 18M10.6 5.2c.5-.1.9-.2 1.4-.2 6.5 0 10 7 10 7a18 18 0 0 1-3.1 3.9M6.1 6.1A19 19 0 0 0 2 12s3.5 7 10 7a12 12 0 0 0 5.3-1.4M10 10a2.8 2.8 0 0 0 4 4"/>',
    target:'<circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="5"/><circle cx="12" cy="12" r="1"/>',
    receipt:'<path d="M3 5h11v12H3zm11 4h4l3 4v4h-7"/><circle cx="7" cy="18" r="2"/><circle cx="17" cy="18" r="2"/>',
    weeks:'<path d="M4 20V4m0 16h16M8 16v-3m4 3V9m4 7V6"/>',
    calendar:'<rect x="3" y="5" width="18" height="16" rx="2"/><path d="M3 10h18M8 3v4m8-4v4"/>',
    minutes:'<path d="M6 3h9l4 4v14H6zM14 3v5h5M9 12h7M9 16h5"/>',
    edit:'<path d="m16 3 5 5-12 12H4v-5L16 3Z"/><path d="m13 6 5 5"/>',import:'<path d="M12 3v12m-4-4 4 4 4-4M4 16v5h16v-5"/>',export:'<path d="M12 16V4m-4 4 4-4 4 4M4 16v5h16v-5"/>',search:'<circle cx="10" cy="10" r="6"/><path d="m15 15 5 5"/>',expand:'<path d="M4 5h16M4 19h16m-4-9-4-4-4 4m0 4 4 4 4-4"/>',restore:'<path d="M2 12s3-7 10-7 10 7 10 7-3 7-10 7S2 12 2 12Z"/><circle cx="12" cy="12" r="3"/>'};
  return `<svg class="plan-tool-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${paths[name]}</svg>`;
}
function planChildrenRows(ps,visibleMonths){
  if(planChildKind(ps)==='versions')return planVersionRows(ps,visibleMonths);
  const children=childProducts(ps),groups=new Map();
  for(const p of children){const id=modelGroupKey(p);if(!groups.has(id))groups.set(id,[]);groups.get(id).push(p);}
  let rows='';
  for(const [id,items] of groups){
    if(rowHidden('model',id))continue;
    const opened=planRowExpanded(id,'versions');
    rows+=planRow(items,items[0].model,'model',id,visibleMonths,opened);
    if(opened)rows+=planVersionRows(items,visibleMonths);
  }
  return rows;
}
function planning() {
  // Keep the indexes local to one render so refreshed data and edits can't reuse stale values.
  renderIndexes={
    months:new Set(planMonths()),
    observations:planObservations(),
    demand:new Map((state.demand_plans||[]).map(r=>[demandLookupKey(r.brand,r.model,r.month),r])),
    modelSales:new Map(),
    generationSizes:new Map(),
  };
  try{
    for(const row of allModelSales()){
      const id=JSON.stringify([row.generation,row.month,row.metric]);
      if(!renderIndexes.modelSales.has(id))renderIndexes.modelSales.set(id,row);
    }
    for(const p of allProducts())if(!isModelPlan(p))for(const g of new Set(productGenerations(p))){
      renderIndexes.generationSizes.set(g,(renderIndexes.generationSizes.get(g)||0)+1);
    }
    renderPlanning();
  }finally{renderIndexes=null;}
}
function renderPlanning() {
  if(generationViewError)return showGenerationError(generationViewError);
  normalizePlanningFilters();
  syncPlanLayout();
  syncProductScope();
  const years=sopCalendarYears();selectPlanYear(years.includes(planYear)?planYear:state.current_month.slice(0,4));
  const ps=products(),visible=months(),editable=visible.filter(isPlanMonthOpen),rolling=range==='rolling';
  if(!editable.includes(target))target=editable.find(m=>m===state.current_month)||editable[0]||'';
  const metrics=[['锁单','locks',showLocks],['要货计划','demand',showDemand],['库存','stock',showStock]];
  const disabled=gridLocked()?' disabled':'';
  const committeeChecks=(scope,label,flags)=>[1,2,3].map(level=>
    `<label><input type="checkbox" data-action="toggle-committee" data-committee-scope="${scope}" data-committee-level="${level}" aria-label="${label}显示上期${committeeLevels[level]}"${flags[level-1]?' checked':''}${disabled}></label>`).join('');
  const metricToggles=`<div class="view-matrix metric-matrix${state.committee?' with-committee':''}">
    ${state.committee?'<div class="metric-groups"><strong>指标显示</strong><strong>上期计委</strong></div>':''}
    <div class="view-heading"><strong>层级</strong>${metrics.map(([name])=>`<span>${name}</span>`).join('')}${state.committee?'<span>一级</span><span>二级</span><span>三级</span>':''}</div>
    ${[['brand','到品牌'],['model','到车型'],['version','到版本']].map(([scope,label])=>{
      const byBrand=scope==='brand',versions=scope==='version';
      const prefix=byBrand?'brand-':versions?'version-':'';
      const checks=metrics.map(([name,key,on])=>{
        const checked=byBrand?brandDisplay[key]:versions?versionDisplay[key]:on;
        return `<label><input type="checkbox" data-action="toggle-${prefix}${key}" aria-label="${name}${label}"${checked?' checked':''}${disabled}></label>`;
      }).join('');
      const flags=byBrand?brandCommitteeLevels:versions?versionCommitteeLevels:showCommitteeLevels;
      return `<div class="view-choice" role="group" aria-label="${label}"><span>${label}</span>${checks}${state.committee?committeeChecks(scope,label,flags):''}</div>`;
    }).join('')}
  </div>`;
  const displayToggles=[
    ['问界','toggle-wenjie',showWenjie],['尚界','toggle-shangjie',showShangjie],
  ].map(([label,action,on])=>button(label,action,'small lock-toggle',`aria-pressed="${on}" aria-label="显示${label}"`));
  const expansionButtons=[['expand-versions','版本'],['expand-generations','合并代际']].map(([action,label])=>{
    const open=bulkRowsExpanded(expansionActions[action]);
    return button(label,action,'small lock-toggle',`aria-pressed="${open}" aria-expanded="${open}" aria-label="${open?'收起':'展开'}${label}"${gridLocked()?' disabled':''}`);
  });
  let rows='';
  if(gridDraft)gridDraft.totalLines=[];
  for(const b of [...new Set([...brands,...ps.map(p=>p.brand)])]) {
    const bp=ps.filter(p=>p.brand===b);if(!bp.length||rowHidden('brand',b))continue;
    rows+=planRow(bp,b,'brand',b,visible);
    for(const m of [...new Set(bp.map(p=>p.model))]) {
      const mp=bp.filter(p=>p.model===m),id=`${b}|${m}`,opened=planRowExpanded(id,planChildKind(mp));
      if(rowHidden('model',id))continue;
      rows+=planRow(mp,m,'model',id,visible,opened);
      if(opened)rows+=planChildrenRows(mp,visible);
    }
  }
  rows+=planRow(ps,brand?`${brand}合计`:showWenjie&&showShangjie?'鸿蒙智行合计':'合计'+excludedBrandNote(showWenjie,showShangjie),'total','',visible);
  const actions = gridDraft
    ? button(gridDraft.saving?'正在保存…':gridDraft.uncertain?'重试确认保存':'保存修改','grid-save','primary small',gridDraft.saving?'disabled':'')
      + button(gridDraft.uncertain?'退出并核对':'取消','grid-cancel','small',gridDraft.saving?'disabled':'')
    : (state.weekly_maintenance ? weeklyProgress(state.weekly_maintenance) : '')
      + button(`${planToolIcon('edit')}维护`,'bulk-plan','primary small');
  const secondary = gridDraft
    ? button(`${planToolIcon('export')}模板`,'plan-template','small',gridLocked()?'disabled':'')
      + button(`${planToolIcon('import')}导入`,'import-plan','small',gridLocked()?'disabled':'')
      + button(`${planToolIcon('minutes')}生成纪要`,'meeting-minutes','small',gridLocked()?'disabled':'')
    : button(`${planToolIcon('minutes')}生成纪要`,'meeting-minutes','small')
      + button(`${planToolIcon('export')}导出`,'export-plan','small')
      + button('车型设置','manage-products','small');
  const tools = $('#page-tools'), options = $('#plan-options'), primary = $('#primary-actions');
  if (primary) primary.innerHTML = (gridDraft?secondary:'')+actions;
  const period=$('#plan-period');
  if(period)period.innerHTML=`<label class="field inline-field"><span>周期</span><select aria-label="周期" id="range-filter" ${gridDraft?'disabled':''}>${opt('rolling','M+6',range)}${years.map(y=>opt(y,y+'全年',rolling?'':planYear)).join('')}</select></label>`;
  if (tools) tools.innerHTML = `
    <button type="button" class="button" popovertarget="plan-options"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M3 7h4m4 0h10M3 17h10m4 0h4"/><circle cx="9" cy="7" r="2"/><circle cx="15" cy="17" r="2"/></svg>视图设置</button>
    ${!gridDraft ? `<div class="toolbar plan-actions">${secondary}</div>` : ''}`;
  if (options) options.innerHTML = `${viewControls()}<div class="display-toggles"><div class="view-matrix"><span class="plan-toggle-group" role="group" aria-label="品牌显示"><strong>品牌显示</strong>${displayToggles.join('')}</span><span class="plan-toggle-group" role="group" aria-label="明细层级"><strong>明细层级</strong>${expansionButtons.join('')}</span></div>${metricToggles}</div>`;
  $('#app').innerHTML=`${pageHeading('planning')}
    ${state.weekly_maintenance?weeklyNotice(state.weekly_maintenance):''}${gridToolbar()}${generationWarnings()}<section class="card plan-card annual-sheet${gridDraft?' grid-editing':''}${rolling?' rolling-sheet':''}" aria-label="${rolling?'M+6':planYear+'年'}SOP计划表"><div class="table-scroll" tabindex="0" aria-label="${showLocks||brandDisplay.locks||versionDisplay.locks?'锁单和':''}SOP计划表，可横向滚动"><table class="plan-table" style="--plan-month-count:${visible.length}"><thead><tr><th scope="col" class="sticky-name">品牌 / 车型 / 版本</th><th scope="col" class="sticky-metric">指标</th>${planMonthHeaders(visible,rolling,planYear,ps)}</tr></thead><tbody>${ps.length||gridDraft?rows:`<tr><td colspan="${visible.length+3}" class="empty-state">没有符合筛选条件的版本</td></tr>`}</tbody></table></div></section>`;
  if(model&&ps.length&&typeof mountOrderTrend==='function')mountOrderTrend(ps,trendFocusOverride);
  if(gridDraft)updateGridTotals();
  if(gridDraft){$$('#page-tools select,.saved-view-strip input,.saved-view-strip select,.saved-view-strip button,[data-action=toggle-wenjie],[data-action=toggle-shangjie],[data-action=export-plan]').forEach(el=>el.disabled=true);if(gridLocked())$$('[data-expand]').forEach(el=>el.disabled=true);}
}
function openDialog(html) {
  const dialog=$('#edit-dialog'),content=$('#dialog-content');
  dialog.classList.toggle('catalog-dialog',html.includes('id="catalog-manager"'));
  dialog.classList.toggle('export-dialog',html.includes('id="export-plan-form"')||html.includes('id="import-plan-form"'));
  dialog.classList.toggle('minutes-dialog',html.includes('id="meeting-minutes"'));
  $('[data-close]',dialog).disabled=false;
  content.innerHTML=html;
  const title=$('h2',content);
  if(title)title.id='dialog-title';
  applyAccessControls();
  if(!dialog.open)dialog.showModal();
}
function closeDialog() { $('#edit-dialog').close(); }
function catalogSourceLookup() {
  const sheetBySource=new Map((state.sources||[]).map(source=>[source.id,source.sheet||'']));
  const sheets=new Set(sheetBySource.values());
  const basis=state.meta?.version_lock_basis;
  const modelGroups=new Map();
  for(const p of allProducts().filter(p=>!isModelPlan(p)&&!p.read_only&&!p.summary_generation&&p.source_backed!==false)){
    const key=modelGroupKey(p);
    if(!modelGroups.has(key))modelGroups.set(key,new Set());
    for(const generation of productGenerations(p))modelGroups.get(key).add(generation);
  }
  function indexSheets(rows,field){
    const index=new Map();
    for(const row of rows){
      if(row.metric!=='locked_orders'||!row[field]||!sheetBySource.has(row.source_id))continue;
      if(!index.has(row[field]))index.set(row[field],new Set());
      index.get(row[field]).add(sheetBySource.get(row.source_id));
    }
    return index;
  }
  const versions=indexSheets(allSales(),'product_id'), models=indexSheets(allModelSales(),'generation');
  return p=>{
    const isModel=isModelPlan(p);
    const version=isModel?'':(p.source_versions?.join('、')||p.configuration||p.source_version);
    const generation=p.source_generation||p.generation;
    const identity=(names)=>[...names,version].filter(Boolean).join(' · ');
    if(p.source_backed&&p.source_present===false){
      return [identity([generation]),'本次来源未包含'].filter(Boolean).join(' · ');
    }

    const names=new Set(), refs=versions.get(p.id);
    if(isModel||p.source_backed!==false){
      const candidates=new Set(productGenerations(p));
      if(isModel)for(const name of modelGroups.get(modelGroupKey(p))||[])candidates.add(name);
      for(const name of candidates)if(models.has(name))names.add(name);
    }
    if(!isModel){
      for(const sheet of refs||[]){
        const name=sheet.endsWith('by月')?sheet.slice(0,-3).trim():generation;
        if(name)names.add(name);
      }
      if(!names.size&&p.source_present&&p.source_backed&&sheets.has(generation+'by月'))names.add(generation);
    }
    if(!names.size){
      if(isModel){
        const match=lockModelChoices().find(x=>x.brand===p.brand&&x.model===p.model);
        if(match)return match.generation;
      }
      if(p.source_backed&&generation)return identity([generation]);
      if(p.source_backed===false)return '手工建立 · 尚未关联销量来源';
      return [identity([generation]),'来源位置未记录'].filter(Boolean).join(' · ');
    }
    const note=isModel?'':basis==='model_lock_row'?'仅车型锁单':basis==='unconfirmed'?'版本锁单口径待确认':'';
    return [identity(names),note].filter(Boolean).join(' · ');
  };
}
function productManager() {
  const groups=new Map(),sourceFor=catalogSourceLookup();
  for(const p of allProducts()){
    if(p.read_only||p.summary_generation)continue;
    const key=modelGroupKey(p),source=sourceFor(p);
    if(!groups.has(key))groups.set(key,[]);
    groups.get(key).push({p,source,search:[p.brand,p.model,p.version,source].join(' ').toLowerCase()});
  }
  function catalogRows(term){
    const rows=[];
    for(const members of groups.values()){
      const visible=members.filter(entry=>entry.search.includes(term));
      const canRetire=access.canManageModels&&members.some(({p})=>p.active!==false);
      visible.forEach(({p,source},index)=>{
        const title=esc(p.brand+' '+p.model);
        const modelCell=index===0?`<td rowspan="${visible.length}"><div title="${title}">${esc(p.brand)} <strong>${esc(p.model)}</strong></div>${access.canManageModels?`<div class="grid-row-actions">
          ${canRetire?`<button type="button" class="button small" data-catalog-retire="${esc(p.id)}" aria-label="停用车型 ${title}">停用车型</button>`:''}
          <button type="button" class="button small danger" data-catalog-delete="${esc(p.id)}" aria-label="删除车型 ${title}">删除车型</button>
        </div>`:''}</td>`:'';
        rows.push(`<tr>${modelCell}<td title="${esc(p.version)}">${esc(p.version)}${p.name_conflict?'<span class="catalog-alert" title="同名记录，请核对来源并区分">同名</span>':''}</td>
          <td><span class="badge ${p.active===false?'neutral':'good'}">${p.active===false?'已停用':'使用中'}</span></td>
          <td title="${esc(source)}">${esc(source)}</td>
          <td><button type="button" class="button small" data-catalog-edit="${esc(p.id)}" aria-label="维护${title} ${esc(p.version)}">维护</button>
          ${isModelPlan(p)?'':`<button type="button" class="button small" data-catalog-bind="${esc(p.id)}" aria-label="关联${esc(p.model)} ${esc(p.version)}的销量来源">关联来源</button>`}</td></tr>`);
      });
    }
    return rows.join('');
  }
  openDialog(`<div id="catalog-manager"><h2>车型设置</h2><div class="catalog-toolbar"><label class="field inline-field">查找<input id="catalog-search" placeholder="品牌、车型或版本"></label><div class="toolbar">${access.canManageModels?button('车型改名','rename-model'):''}${button('新增版本','new-product')}${button('新增车型','new-model','primary')}</div></div>
    <div class="table-scroll catalog-scroll"><table class="detail-table" aria-label="车型与版本"><colgroup><col class="catalog-model"><col class="catalog-version"><col class="catalog-status"><col><col class="catalog-actions"></colgroup><thead><tr><th>品牌 / 车型</th><th>版本</th><th>状态</th><th>销量来源</th><th>维护</th></tr></thead><tbody>${catalogRows('')}</tbody></table></div>
    <div class="dialog-actions">${button('关闭','close-dialog')}</div></div>`);
  $('#catalog-search').oninput=e=>{$('#catalog-manager tbody').innerHTML=catalogRows(e.target.value.trim().toLowerCase());};
}
function catalogPlanRevisions(id){
  return Object.fromEntries(allPlans().filter(plan=>plan.product_id===id).map(plan=>[plan.month,plan.revision||0]));
}
function catalogModelMembers(id){
  if(!access.canManageModels||gridDraft)return [];
  const products=allProducts(),product=products.find(p=>p.id===id);
  if(!product||product.read_only||product.summary_generation)return [];
  return products.filter(p=>!p.read_only&&!p.summary_generation&&modelGroupKey(p)===modelGroupKey(product));
}
function deleteCatalogModel(id){
  const members=catalogModelMembers(id),product=members[0];
  if(!product)return;
  const title=`${product.brand} ${product.model}`;
  const payload={
    request_id:gridUUID(),reason:'删除车型',generation_mode:generationMode(),
    generation_rule_signature:state.generation_view?.rule_signature||'',data_revision:state.data_revision,
    changes:[],catalog_changes:[],entries:[],model_deletions:[members.map(p=>({id:p.id,revision:p.revision}))],
  };
  openDialog(`<form id="delete-catalog-model"><h2>删除车型</h2>
    <p>永久删除 <strong>${esc(title)}</strong> 及全部版本？确认后立即清除该年款的当前 SOP 计划、要货计划和入库实绩。历史快照和操作记录保留。</p>
    <div id="catalog-error" class="inline-error" role="alert" tabindex="-1"></div>
    <label class="field">维护人<input id="catalog-owner" value="${esc(owner)}" ${hasTrustedOperator()?'readonly':''} required maxlength="100"></label>
    <div class="dialog-actions">${button('取消','manage-products')}<button type="submit" class="button danger">确认删除</button></div></form>`);
  const form=$('#delete-catalog-model'),dialog=$('#edit-dialog');
  const blockCancel=e=>e.preventDefault();
  form.onsubmit=async e=>{
    e.preventDefault();
    if(!access.canManageModels||!access.canWrite||gridDraft||form.matches('[aria-busy=true]'))return;
    const input=$('#catalog-owner'),controls=$$('button',dialog);
    payload.owner=input.value.trim();
    if(!payload.owner)return productFormError(new Error('请填写维护人'));
    form.setAttribute('aria-busy','true');
    controls.forEach(control=>control.disabled=true);
    input.disabled=true;
    dialog.addEventListener('cancel',blockCancel);
    try{
      const result=await api('/api/plans/batch-edit',payload);
      if(!result.ok||result.deleted_model_count!==1)throw new Error('无法确认删除结果，请刷新数据核对');
    }catch(err){
      form.removeAttribute('aria-busy');
      controls.forEach(control=>control.disabled=false);
      input.disabled=false;
      applyAccessControls();
      productFormError(err);
      return;
    }finally{dialog.removeEventListener('cancel',blockCancel);}
    await refreshCatalog(payload.owner,`已删除 ${title}`);
  };
}
function retireCatalogModel(id){
  const members=catalogModelMembers(id),product=members[0];
  if(!members.some(p=>p.active!==false))return;
  const changes=members.map(p=>({id:p.id,revision:p.revision||0,active:false,plan_revisions:catalogPlanRevisions(p.id)}));
  const modelGroups=[members.map(p=>p.id)];
  openDialog(`<form id="retire-catalog-model"><h2>停用车型</h2><p>停用 ${esc(product.brand)} ${esc(product.model)} 及全部版本？历史数据将保留。</p><div id="catalog-error" class="inline-error" role="alert" tabindex="-1"></div>
    <label class="field">维护人<input id="catalog-owner" value="${esc(owner)}" ${hasTrustedOperator()?'readonly':''} required maxlength="100"></label>
    <div class="dialog-actions">${button('取消','manage-products')}<button type="submit" class="button primary">确认停用</button></div></form>`);
  $('#retire-catalog-model').onsubmit=async e=>{
    e.preventDefault();const save=$('button[type="submit"]',e.target);save.disabled=true;
    try{await saveCatalog(changes,$('#catalog-owner').value.trim(),modelGroups);}
    catch(err){productFormError(err);save.disabled=false;}
  };
}
function productFormError(err) {
  const el=$('#catalog-error');el.textContent=err.message;el.focus();
}
function bindProductSource(id) {
  const p=allProducts().find(x=>x.id===id);
  if(!p||p.read_only||isModelPlan(p))return;
  const sourceFor=catalogSourceLookup(),used=new Set([...allPlans(),...(state.receipts||[])].map(r=>r.product_id));
  const sameModel=x=>catalogKey(x.brand)===catalogKey(p.brand)&&catalogKey(x.model)===catalogKey(p.model);
  const candidates=allProducts().filter(x=>!x.read_only&&!x.summary_generation&&!isModelPlan(x)&&
    x.source_backed&&x.source_present!==false&&sameModel(x));
  const rows=candidates.map(x=>{
    const own=x.id===p.id;
    const reason=own?'已关联':x.source_reserved||x.source_ids?.some(sid=>sid!==x.id)?'已占用':used.has(x.id)?'已维护':'';
    return `<label class="source-choice"><input type="checkbox" name="source" value="${esc(x.id)}" ${own?'checked':''} ${reason?'disabled':''}>
      <span>${esc(sourceFor(x))}</span>${reason?`<small>${reason}</small>`:''}</label>`;
  });
  openDialog(`<form id="bind-source-form"><h2>关联销量来源</h2>
    <div class="version-fields-heading"><strong>${esc(p.brand)} ${esc(p.model)} · ${esc(p.version)}</strong>
      <label class="checkbox-label"><input type="checkbox" id="bind-all">全选</label></div>
    <div id="catalog-error" class="inline-error" role="alert" tabindex="-1"></div>
    <div id="bind-source" role="group" aria-label="对应的销量版本">${rows.join('')||'<div class="empty">暂无同年款来源版本</div>'}</div>
    <label class="field">维护人<input id="bind-owner" value="${esc(owner)}" ${hasTrustedOperator()?'readonly':''} required maxlength="100"></label>
    <div class="dialog-actions">${button('返回目录','manage-products')}<button type="submit" class="button primary" disabled>确认关联</button></div></form>`);
  const form=$('#bind-source-form'),all=$('#bind-all'),save=$('button[type="submit"]',form);
  const available=$$('input[name="source"]:not(:disabled)',form);
  const chosen=()=>available.filter(x=>x.checked).map(x=>x.value);
  function sync(){
    const count=chosen().length;
    all.disabled=!available.length;
    all.checked=count>0&&count===available.length;
    all.indeterminate=count>0&&!all.checked;
    save.disabled=!count;
    save.textContent=count?`确认关联（${count}）`:'确认关联';
  }
  all.onchange=()=>{for(const box of available)box.checked=all.checked;sync();};
  $('#bind-source').onchange=sync;
  sync();
  form.onsubmit=async e=>{
    e.preventDefault();
    if(save.disabled)return;
    const ids=chosen();
    save.disabled=true;
    all.disabled=true;
    for(const box of available)box.disabled=true;
    try{
      await saveCatalog([{id:p.id,revision:p.revision||0,bind_source_ids:ids}],$('#bind-owner').value.trim());
    }catch(err){
      productFormError(err);
      for(const box of available)box.disabled=false;
      sync();
    }
  };
}
async function saveCatalog(changes,newOwner,modelGroups) {
  if(changes.some(change=>allProducts().find(p=>p.id===change.id)?.read_only))throw new Error('自动汇总的版本行只读，请展开单代际维护成员计划');
  changes=changes.map(change=>{const p=allProducts().find(p=>p.id===change.id);return p&&change.model===p.model?{...change,model:catalogModel(p)}:change;});
  await api('/api/products',{changes,owner:newOwner,...(modelGroups?{model_groups:modelGroups}:{})});
  await refreshCatalog(newOwner,'目录已保存');
}
async function refreshCatalog(newOwner,message){
  owner=newOwner;writeBrowserPreference('sop-owner',owner);
  closeDialog();brand='';model='';query='';
  try {await load();productManager();}
  catch{toast(`${message}，请刷新数据核对，无需重复提交。`,true);return;}
  toast(message);
}
function catalogModel(p) { return p.catalog_model??p.model; }
function catalogVersionFields(optional){
  return `<div class="field full"><div class="version-fields-heading">
    <span>版本名称${optional?'（选填）':''}</span><button class="button small" type="button" id="catalog-add-version">＋ 添加版本</button>
  </div><div id="catalog-versions"></div></div>`;
}
function setupCatalogVersions(){
  const list=$('#catalog-versions');
  function append(value='',after=null){
    const row=document.createElement('div');
    row.className='catalog-version-row';
    row.innerHTML='<input maxlength="200" aria-label="版本名称"><button type="button" class="button small" aria-label="移除版本">×</button>';
    const input=$('input',row);
    input.value=value;
    if(after)after.after(row);else list.append(row);
    $('button',row).onclick=()=>{
      if(list.childElementCount===1){input.value='';input.focus();}
      else row.remove();
    };
    return row;
  }
  append();
  $('#catalog-add-version').onclick=()=>$('input',append()).focus();
  list.onpaste=e=>{
    if(!e.target.matches('input'))return;
    const names=(e.clipboardData?.getData('text/plain')||'').split(/[\r\n\t、，]+/).map(s=>s.trim()).filter(Boolean);
    if(names.length<2)return;
    e.preventDefault();
    if(names.length+list.childElementCount>2001||names.some(name=>name.length>200)){
      productFormError(new Error('一次最多新增 2000 行，每个版本名最多 200 个字符'));
      return;
    }
    let row=e.target.parentElement;
    if(!e.target.value.trim()||e.target.selectionEnd-e.target.selectionStart===e.target.value.length)e.target.value=names.shift();
    for(const name of names)row=append(name,row);
    $('input',row).focus();
  };
}
function catalogNewItems(change,versions,newModel){
  const {brand,model}=change;
  if(!brand||!model)throw new Error('请填写品牌和车型');
  const normalize=value=>value.normalize('NFKC').trim().replace(/\s+/g,' ').toLowerCase();
  const existing=allProducts().filter(p=>normalize(p.brand)===normalize(brand)&&normalize(p.model)===normalize(model));
  if(newModel){
    if(!/20\d{2}款/.test(model))throw new Error('请填写带年款的车型，例如 M5 2027款');
    if(existing.length)throw new Error('该车型年款已存在，请在已有车型下新增版本');
  }
  const names=versions.map(v=>v.trim()).filter(Boolean);
  if(!newModel&&!names.length)throw new Error('请填写版本名称');
  const seen=new Set(existing.map(p=>normalize(p.version)));
  const items=newModel?[{...change,version:modelPlanLabel,plan_level:'model'}]:[];
  for(const name of names){
    const version=name.replace(/^20\d{2}款\s*[·・:\/：-]?\s*/,'').trim();
    if(!version||version===modelPlanLabel)throw new Error('请核对版本名称');
    const key=normalize(version);
    if(seen.has(key))throw new Error(`版本名称重复或已存在：${version}`);
    seen.add(key);
    items.push({...change,version});
  }
  return items;
}
async function createCatalogModel(items,newOwner){
  const entries=items.map(item=>({...item,client_id:'new_'+gridUUID(),plans:[]}));
  const result=await api('/api/plans/batch-edit',{
    request_id:gridUUID(),owner:newOwner,reason:'新增车型',generation_mode:generationMode(),
    generation_rule_signature:state.generation_view?.rule_signature||'',changes:[],catalog_changes:[],entries,
  });
  if(!result.ok||result.created_count!==entries.length)throw new Error('无法确认新增结果，请刷新数据核对');
  const addedBrand=items[0].brand;
  if(!brandIncluded(addedBrand,showWenjie,showShangjie))setOptionalBrandVisibility(addedBrand,true);
  await refreshCatalog(newOwner,'车型已新增');
}
function catalogKey(value){return String(value||'').normalize('NFKC').replace(/\s+/g,'').toLowerCase();}
function lockModelChoices(){
  if(state.lock_models)return state.lock_models;
  const candidates=new Map();
  for(const row of allModelSales()){
    if(row.metric==='locked_orders'&&row.value!=null&&row.brand&&row.model)candidates.set(modelGroupKey(row),row);
  }
  return [...candidates.values()];
}
function setupLockModelChoices(){
  const brandInput=$('#catalog-brand'),modelInput=$('#catalog-model'),list=$('#catalog-models');
  const choices=lockModelChoices().filter(x=>/20\d{2}款/.test(x.model))
    .sort((a,b)=>compareBrands(a.brand,b.brand)||a.model.localeCompare(b.model,'zh-CN',{numeric:true}));
  function update(){
    const key=catalogKey(brandInput.value);
    list.innerHTML=choices.filter(x=>!key||catalogKey(x.brand)===key)
      .map(x=>`<option value="${esc(x.model)}" label="${esc(x.brand)}"></option>`).join('');
  }
  brandInput.oninput=update;
  modelInput.oninput=()=>{
    if(brandInput.value.trim())return;
    const match=choices.filter(x=>catalogKey(x.model)===catalogKey(modelInput.value));
    if(match.length===1){brandInput.value=match[0].brand;update();}
  };
  update();
}
function editProduct(id='',newModel=false) {
  const p=allProducts().find(x=>x.id===id)||{brand:brand||'',model:newModel?'':model||'',version:'',active:true,start_month:state.current_month};
  if(p.read_only)return toast('自动汇总的版本行只读，请展开单代际维护成员计划',true);
  const identityLocked=id&&!access.canManageModels;
  const planRevisions=id&&p.active!==false?catalogPlanRevisions(id):null;
  const lastActive=identityLocked&&p.active!==false&&!allProducts().some(other=>other.id!==p.id&&modelGroupKey(other)===modelGroupKey(p)&&other.active!==false);
  const knownBrands=[...new Set([...brands,...allProducts().map(x=>x.brand)])];
  const title=id?'维护版本':newModel?'新增车型':'新增版本';
  const versionField=id?`<label class="field full">版本名称<input id="catalog-version" value="${esc(p.version)}" ${isModelPlan(p)?'readonly':'required'} maxlength="200"></label>`:catalogVersionFields(newModel);
  const lifecycle=newModel?'':`<label class="field">开始计划月份<input id="catalog-start" type="month" value="${esc(p.start_month&&p.start_month!=='1900-01'?p.start_month:'')}"></label><label class="field">结束计划月份（可留空）<input id="catalog-end" type="month" value="${esc(p.end_month||'')}"></label><label class="field">状态<select id="catalog-active" ${lastActive?'disabled title="停用整个车型需要车型管理员权限"':''}>${opt('active','使用中',p.active===false?'inactive':'active')}${opt('inactive','已停用',p.active===false?'inactive':'active')}</select></label>`;
  const models=[...new Set(allProducts().filter(x=>!x.summary_generation).map(x=>id?catalogModel(x):x.model))];
  openDialog(`<form id="catalog-form"><h2>${title}</h2><div id="catalog-error" class="inline-error" role="alert" tabindex="-1"></div>
    <div class="form-grid">
      <label class="field">品牌<input id="catalog-brand" ${identityLocked?'readonly':''} list="catalog-brands" value="${esc(p.brand)}" required maxlength="100">
        <datalist id="catalog-brands">${knownBrands.map(b=>`<option value="${esc(b)}">`).join('')}</datalist></label>
      <label class="field">${newModel?'车型及年款':'车型'}<input id="catalog-model" ${identityLocked?'readonly':''} list="catalog-models" ${newModel?'placeholder="如 M5 2027款"':''} value="${esc(id?catalogModel(p):p.model)}" required maxlength="100">
        <datalist id="catalog-models">${models.map(m=>`<option value="${esc(m)}">`).join('')}</datalist></label>
      ${versionField}${lifecycle}
      <label class="field">维护人<input id="catalog-owner" value="${esc(owner)}" required maxlength="100"></label>
    </div>${id?`<p class="form-help">销量来源　${esc(catalogSourceLookup()(p))}</p>`:''}
    <div class="dialog-actions">${button('返回目录','manage-products')}<button type="submit" class="button primary">保存</button></div></form>`);
  if(!id)setupCatalogVersions();
  if(newModel)setupLockModelChoices();
  if(!newModel)$('#catalog-active').onchange=()=>{if($('#catalog-active').value==='active'&&p.active===false)$('#catalog-end').value='';};
  $('#catalog-form').onsubmit=async e=>{
    e.preventDefault();
    const save=$('button[type="submit"]',e.target);
    if(save.disabled)return;
    save.disabled=true;
    try{
      const change={brand:$('#catalog-brand').value.trim(),model:$('#catalog-model').value.trim()};
      const newOwner=$('#catalog-owner').value.trim();
      if(!newOwner)throw new Error('请填写维护人');
      if(!newModel){
        change.active=$('#catalog-active').value==='active';
        change.start_month=$('#catalog-start').value||null;
        change.end_month=$('#catalog-end').value||null;
        if(planRevisions&&!change.active)change.plan_revisions=planRevisions;
      }
      if(id){
        await saveCatalog([{...change,id,revision:p.revision||0,version:$('#catalog-version').value.trim()}],newOwner);
      }else{
        let versions=$$('#catalog-versions input').map(input=>input.value);
        const match=newModel&&lockModelChoices().find(x=>catalogKey(x.brand)===catalogKey(change.brand)&&catalogKey(x.model)===catalogKey(change.model));
        if(match){
          change.brand=match.brand;
          change.model=match.model;
          const lockedNames=new Set((match.versions||[]).map(catalogKey));
          versions=versions.filter(name=>!lockedNames.has(catalogKey(name)));
          if(allProducts().some(x=>x.brand===match.brand&&x.model===match.model)){
            if(versions.some(v=>v.trim()))await saveCatalog(catalogNewItems(change,versions,false),newOwner);
            else {
              productManager();
              const search=$('#catalog-search');
              search.value=change.brand+' '+change.model;
              search.oninput({target:search});
            }
            return;
          }
        }
        const items=catalogNewItems(change,versions,newModel);
        if(newModel)await createCatalogModel(items,newOwner);
        else await saveCatalog(items,newOwner);
      }
    }catch(err){productFormError(err);save.disabled=false;}
  };
}
function renameModel() {
  if(!access.canManageModels)return;
  const groups=[...new Set(allProducts().filter(p=>!p.read_only&&!p.summary_generation).map(p=>`${p.brand}\t${p.model}`))];
  if(!groups.length)return editProduct();
  openDialog(`<form id="rename-model-form"><h2>车型及版本统一改名</h2><div id="catalog-error" class="inline-error" role="alert" tabindex="-1"></div><div class="form-grid"><label class="field full">当前车型<select id="rename-from">${groups.map(g=>opt(g,g.replace('\t',' · '),`${brand}\t${model}`)).join('')}</select></label><label class="field">新车型名称<input id="rename-to" required maxlength="100"></label><label class="field">维护人<input id="rename-owner" value="${esc(owner)}" required maxlength="100"></label></div><div class="dialog-actions">${button('返回目录','manage-products')}<button type="submit" class="button primary">保存并更新模板</button></div></form>`);
  const selectedProducts=()=>{const [b,m]=$('#rename-from').value.split('\t');return allProducts().filter(p=>!p.read_only&&!p.summary_generation&&p.brand===b&&p.model===m);};
  const refill=()=>{$('#rename-to').value=catalogModel(selectedProducts()[0]);};
  refill();$('#rename-from').onchange=refill;
  $('#rename-model-form').onsubmit=async e=>{e.preventDefault();const save=$('button[type="submit"]',e.target);save.disabled=true;try{
    const ps=selectedProducts(),newModel=$('#rename-to').value.trim(),unchanged=newModel===catalogModel(ps[0]);
    const changes=ps.map(p=>({id:p.id,revision:p.revision||0,brand:p.brand,model:unchanged?catalogModel(p):newModel,version:p.version,active:p.active!==false}));
    await saveCatalog(changes,$('#rename-owner').value.trim(),[ps.map(p=>p.id)]);
  }catch(err){productFormError(err);save.disabled=false;}};
}
function bulkPlan() {
  if(viewRequestPending)return toast('请等待视图操作完成',true);
  requireWrite();
  if(gridDraft)return;
  clearTimeout(scopeRefreshTimer);
  const rows=new Map(),modelRows=new Map();
  const visible=products().filter(p=>!rowHidden('brand',p.brand)&&!rowHidden('model',modelGroupKey(p)));
  const chosen=[...visible,...childProducts(visible)].filter(p=>!p.read_only);
  const selectedKeys=new Set(chosen.map(modelGroupKey));
  const ps=allProducts().filter(p=>!p.read_only&&selectedKeys.has(modelGroupKey(p)));
  for(const p of ps){const group=modelGroupKey(p),baselines=Object.fromEntries(allPlans().filter(r=>r.product_id===p.id).map(r=>[r.month,{...r}]));rows.set(p.id,{id:p.id,group,original:{...p},isModel:isModelPlan(p),brand:p.brand,model:catalogModel(p),version:p.version,parent_generation:p.parent_generation,baselines,values:{},isNew:false});if(isModelPlan(p))modelRows.set(group,p.id);}
  for(const p of ps){const group=modelGroupKey(p);if(modelRows.has(group))continue;const id='model_'+gridUUID();modelRows.set(group,id);rows.set(id,{id,group,isNew:true,isModel:true,virtual:true,brand:p.brand,model:p.model,parent_generation:p.parent_generation,version:modelPlanLabel,baselines:{},values:{}});}
  const committee=Array.isArray(state.committee?.plan_months)?{
    level:0,meeting_no:1,period:state.committee.current_period,meeting_date:state.now?.slice(0,10)||'',scope:'',start_month:'',end_month:'',
    brands:[],model_keys:[],base_revision:state.committee.base_revision,
  }:null;
  gridDraft={rows,modelRows,owner,reason:'网页维护',mode:generationMode(),signature:state.generation_view?.rule_signature||'',saving:false,uncertain:false,request:null,error:'',historicalReceiptCorrection:false,committee};
  gridRender();$('#grid-owner')?.focus();
}

function editorOptions(id,ps=products()) {return ps.filter(p=>!p.read_only).map(p=>opt(p.id,`${p.brand} · ${p.model} · ${p.version}`,id)).join('');}
async function editInGrid(id,month=state.current_month){
  requireWrite();
  if(viewRequestPending)return toast('请等待视图操作完成',true);
  if(month<state.current_month)return toast('已过去月份的计划量只读',true);
  const product=allProducts().find(p=>p.id===id);
  if(!product||!canEditProduct(product,month))return toast('此行当前不可维护，请核对代际和月份',true);
  if($('#edit-dialog')?.open)closeDialog();
  page='planning';
  const parent=product.parent_generation&&state.products.find(p=>p.summary_generation===product.parent_generation);
  const root=parent||product;
  if(!products().some(p=>p.id===root.id)){brand=root.brand;model=root.model;query='';}
  if(!months().includes(month)){range='annual';planYear=month.slice(0,4);}
  if(parent)rowExpansion.set(modelGroupKey(parent),true);
  rowExpansion.set(modelGroupKey(product),true);
  await renderPage();bulkPlan();
  $(`[data-grid-id="${id}"][data-grid-month="${month}"]`)?.focus();
}
function editPlan(id,month=target) {
  if(month<state.current_month)return toast('已过去月份的计划量只读',true);
  if(!isPlanMonthOpen(month))return toast('此月份不在已开放计划范围内',true);
  const p=allProducts().find(p=>p.id===id); if(!p) return toast('请先选择一个版本',true);
  if(p.read_only)return toast('自动汇总的版本行只读，请展开单代际维护成员计划',true);
  if(!canEditProduct(p,month))return toast('此版本在该月不适用或已停用，已有计划仍保留',true);
  const record=planIndex.get(key(id,month))||{};
  openDialog(`<form id="plan-form"><h2>维护月度计划</h2><div class="form-grid"><label class="field full">版本<select id="edit-product">${editorOptions(id,allProducts().filter(x=>x.brand===p.brand&&canEditProduct(x,month)))}</select></label><label class="field full">目标月份<select id="edit-month">${planMonths().filter(m=>canEditProduct(p,m)).map(m=>opt(m,shortMonth(m),month)).join('')}</select></label><label class="field">计划代表预测销量（辆）<input id="edit-forecast" type="number" min="0" step="1" placeholder="待维护" value="${record.forecast??''}"></label><label class="field">SOP计划量（辆）<input id="edit-sop" type="number" min="0" step="1" placeholder="待维护" value="${record.sop??''}"></label><label class="field">维护人<input id="edit-owner" value="${esc(owner)}" required maxlength="60" placeholder="请输入姓名"></label><label class="field">调整原因<select id="edit-reason">${['首次维护','需求变化','供应变化','库存调整','产品变化','入库节奏变化','其他'].map(s=>opt(s,s,record.reason||'首次维护')).join('')}</select></label><label class="field full">调整说明<textarea id="edit-notes" rows="3" maxlength="1000" placeholder="简要记录判断依据">${esc(record.notes||'')}</textarea></label></div><div class="inline-error" id="form-error" role="alert"></div><div class="dialog-actions">${button('取消','close-dialog') }<button type="submit" class="button primary">保存计划</button></div></form>`);
  const reloadFields=()=>{
    const r=planIndex.get(key($('#edit-product').value,$('#edit-month').value))||{};
    $('#edit-forecast').value=r.forecast??'';$('#edit-sop').value=r.sop??'';$('#edit-notes').value=r.notes||'';$('#edit-reason').value=r.reason||'首次维护';
  };
  $('#edit-product').onchange=()=>{
    const chosen=allProducts().find(x=>x.id===$('#edit-product').value),current=$('#edit-month').value;
    $('#edit-month').innerHTML=planMonths().filter(m=>canEditProduct(chosen,m)).map(m=>opt(m,shortMonth(m),current)).join('');
    reloadFields();
  };
  $('#edit-month').onchange=()=>{
    const id=$('#edit-product').value,m=$('#edit-month').value;
    $('#edit-product').innerHTML=editorOptions(id,allProducts().filter(x=>x.brand===p.brand&&canEditProduct(x,m)));
    reloadFields();
  };
  $('#plan-form').onsubmit=async e=>{
    e.preventDefault();const save=$('button[type="submit"]',e.target);save.disabled=true;
    try {const pid=$('#edit-product').value,m=$('#edit-month').value,r=planIndex.get(key(pid,m));const newOwner=$('#edit-owner').value.trim();
      const parse=id=>$(id).value===''?null:Number($(id).value);
      await api('/api/plans',{changes:[{product_id:pid,month:m,forecast:parse('#edit-forecast'),sop:parse('#edit-sop'),revision:r?.revision||0}],owner:newOwner,reason:$('#edit-reason').value,notes:$('#edit-notes').value});
      owner=newOwner;writeBrowserPreference('sop-owner',owner);closeDialog();await load();toast('计划已保存，修改记录已留存');
    } catch(err) {$('#form-error').textContent=err.message;save.disabled=false;}
  };
}
async function showDetail(id) {
  const p=allProducts().find(p=>p.id===id); selected=id;
  if(p?.read_only)return openDialog(`<h2>${esc(p.model)} · ${esc(p.version)}</h2><span class="badge neutral">汇总 · 只读</span><div class="dialog-actions">${button('关闭','close-dialog')}</div>`);
  const history=await api(`/api/history?entity=plan&product_id=${encodeURIComponent(id)}&month=${target}`);
  const relevant=allProducts().filter(x=>modelGroupKey(x)===modelGroupKey(p)),lm=shift(state.current_month,-1);
  const versionSalesTotal=sumSales(relevant,lm,salesIndex,false),planTotal=sumPlan(relevant,target,'sop');
  openDialog(`<h2>${esc(p.model)} · ${esc(p.version)}</h2><p class="subtitle">${esc(p.brand)} · 关注月份 ${shortMonth(target)}</p><h3>版本结构对照</h3><div class="table-scroll"><table class="detail-table"><thead><tr><th>版本</th><th>${lm}版本锁单占比</th><th>${target}计划占比</th></tr></thead><tbody>${relevant.map(v=>{const a=sumSales([v],lm).value,b=sumPlan([v],target,'sop').value;return `<tr><td>${esc(v.version)}</td><td>${a!=null&&versionSalesTotal.value>0&&versionSalesTotal.known===versionSalesTotal.total?pct(a/versionSalesTotal.value*100):'—'}</td><td>${b!=null&&planTotal.value>0&&planTotal.known===planTotal.total?pct(b/planTotal.value*100):'待维护齐全'}</td></tr>`}).join('')}</tbody></table></div><h3>同月修订记录</h3>${history.items.length?`<div class="activity">${history.items.map(h=>`<article><strong>${esc(h.owner||h.after?.owner||'维护人')}</strong><span>${dateText(h.recorded_at||h.updated_at||h.created_at||h.at)}</span><p>${esc(h.reason||h.after?.reason||'计划更新')} · ${esc(h.notes||h.after?.notes||'')}</p><p class="muted">计划代表预测销量 ${fmt(h.forecast_before??h.before?.forecast)} → ${fmt(h.forecast_after??h.after?.forecast??h.forecast)} ｜ SOP ${fmt(h.sop_before??h.before?.sop)} → ${fmt(h.sop_after??h.after?.sop??h.sop)}</p></article>`).join('')}</div>`:'<div class="empty-state compact">这个版本的目标月份尚无修订记录。</div>'}<div class="dialog-actions">${button('关闭','close-dialog')}${button('维护此版本','detail-edit','primary',`data-product="${id}"`)}</div>`);
}
function exportCSV(name,header,rows) {
  const quote=v=>{let s=String(v??''); if(/^\s*[=+@\-]/.test(s)&&!/^\-?\d+(\.\d+)?$/.test(s))s="'"+s;return '"'+s.replace(/"/g,'""')+'"';};
  const blob=new Blob(['\uFEFF'+[header,...rows].map(r=>r.map(quote).join(',')).join('\r\n')],{type:'text/csv;charset=utf-8'});
  const a=document.createElement('a');a.href=URL.createObjectURL(blob);a.download=name;a.click();setTimeout(()=>URL.revokeObjectURL(a.href),5000);
}
async function editReceipts(month,receiptBrand,receiptModel) {
  requireWrite();
  if(entryEditing||page!=='matching')return;
  const initialKind=(month || matchMetric==='actuals')?'receipt':'committee';
  month ||= defaultReceiptMonth();
  const request=++activeRequest;
  const {openReceiptEditor}=await import('./receipt-editor.mjs?v=level3-brand-1');
  if(request!==activeRequest||page!=='matching'||!access.canWrite)return;
  const catalog=new Map();
  for(const p of allProducts()){
    if(p.read_only)continue;
    const key=modelGroupKey(p);
    if(!catalog.has(key))catalog.set(key,{key,value:key,brand:p.brand,model:p.model,
      parent_generation:p.parent_generation,parent:p.parent_generation,summary:!!p.summary_generation});
  }
  const scopeModels=[...catalog.values()].sort((a,b)=>compareBrands(a.brand,b.brand)||a.model.localeCompare(b.model,'zh-CN',{numeric:true}));
  const models=scopeModels.filter(p=>(!brand || p.brand===brand) && (!model || p.model===model));
  if(!models.length)return toast('没有可维护的车型',true);
  const targets=models.filter(p=>p.brand===receiptBrand && p.model===receiptModel);
  if(receiptModel&&!targets.length)return toast('该车型为只读汇总，请按单代际维护',true);
  const context={base_revision:state.committee?.base_revision,generation_signature:state.generation_view?.signature};
  const exit=()=>{entryEditing=false;clearPageTools();syncSubNav();};
  if($('#edit-dialog').open) {
    closeDialog();
    $('#dialog-content').replaceChildren();
  }
  clearPageTools();
  $('#scope-filters').hidden=true;
  $('#app').innerHTML=pageHeading('matching')+'<div id="receipt-entry"></div>';
  document.scrollingElement.scrollTo(0,0);
  entryEditing=true;
  syncSubNav();
  openReceiptEditor({host:$('#receipt-entry'),actions:$('#primary-actions'),models,initial:targets.length===1?targets[0]:null,
    records:state.receipt_actuals||[],month,yearMonths,shift,today:state.now.slice(0,10),
    kind:initialKind,icon:planToolIcon,api,committeeBatchTitle,committeeBatchKey,committeeLevelLabel,committeeSelectionControls,canCorrectRecord,
    scopeModels,modelAliases:state.committee?.model_aliases,initialScope:model?'models':brand?'brands':'all',
    owner:access.user||owner,identified:hasTrustedOperator(),esc,opt,requestId:gridUUID,canWrite:()=>access.canWrite,
    cancel:()=>{exit();matchingPage();},
    save:async body=>{
      requireWrite();
      const saved=body.kind==='committee'?await api('/api/history-entries',{...body,...context}):await api('/api/receipts',body);
      if(body.kind==='committee')rememberCommitteeEntry(saved,body.changes);
      if(!hasTrustedOperator()){
        owner=body.owner;
        writeBrowserPreference('sop-owner',owner);
      }
      exit();
      const label=body.kind==='committee'?'计委决策':'入库实绩';
      const detail=saved.corrected_count?`，其中更正 ${saved.corrected_count} 条`:saved.decision_id?` #${saved.decision_id}`:'';
      const warning=saved.identity_skipped?`，因车型标识变化，有 ${saved.identity_skipped} 项未同步到 SOP 计划`:'';
      try{await load();toast(`已保存 ${body.changes.length} 条${label}${detail}${warning}`,!!warning);}
      catch(err){await matchingPage();toast('已保存，刷新失败。'+err.message,true);}
    }});
}
let reconcilePage;
async function renderReconcilePage(showResults) {
  if (!reconcilePage) {
    const {createReconcilePage} = await import('./reconcile.mjs?v=committee-fallback-1');
    reconcilePage ||= createReconcilePage({
      host: $('#app'), tools: $('#page-tools'), api, serviceFetch, openDialog, closeDialog, toast, esc, fmt, dateText,
      isActive: () => page === 'reconcile', getOwner: () => access.user || owner, canWrite: () => access.canWrite,
      isOwnerLocked: hasTrustedOperator,
      rememberOwner: value => {
        if (hasTrustedOperator() || !value) return;
        owner = value;
        writeBrowserPreference('sop-owner',owner);
      },
      syncRevisions: syncViewRevisions,
    });
  }
  if (page === 'reconcile') await reconcilePage.load({showResults});
}

async function renderPage({showResults = false} = {}) {
  if ($('#page-title').textContent !== titles[page]) clearPageTools();
  $('#page-title').textContent=titles[page];
  const activeNav = topNavPage(page);
  $$('.top-nav [data-page]').forEach(b=>{b.classList.toggle('active',b.dataset.page===activeNav);b.setAttribute('aria-current',b.dataset.page===activeNav?'page':'false');});
  syncSubNav();
  if(!['planning','matching'].includes(page)||!state||generationViewError)syncProductScope();
  if (!state) return; // The selected tab will render when the initial state arrives.
  if(page==='operation-log')return operationLogPage();
  if(page==='reconcile')return renderReconcilePage(showResults);
  if(page==='adjustments')return adjustmentsPage();
  if(generationViewError&&page!=='history')return showGenerationError(generationViewError);
  if(page==='planning')planning();else if(page==='option-split')await optionPage();else if(page==='history')await historyPage();else if(page==='matching')await matchingPage();
}
async function handleAction(action,el) {
  if(writeActions.has(action))requireWrite();
  if(['weekly-open','weekly-keep','weekly-edit'].includes(action))return maintainWeek(action,el);
  if(action==='correct-record')return openCorrection(el);
  if(action==='committee-backfill')return openOperationTag(el.dataset.event);
  if(action==='edit-meeting-date')return editMeetingDate();
  if(action==='grid-save')return saveGrid();
  if(action==='grid-cancel'){
    if(!gridDraft||gridDraft.saving)return;
    if(!gridDraft.uncertain){gridDraft=null;planning();return;}
    if(!window.confirm('保存结果尚未确认，已提交的修改不会撤销。放弃本地草稿并重新读取计划？'))return;
    const draft=gridDraft;
    draft.saving=true;gridRender();
    try{
      const fresh=await api('/api/state');
      if(!Array.isArray(fresh?.products))throw new Error('未能读取车型数据');
      gridDraft=null;
      await applyState(fresh);
    }catch(error){
      if(gridDraft===draft){
        draft.saving=false;draft.error='未能核对保存结果，草稿已保留。'+error.message;gridRender();
      }else showGenerationError(error.message,'connection');
    }
    return;
  }
  if(action==='view-save')return saveTableView();
  if(action==='view-delete')return deleteTableView();
  if(action==='view-import-local')return importLegacyTableViews();
  if(action==='view-retry')return retryTableViews();
  if(action==='rows-restore'){hiddenRows={};refreshHiddenRows();return;}
  if(action==='retry-option-mix'||action==='reset-option-basis'){
    if(action==='reset-option-basis')optionBasis='near28';
    optionRequestId++;optionMix=null;optionMixError='';return optionPage();
  }

  if(action==='close-dialog')return closeDialog();
  if(action==='meeting-minutes')return openMeetingMinutes({source:'planning'});
  if(action==='manage-products')return productManager();
  if(action==='new-model')return editProduct('',true);
  if(action==='new-product')return editProduct();
  if(action==='rename-model')return renameModel();
  if(action==='edit-first')return bulkPlan();
  if(action==='bulk-plan'){if($('#edit-dialog').open)closeDialog();return bulkPlan();}
  if(Object.hasOwn(expansionActions,action))return togglePlanExpansion(action);
  if(action==='toggle-committee'){
    const level=Number(el.dataset.committeeLevel);
    if(![1,2,3].includes(level))return;
    const scope=el.dataset.committeeScope;
    const i=level-1;
    if(scope==='brand')brandCommitteeLevels[i]=!brandCommitteeLevels[i];
    else if(scope==='model')showCommitteeLevels[i]=!showCommitteeLevels[i];
    else if(scope==='version'){
      versionCommitteeLevels[i]=!versionCommitteeLevels[i];
      if(versionCommitteeLevels[i])setPlanExpansion('versions',true);
    }else{
      const next=!showCommitteeLevels[i];
      showCommitteeLevels[i]=next;
      brandCommitteeLevels[i]=next;
      versionCommitteeLevels[i]=next;
    }
    writeBrowserPreference(brandLevelsKey,JSON.stringify(brandCommitteeLevels));
    writeBrowserPreference(versionLevelsKey,JSON.stringify(versionCommitteeLevels));
    writeBrowserPreference(committeeLevelsPreferenceKey,JSON.stringify(showCommitteeLevels));
    gridRender();
    $(scope?`[data-committee-scope="${scope}"][data-committee-level="${level}"]`:`[data-committee-level="${level}"]`)?.focus({preventScroll:true});
    return;
  }
  const brandToggle=/^toggle-brand-(locks|demand|stock)$/.exec(action);
  if(brandToggle){
    const key=brandToggle[1];
    brandDisplay[key]=!brandDisplay[key];
    writeBrowserPreference(brandMetricKey,JSON.stringify(brandDisplay));
    gridRender();
    $(`[data-action="${action}"]`)?.focus({preventScroll:true});
    return;
  }
  const metricToggle=/^toggle-(version-)?(locks|demand|stock)$/.exec(action);
  if(metricToggle){
    const key=metricToggle[2],versions=metricToggle[1]==='version-';
    if(versions){
      versionDisplay[key]=!versionDisplay[key];
      if(versionDisplay[key])setPlanExpansion('versions',true);
      writeBrowserPreference(versionMetricKey,JSON.stringify(versionDisplay));
    }else{
      const current={locks:showLocks,demand:showDemand,stock:showStock};
      const preferences={locks:lockPreferenceKey,demand:demandPreferenceKey,stock:stockPreferenceKey};
      current[key]=!current[key];
      ({locks:showLocks,demand:showDemand,stock:showStock}=current);
      writeBrowserPreference(preferences[key],String(current[key]));
      writeBrowserPreference(versionMetricKey,JSON.stringify(versionDisplay));
    }
    gridRender();
    $(`[data-action="${action}"]`)?.focus({preventScroll:true});
    return;
  }
  if(action==='export-plan')return exportPlans();
  if(action==='toggle-wenjie'||action==='toggle-shangjie'){
    const left=$('.plan-card .table-scroll')?.scrollLeft||0;
    if(action==='toggle-wenjie')setOptionalBrandVisibility('问界',!showWenjie);
    else setOptionalBrandVisibility('尚界',!showShangjie);
    planning();
    $('.plan-card .table-scroll').scrollLeft=left;
    $(`[data-action="${action}"]`).focus({preventScroll:true});return;
  }
  if(action==='plan-template'||action==='import-plan'){
    if(!gridDraft||gridLocked())return;
    if(action==='plan-template'){
      el.disabled=true;
      try{await downloadPlanExport(maintenanceExportOptions());}
      finally{if(el.isConnected)el.disabled=gridLocked();}
      return;
    }
    if(gridDraftStats().total||gridDraft.committee?.level)return toast('请先保存或取消当前修改，再导入',true);
    return importPlans();
  }
  if(action==='detail-edit'){closeDialog();return editInGrid(el.dataset.product);}
  if(action==='edit-receipts')return editReceipts(el.dataset.month,el.dataset.brand,el.dataset.model);
  if(action==='refresh-backups')return historyPage();
  if(action==='create-snapshot')return openSnapshotForm();
  if(action==='compare-snapshots')return compareSnapshots();
  if(action==='export-snapshot') {
    const s=currentSnapshot.snapshot,originalText=el.textContent;el.disabled=true;el.textContent='正在准备Excel…';
    try {
      const response=await serviceFetch(`/api/snapshots/${encodeURIComponent(s.id)}/excel`);
      if(!response.ok){const failure=await response.json();throw new Error(failure.error||'Excel备份尚未生成，请稍后重试');}
      const blob=await response.blob(),url=URL.createObjectURL(blob),link=document.createElement('a');
      link.href=url;link.download=`SOP快照_${s.business_date}_${s.id}.xlsx`;document.body.append(link);link.click();link.remove();setTimeout(()=>URL.revokeObjectURL(url),10000);
      await historyPage();toast('Excel备份已准备好');
    }finally{el.disabled=false;el.textContent=originalText;}
    return;
  }
}
const dashboardFrame=globalThis.window?.frameElement;
let statusPoll=null;
function canPollDataStatus(){
  if(!state||document.hidden||dashboardFrame?.hidden||generationSwitchPending||gridDraft||entryEditing)return false;
  if(page==='reconcile'&&$('#app [data-rec-select]:checked'))return false;
  if(!$('#edit-dialog').open)return true;
  const reminder=activeWeeklyReminder();
  return !!reminder&&reminder.getAttribute('aria-busy')!=='true';
}
function sharedDataChanged(sync) {
  const before=state.view_revisions,after=sync.view_revisions;
  if(sync.now&&state.now&&sync.now.slice(0,10)!==state.now.slice(0,10))return true;
  if(!before||!after)return false;
  if(page==='history'&&(sync.snapshot_backup?.last_export_at||'')!==(state.snapshot_backup?.last_export_at||''))return true;
  return before.sales!==after.sales ||
    (page==='history'&&before.snapshots!==after.snapshots) ||
    (page==='reconcile'&&(before.reconcile!==after.reconcile||before.snapshots!==after.snapshots));
}
async function syncViewRevisions() {
  if(!state)return;
  try{
    const sync=await api('/api/status');
    if(sync.view_revisions)state.view_revisions=sync.view_revisions;
    if(sync.snapshot_backup)state.snapshot_backup=sync.snapshot_backup;
    if(sync.weekly_maintenance)state.weekly_maintenance=sync.weekly_maintenance;
    if(sync.data_revision!==undefined)state.data_revision=sync.data_revision;
    if(sync.demand_revision!==undefined)state.demand_revision=sync.demand_revision;
  }catch{/* The next periodic poll retries. */}
}
async function pollDataStatus({beforeRender=false}={}) {
  if(statusPoll?.page===page||!canPollDataStatus())return;
  if(page==='operation-log')return pollOperationLog();
  const poll=statusPoll={page};
  const stillCurrent=()=>statusPoll===poll&&poll.page===page&&canPollDataStatus();
  try {
    const sync=await api('/api/status');
    if(!stillCurrent())return;
    const view=sync.generation_view;
    if(view?.error) {
      state.generation_view=view;
      showGenerationError(view.error,'rules');
      return;
    }
    const reload=generationViewError||generationStatusChanged(view)||sharedDataChanged(sync)||
      sync.plan_metrics_revision!==state.plan_metrics_revision||sync.demand_revision!==state.demand_revision||sync.data_revision!==state.data_revision||
      JSON.stringify(sync.source_refresh||{})!==JSON.stringify(state.source_refresh||{});
    if(beforeRender){
      if(reload)await load(false,stillCurrent);
      else if(sync.weekly_maintenance)state.weekly_maintenance=sync.weekly_maintenance;
      return;
    }
    if(!reload&&sync.weekly_maintenance&&JSON.stringify(sync.weekly_maintenance)!==JSON.stringify(state.weekly_maintenance)){
      state.weekly_maintenance=sync.weekly_maintenance;
      if(page==='planning'){
        const pane=$('.plan-card .table-scroll'),left=pane?.scrollLeft||0,top=pane?.scrollTop||0;
        planning();
        const next=$('.plan-card .table-scroll');if(next){next.scrollLeft=left;next.scrollTop=top;}
      }
    }
    if(reload) {
      const scrolls=$$('.table-scroll').map(el=>({left:el.scrollLeft,top:el.scrollTop}));
      await load(true,stillCurrent);
      if(stillCurrent())$$('.table-scroll').forEach((el,i)=>{if(scrolls[i]){el.scrollLeft=scrolls[i].left;el.scrollTop=scrolls[i].top;}});
    } else if (page === 'planning' && sync.weekly_maintenance) syncWeeklyReminder(sync.now??state.now);
    else if (page === 'reconcile') await reconcilePage?.pollDraft(stillCurrent);
  } catch { /* Manual refresh reports connection errors; the next poll retries. */ }
  finally { if(statusPoll===poll)statusPoll=null; }
}
document.addEventListener('click',async e=>{
  const el=e.target.closest('button');if(!el)return;
  try {
    if(el.hasAttribute('data-close'))return closeDialog();
    if(el.dataset.optionFold){const scroll=$('.option-sheet .table-scroll'),left=scroll?.scrollLeft||0,top=scroll?.scrollTop||0,id=el.dataset.optionFold;if(optionCollapsed.has(id))optionCollapsed.delete(id);else optionCollapsed.add(id);optionPageRender();const next=$('.option-sheet .table-scroll');if(next){next.scrollLeft=left;next.scrollTop=top;}$(`[data-option-fold="${CSS.escape(id)}"]`)?.focus({preventScroll:true});return;}
    if(el.dataset.optionExpand){const scroll=$('.option-sheet .table-scroll'),left=scroll?.scrollLeft||0,top=scroll?.scrollTop||0,id=el.dataset.optionExpand;if(optionExpanded.has(id))optionExpanded.delete(id);else optionExpanded.add(id);optionPageRender();const next=$('.option-sheet .table-scroll');if(next){next.scrollLeft=left;next.scrollTop=top;}$(`[data-option-expand="${CSS.escape(id)}"]`)?.focus({preventScroll:true});return;}
    if(el.dataset.expand){if(!gridLocked())toggleModel(el.dataset.expand);return;}
    if(el.dataset.selectModel){
      if(gridDraft)return;
      const focus=el.dataset.selectGeneration
        ? {brand:el.dataset.selectBrand||'',model:el.dataset.selectModel,generation:el.dataset.selectGeneration,label:el.dataset.selectMemberLabel||el.dataset.selectModel}
        : null;
      trendFocusOverride=focus;
      await applyScopeChoice({brand:el.dataset.selectBrand||'',model:el.dataset.selectModel,keepTrendFocus:true});
      $('.model-reports')?.scrollIntoView({behavior:'smooth',block:'nearest'});
      return;
    }
    if (el.hasAttribute('popovertarget')) return;
    const canChangeDisplay=Object.hasOwn(expansionActions,el.dataset.action);
    if(gridDraft&&!canChangeDisplay&&!(el.closest('#edit-dialog')&&!el.dataset.action)&&!['grid-save','grid-cancel','plan-template','import-plan','close-dialog','meeting-minutes'].includes(el.dataset.action)){toast('请先保存或取消表内修改，再进行其他操作',true);return;}
    if(gridLocked()&&canChangeDisplay)return;
    if(el.dataset.hideLevel){hideRow(el.dataset.hideLevel,el.dataset.hideId,el.dataset.hideLabel);return;}
    if(el.dataset.restoreRow){delete hiddenRows[el.dataset.restoreRow];refreshHiddenRows();return;}
    if(el.dataset.catalogBind){requireWrite();bindProductSource(el.dataset.catalogBind);return;}
    if(el.dataset.catalogDelete){requireWrite();deleteCatalogModel(el.dataset.catalogDelete);return;}
    if(el.dataset.catalogRetire){requireWrite();retireCatalogModel(el.dataset.catalogRetire);return;}
    if(el.dataset.catalogEdit){requireWrite();editProduct(el.dataset.catalogEdit);return;}
    if(el.dataset.page){
      if(entryEditing)return toast('请先保存或取消数据补录',true);
      const previousPage=page;
      page=el.dataset.page;
      if(page!==previousPage)document.scrollingElement?.scrollTo(0,0);
      if(!el.closest('.top-nav, .sub-nav'))($('.sub-nav:not([hidden]) [data-page="'+page+'"]')||$('.top-nav [data-page="'+topNavPage(page)+'"]'))?.focus();
      clearTimeout(scopeRefreshTimer);
      if(productScopeControl)productScopeControl.close();
      if(page==='planning'&&previousPage!=='planning'&&!brandIncluded(brand,showWenjie,showShangjie))setOptionalBrandVisibility(brand,true);
      if(page==='option-split'){optionRequestId++;optionMix=null;optionMixError='';optionSearch='';}
      // These tabs combine shared plan/receipt indexes with a fresh tab-specific response.
      if(previousPage!==page&&['option-split','matching','history','planning'].includes(page)){
        await pollDataStatus({beforeRender:true});
        if(page!==el.dataset.page)return;
      }
      await renderPage({showResults:page==='reconcile'});
      if(page==='planning'&&previousPage!=='planning')void pollDataStatus();
      return;
    }
    if(el.dataset.range){range=el.dataset.range;planning();return;}
    if(el.dataset.edit){requireWrite();await editInGrid(el.dataset.edit,el.dataset.month);return;}
    if(el.dataset.detail){await showDetail(el.dataset.detail);return;}
    if(el.dataset.snapshot||el.dataset.committeeDecision||el.dataset.committeeBatch){
      const request=++activeRequest,decision=el.dataset.committeeDecision||el.dataset.committeeBatch;
      const detail=await api(decision?`/api/committee-decisions/${encodeURIComponent(decision)}`:
        `/api/snapshots/${encodeURIComponent(el.dataset.snapshot)}?view=plans`);
      if(page!=='history'||request!==activeRequest)return;
      currentSnapshot=decision?null:detail;
      $$('[data-snapshot]').forEach(button=>button.classList.toggle('active',button===el));
      if(decision)renderCommitteeDecision(detail,Boolean(el.dataset.committeeDecision));
      else{
        currentCommitteeDecision=null;
        $$('.committee-batch .active').forEach(button=>{
          button.classList.remove('active');
          button.setAttribute('aria-pressed','false');
        });
        renderSnapshot(detail);
      }
      return;
    }
    if(el.dataset.matchDecision||el.dataset.operationDecision){
      const originPage=el.dataset.operationDecision?'operation-log':'matching';
      const request=++activeRequest;
      const detail=await api(`/api/committee-decisions/${encodeURIComponent(el.dataset.matchDecision||el.dataset.operationDecision)}`);
      if(page!==originPage||request!==activeRequest)return;
      closeDialog();
      currentCommitteeDecision=detail;currentSnapshot=null;page='history';
      await pollDataStatus({beforeRender:true});
      await renderPage();return;
    }
    if(el.dataset.action)await handleAction(el.dataset.action,el);
  }catch(err){toast(err.message,true);}
});
document.addEventListener('change',async e=>{
  try {
    const control=e.target,decision=gridDraft?.committee;
    if(control.matches?.('#plan-options .view-choice input[data-action]')){
      if(!gridLocked())await handleAction(control.dataset.action,control);
      return;
    }
    if(gridDraft&&control.id==='grid-historical-receipt-correction'){
      if(gridLocked())return;
      gridDraft.historicalReceiptCorrection=control.checked;
      gridDraft.request=null;
      gridDraft.error='';
      gridRender();
      $('#grid-historical-receipt-correction')?.focus({preventScroll:true});
      return;
    }
    if(decision&&!gridLocked()&&['grid-committee-level','grid-committee-period','grid-meeting-no','grid-meeting-date','grid-committee-scope','grid-committee-start','grid-committee-end'].includes(control.id)){
      if(control.id==='grid-committee-level'){
        decision.level=Number(control.value);
        decision.meeting_no=1;
        decision.start_month='';
        decision.end_month='';
        normalizeCommitteeDraft(decision);
      }
      if(control.id==='grid-committee-period')decision.period=control.value;
      if(control.id==='grid-meeting-no')decision.meeting_no=control.value===''?'':Number(control.value);
      if(control.id==='grid-meeting-date')decision.meeting_date=control.value;
      if(control.id==='grid-committee-scope')decision.scope=control.value;
      if(control.id==='grid-committee-start'){
        decision.start_month=control.value;
        if(!decision.start_month||decision.end_month<decision.start_month)decision.end_month='';
      }
      if(control.id==='grid-committee-end')decision.end_month=control.value;
      gridDraft.request=null;
      if(!['grid-committee-period','grid-meeting-no','grid-meeting-date','grid-committee-end'].includes(control.id)){
        gridRender();
        $(`#${control.id}`)?.focus({preventScroll:true});
      }
      return;
    }
    if(decision&&!gridLocked()&&control.hasAttribute?.('data-committee-selection')){
      const field=decision.scope==='brands'?'brands':'model_keys';
      decision[field]=$$('[data-committee-selection]:checked').map(input=>input.value);
      syncCommitteeModelBrandLock(document,decision);
      $('#grid-committee-count').textContent=String(decision[field].length);
      gridDraft.request=null;
      return;
    }
    if(control.dataset.gridId)return;
    if(['grid-owner','grid-reason'].includes(control.id))return;
    if(gridDraft){toast('请先保存或取消表内修改',true);gridRender();return;}
    if(e.target.id==='saved-table-view'){await applyTableView(e.target.value);return;}
    if(e.target.id==='restore-hidden-row'){if(e.target.value){delete hiddenRows[e.target.value];refreshHiddenRows();}return;}
    if(e.target.id==='generation-filter'){await changeGenerationMode(e.target.value,e.target);return;}
    if(e.target.id==='option-range'){optionRange=e.target.value==='annual'?'annual':'rolling';optionPageRender();return;}
    const periodGrain=e.target.dataset.optionPeriod;
    if(e.target.id==='option-basis'||periodGrain){
      if(periodGrain){
        const start=$(`#option-${periodGrain}-start`).value,end=$(`#option-${periodGrain}-end`).value;
        optionBasis=end>start?`${periodGrain}:${start}..${end}`:`${periodGrain}:${start}`;
      }else optionBasis=e.target.value;
      optionMix=null;optionMixError='';await optionPage();return;
    }
    if(e.target.id==='option-year'){optionYear=e.target.value;optionPageRender();return;}
    if(e.target.id==='option-dimension'){optionDimension=e.target.value;optionPageRender();return;}
    if(e.target.id==='option-only-errors'){optionOnlyErrors=e.target.checked;optionPageRender();return;}
    if(e.target.id==='range-filter'){
      range=control.value==='rolling'?'rolling':'annual';
      if(range==='annual')selectPlanYear(control.value);
      planning();
      return;
    }
    if(e.target.id==='brand-filter'){await applyScopeChoice({brand:e.target.value,model:''});return;}
    if(e.target.id==='history-range'){historyRange=e.target.value;planning();}
    if(e.target.id==='metric-filter'){metric=e.target.value;planning();}
  }catch(err){toast(err.message,true);}
});
function changesLayout(records){
  return records.some(({target})=>!target.closest?.('#grid-draft-summary,.grid-editing .sop-cell,.grid-editing .annual-total'));
}
if(typeof MutationObserver!=='undefined'){
  const observer=new MutationObserver(records=>{
    if(changesLayout(records)&&records.some(r=>[...r.addedNodes].some(node=>node.nodeType===1)))applyAccessControls();
  });
  for(const selector of ['#app','#dialog-content']){
    const region=$(selector);
    if(region)observer.observe(region,{childList:true,subtree:true});
  }
}
document.addEventListener('input',e=>{
  if(gridDraft){
    if(gridLocked())return;
    const input=e.target,{gridId,gridMonth,gridField}=input.dataset;
    const row=gridRow(gridId);
    if(row){
      if(gridMonth){
        row.values[gridMonth]=input.value;
        input.classList.toggle('changed',gridCellChanged(row,gridMonth,input.value));
      }else if(gridField==='version'&&!row.isModel){
        row.version=input.value;
        input.classList.toggle('changed',input.value!==row.original.version);
      }
      input.removeAttribute('aria-invalid');
      gridDraft.request=null;
      updateGridDraftSummary();
      if(gridMonth)updateGridTotals(row,gridMonth);
    }else if(input.id==='grid-owner'&&!hasTrustedOperator())gridDraft.owner=input.value;
    else if(input.id==='grid-reason')gridDraft.reason=input.value;
    return;
  }
  if(e.target.id==='table-view-name'){viewNameDraft=e.target.value;return;}
});
$('#edit-dialog')?.addEventListener('click',e=>{
  const dialog=e.currentTarget;
  if(e.target!==dialog||$('form',dialog)||$('[data-close]',dialog)?.disabled)return;
  closeDialog();
});

// Keep one set of page controls, inline when there is room and in a popover on smaller screens.
const pageTools = $('#page-tools'), toolsButton = $('#tools-btn');
function fitPageTools() {
  if (pageTools.showPopover && pageTools.matches(':popover-open')) return;
  // Measure the current controls, including optional year and date range fields.
  toolsButton.hidden = true;
  pageTools.removeAttribute('popover');
  if (!pageTools.childElementCount) return;
  const scope = $('#scope-filters');
  const first = scope.offsetWidth ? scope : $('#plan-period').offsetWidth ? $('#plan-period') : pageTools;
  const compact = ($('#range-filter') && window.innerWidth<=560) ||
    first.getBoundingClientRect().left < pageTools.parentElement.getBoundingClientRect().left;
  pageTools.toggleAttribute('popover', compact);
  toolsButton.hidden = !compact;
}
new MutationObserver(fitPageTools).observe(pageTools, {childList:true, subtree:true});
pageTools.addEventListener('toggle', fitPageTools);
window.addEventListener('resize', fitPageTools);
fitPageTools();

// Keep all date values available when the tab strip needs the full row.
const sourceDatePanel = $('#source-dates');
if (sourceDatePanel && 'showPopover' in sourceDatePanel) {
  const compact = window.matchMedia('(max-width: 1250px)');
  const updateDates = () => {
    sourceDatePanel.toggleAttribute('popover', compact.matches);
    $('#dates-btn').hidden = !compact.matches;
  };
  compact.addEventListener('change', updateDates);
  updateDates();
}

// Some pages stack several reports. A native scrollbar below the visible
// portion of a report is unreachable until the user scrolls past its rows.
function syncTablePan(pane,box,top,bottom){
  let pan=pane.querySelector(':scope > .table-pan');
  const width=pane.clientWidth, max=pane.scrollWidth-width;
  const overlay=pane.offsetHeight-pane.clientHeight<=2;
  if(max<=0||!width||(!overlay&&box.bottom<=bottom)||Math.min(box.bottom,bottom)-Math.max(box.top,top)<32){
    pan?.remove();
    return;
  }
  if(!pan){
    pan=document.createElement('input');
    pan.type='range';
    pan.className='table-pan';
    pan.setAttribute('aria-label','表格横向滚动');
    pan.oninput=()=>{pane.scrollLeft=pan.valueAsNumber;};
    pane.append(pan);
  }
  pan.classList.toggle('overlay',overlay);
  pan.max=max;
  pan.value=pane.scrollLeft;
  pan.style.left=box.left+pane.clientLeft+'px';
  pan.style.top=Math.min(box.bottom,bottom)-14+'px';
  pan.style.width=width+'px';
  pan.style.setProperty('--thumb-width',Math.max(32,width*width/pane.scrollWidth)+'px');
}

// The page and a table may scroll independently beneath the navigation.
function trackTableViewport() {
  const app = $('#app'), header = $('.app-header');
  let frame;
  function update() {
    frame = null;
    const edge = header.getBoundingClientRect().bottom;
    const bottom = document.documentElement.clientHeight;
    const panes = $$('.table-scroll', app);
    const boxes = panes.map(pane=>pane.getBoundingClientRect());
    panes.forEach((pane, i) => {
      resize.observe(pane);
      const box=boxes[i],head=pane.querySelector(':scope > table > thead');
      const offset=box.bottom>edge?Math.max(0,edge-box.top):0;
      if (offset) head?.style.setProperty('--table-head-top', offset+'px');
      else head?.style.removeProperty('--table-head-top');
      syncTablePan(pane,box,edge,bottom);
    });
  }
  function schedule() {
    frame ??= requestAnimationFrame(update);
  }
  window.addEventListener('scroll', schedule, {passive:true});
  window.addEventListener('resize', schedule, {passive:true});
  app.addEventListener('scroll', event=>{
    const pane=event.target;
    if(pane.classList.contains('table-scroll')){
      const pan=pane.querySelector(':scope > .table-pan');
      if(pan)pan.value=pane.scrollLeft;
    }else schedule();
  }, {capture:true,passive:true});
  new MutationObserver(records=>{if(changesLayout(records))schedule();}).observe(app, {childList:true, subtree:true});
  const resize = new ResizeObserver(schedule);
  resize.observe(header);
  resize.observe(app);
}
trackTableViewport();

let startupRequest;
function startDashboard() {
  startupRequest ??= initializeAccess().then(() => load()).finally(() => { startupRequest = null; });
  return startupRequest;
}
$('#plan-options')?.addEventListener('toggle',event=>{
  if(event.newState==='open')refreshSharedViews().catch(err=>toast(err.message,true));
});
$('#refresh-btn')?.addEventListener('click',async()=>{
  if(gridDraft||entryEditing)return toast('请先保存或取消表内修改，再刷新数据',true);
  if($('#edit-dialog').open)return;
  try {await startDashboard();toast('已载入最新计划');}
  catch(err){toast(err.message,true);}
});
window.addEventListener('beforeprint',()=>{if(page==='history')finishSnapshotRows();});
document.addEventListener('keydown',event=>{
  if(page==='history'&&(((event.ctrlKey||event.metaKey)&&event.key.toLowerCase()==='f')||
      (event.key==='End'&&event.target.closest?.('#snapshot-detail .table-scroll'))))finishSnapshotRows();
});
window.addEventListener('beforeunload',e=>{if((gridDraft||entryEditing) && (!frameAccount || frameAccount.current)){e.preventDefault();e.returnValue='';}});
window.addEventListener('unhandledrejection',e=>toast(e.reason?.message||'加载失败，请重试',true));
startDashboard().catch(err=>{$('#app').innerHTML=`<div class="empty-state"><h1>暂时无法连接数据服务</h1><p>${esc(err.message)}</p><p>${access.gateway?'请联系应用负责人检查内网业务服务，稍后刷新重试。':'请使用项目中的启动脚本打开看板。'}</p></div>`;});

if(dashboardFrame)new MutationObserver(pollDataStatus).observe(dashboardFrame,{attributes:true,attributeFilter:['hidden']});
document.addEventListener('visibilitychange',pollDataStatus);
setInterval(pollDataStatus,15000);
