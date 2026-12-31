import assert from 'node:assert/strict';
import vm from 'node:vm';
import {dashboardSource as source} from './dashboard_source.mjs';

const appEl={innerHTML:''},toolsEl={innerHTML:''},periodEl={innerHTML:''},primaryEl={innerHTML:''},optionsEl={innerHTML:''};
const storage=new Map();
const context=vm.createContext({
  localStorage:{getItem:k=>storage.get(k)??null,setItem:(k,v)=>storage.set(k,String(v))},
  document:{
    querySelectorAll:()=>[],
    querySelector:s=>({'#app':appEl,'#page-tools':toolsEl,'#plan-period':periodEl,'#primary-actions':primaryEl,'#plan-options':optionsEl})[s]||null,
  },
});
vm.runInContext(source.split("document.addEventListener('click'")[0],context);
const run=code=>vm.runInContext(code,context);
const plain=val=>JSON.parse(JSON.stringify(val));

// Set up planning fixture with 2 brands, 1 summary parent + 1 member (to verify zero double counting),
// 2 versions under standalone model, lock-order reference, and committee level 2 baseline.
run(`
  state={
    current_month:'2026-10',plan_end:'2027-06',now:'2026-10-20T10:00:00+08:00',
    history_months:['2026-09'],meta:{exact_cutoff_date:'2026-09',quality:[]},
    products:[
      {id:'p-sum',brand:'享界',model:'S9&S9T 2026款',version:'车型总量',plan_level:'model',summary_generation:'S9汇总',active:true},
      {id:'p-a',brand:'智界',model:'R7 2027款',version:'Pro',generation:'智界 R7 2027款',active:true},
      {id:'p-b',brand:'智界',model:'R7 2027款',version:'Max',generation:'智界 R7 2027款',active:true},
    ],
    generation_members:{
      products:[
        {id:'m-1',brand:'享界',model:'S9 2026款',version:'车型总量',plan_level:'model',parent_generation:'S9汇总',active:true},
        {id:'m-2',brand:'享界',model:'S9T 2026款',version:'车型总量',plan_level:'model',parent_generation:'S9汇总',active:true},
      ],
      plans:[
        {product_id:'m-1',month:'2026-10',sop:400},
        {product_id:'m-2',month:'2026-10',sop:300},
      ],
      sales:[],model_sales:[],
    },
    plans:[
      {product_id:'p-sum',month:'2026-10',sop:800},
      {product_id:'p-sum',month:'2026-11',sop:900},
      {product_id:'p-a',month:'2026-10',sop:1000},
      {product_id:'p-b',month:'2026-10',sop:500},
      {product_id:'p-a',month:'2026-11',sop:1200},
      {product_id:'p-b',month:'2026-11',sop:600},
    ],
    sales:[
      {product_id:'p-a',month:'2026-09',metric:'locked_orders',value:950},
      {product_id:'p-b',month:'2026-09',metric:'locked_orders',value:450},
    ],
    model_sales:[],
    committee:{current_period:'2026-09',base_revision:'1',plan_months:['2026-10','2026-11'],amounts:[
      {level:2,model_key:'智界|R7 2027款',brand:'智界',model:'R7 2027款',month:'2026-10',sop:1400,versions:{'p-a':900,'p-b':500}},
      {level:2,model_key:'智界|R7 2027款',brand:'智界',model:'R7 2027款',month:'2026-11',sop:1600,versions:{'p-a':1000,'p-b':600}},
      {level:2,model_key:'享界|S9&S9T 2026款',brand:'享界',model:'S9&S9T 2026款',month:'2026-10',sop:1000},
      {level:2,model_key:'享界|S9&S9T 2026款',brand:'享界',model:'S9&S9T 2026款',month:'2026-11',sop:900},
    ]},
  };
  range='rolling';planYear='';brand='';model='';query='';gridDraft=null;metric='locked_orders';
  access.user='planner';access.canWrite=false;
  indexData();planning();
`);

// 1. Toolbar renders 生成纪要 in read-only normal mode and edit mode.
assert.match(toolsEl.innerHTML,/data-action="meeting-minutes"[^]*?生成纪要/);
assert.doesNotMatch(toolsEl.innerHTML,/data-action="meeting-minutes"[^>]*disabled/,'Read-only users can generate minutes.');
run(`access.canWrite=true;gridDraft={rows:new Map(),modelRows:new Map(),owner:'planner',reason:'开会',mode:'detail',signature:'',saving:false,uncertain:false,request:null,error:'',historicalReceiptCorrection:false,committee:null};planning();`);
assert.match(primaryEl.innerHTML,/data-action="meeting-minutes"[^]*?生成纪要/);

// 2. Planning model: totals, zero double-counting, deltas, versions, highlights, XSS escaping.
run('gridDraft=null;');
const planModel=plain(run(`buildMinutesModel({
  source:'planning',brandScope:'all',monthPreset:'next_3',baseline:'committee:2',
  includeVersions:true,level:2,period:'2026-10',meetingNo:3,meetingDate:'2026-10-20',
  host:'<script>alert(1)</script>主持',
  resolutionsText:'同意智界 R7 增产\\n享界维持节奏',
  actionsText:'跟进产能 | 张三 | 2026-10-25\\n复盘交付 | 李四',
})`));
assert.equal(planModel.brandRows.length,2);
assert.equal(planModel.modelRows.length,2);
// 智界 R7: (1000+500) + (1200+600) = 3300 vs base 1400+1600 = 3000 -> +300
// 享界 S9&S9T: 800+900 = 1700 vs base 1000+900 = 1900 -> -200 (members 400+300 NOT double counted!)
assert.equal(planModel.grandTotal,5000);
assert.equal(planModel.grandBase,4900);
assert.equal(planModel.grandDelta,100);
assert.equal(planModel.upCount,1);
assert.equal(planModel.downCount,1);
assert.equal(planModel.flatCount,0);
assert.equal(planModel.lockRef.month,'2026-09');
assert.equal(planModel.lockRef.value,1400);
assert.equal(planModel.topChanges[0].label,'智界 R7 2027款');
assert.equal(planModel.topChanges[0].delta,300);
assert.equal(planModel.brandRows.find(b=>b.brand==='智界').models[0].versions.length,2);
assert.equal(planModel.resolutions.length,2);
assert.deepEqual(planModel.actions,[
  {task:'跟进产能',owner:'张三',due:'2026-10-25'},
  {task:'复盘交付',owner:'李四',due:'—'},
]);
assert.ok(planModel.highlights.some(h=>h.tag==='总体盘子'&&h.text.includes('5,000 辆')&&h.text.includes('净增 100 辆')));
assert.ok(planModel.highlights.some(h=>h.tag==='重点调量'&&h.text.includes('智界 R7 2027款')&&h.text.includes('享界 S9&S9T 2026款')));

// 3. Draft baseline comparison picks up unsaved grid edits.
run(`
  gridDraft={rows:new Map([
    ['p-a',{id:'p-a',isModel:false,group:'智界|R7 2027款',values:{'2026-10':'1250'},baselines:{'2026-10':{sop:1000}}}]
  ]),modelRows:new Map(),owner:'planner',reason:'试算',mode:'detail',signature:'',saving:false,uncertain:false,request:null,error:'',historicalReceiptCorrection:false,committee:null};
`);
const draftModel=plain(run(`buildMinutesModel({source:'planning',brandScope:'all',monthPreset:'next_3',baseline:'draft_baseline'})`));
assert.equal(draftModel.grandTotal,5250);
assert.equal(draftModel.grandBase,5000);
assert.equal(draftModel.grandDelta,250);
assert.equal(draftModel.isDraftPreview,true);
run('gridDraft=null;');

// 4. Renderers: executive, redhead, inlineStyles, standalone, markdown, and XSS escaping.
const execHtml=run(`renderMinutesDocument(${JSON.stringify(planModel)})`);
assert.match(execHtml,/theme-executive/);
assert.match(execHtml,/&lt;script&gt;alert\(1\)&lt;\/script&gt;主持/);
assert.doesNotMatch(execHtml,/<script>alert\(1\)<\/script>/);
assert.match(execHtml,/5,000/);
assert.match(execHtml,/跟进产能/);
assert.match(execHtml,/Pro/);

const redModel={...planModel,theme:'redhead'};
const redHtml=run(`renderMinutesDocument(${JSON.stringify(redModel)})`);
assert.match(redHtml,/theme-redhead/);

const inlineHtml=run(`renderMinutesDocument(${JSON.stringify(planModel)},{inlineStyles:true})`);
assert.match(inlineHtml,/role="presentation"[^>]*border-spacing:8px 0/);
assert.match(inlineHtml,/&lt;script&gt;alert\(1\)&lt;\/script&gt;/);

const standaloneHtml=run(`renderMinutesDocument(${JSON.stringify(redModel)},{standalone:true})`);
assert.match(standaloneHtml,/^<!doctype html>/);
assert.match(standaloneHtml,/<style>/);
assert.match(standaloneHtml,/theme-redhead/);

const md=run(`renderMinutesMarkdown(${JSON.stringify(planModel)})`);
assert.match(md,/^# 2026\.10 二级计委会议纪要/);
assert.match(md,/\| \*\*合计\*\* \| 2 \| \*\*5,000\*\*/);
assert.match(md,/\| 跟进产能 \| 张三 \| 2026-10-25 \|/);

// 5. Archived committee decision mode: zero double-counting with summary_models + optional current SOP comparison.
const committeeModel=plain(run(`buildMinutesModel({
  source:'committee',
  detail:{
    decision:{id:7,period:'2026-10',level:2,meeting_no:2,meeting_date:'2026-10-18',owner:'admin',scope:'all'},
    summary_models:{'S9汇总':'享界|S9&S9T 2026款'},
    products:[],plans:[],
  },
  combined:false,
  calendar:{
    months:['2026-10','2026-11'],
    models:new Map([
      ['享界|S9&S9T 2026款',new Map([['2026-10',{sop:900}],['2026-11',{sop:950}]])],
      ['["member","S9汇总","享界","S9 2026款"]',new Map([['2026-10',{sop:500}],['2026-11',{sop:550}]])],
    ]),
    columns:[],
  },
  monthPreset:'m6_future',
  baseline:'current_sop',
})`));
assert.equal(committeeModel.brandRows.length,1);
assert.equal(committeeModel.modelRows.length,1);
assert.equal(committeeModel.grandTotal,1850,'Summary member must not double count when parent has recorded SOP.');
assert.equal(committeeModel.grandBase,1700);
assert.equal(committeeModel.grandDelta,150);

// 6. Three presets: 一级计委 · PPT, 二级计委 · Word, 三级计委 · Word + 16:9 deck pagination + payload serialization.
assert.equal(committeeModel.mode,'word','Archived level-2 committee decision must default to Word mode.');
assert.equal(run("minutesPresetForLevel(1)"),'l1-ppt');
assert.equal(run("minutesPresetForLevel(2)"),'l2-word');
assert.equal(run("minutesPresetForLevel(3)"),'l3-word');

const l2WordMode=plain(run(`buildMinutesModel({source:'planning',mode:'word',level:2,brandScope:'all',monthPreset:'next_3',baseline:'committee:2',period:'2026-10'})`));
assert.equal(l2WordMode.mode,'word');
assert.equal(l2WordMode.level,2);
assert.equal(l2WordMode.brandRows.length,2);
assert.match(l2WordMode.title,/二级计委会议纪要/);
assert.match(run(`renderMinutesDocument(${JSON.stringify(l2WordMode)})`),/二级计委/);

const wordMode=plain(run(`buildMinutesModel({source:'planning',mode:'word',brandScope:'brand:智界',monthPreset:'next_3',baseline:'committee:2',period:'2026-10'})`));
assert.equal(wordMode.mode,'word');
assert.equal(wordMode.level,3);
assert.match(wordMode.levelLabel,/智界三级计委/);
assert.match(wordMode.title,/智界三级计委会议纪要/);

const pptMode=plain(run(`buildMinutesModel({
  source:'planning',mode:'ppt',brandScope:'all',monthPreset:'next_3',baseline:'committee:2',
  period:'2026-10',resolutionsText:'通过全盘计划',actionsText:'跟进交付 | 王五 | 2026-11-01',
})`));
assert.equal(pptMode.mode,'ppt');
assert.equal(pptMode.level,1);
assert.match(pptMode.title,/一级计委会议纪要/);
const deckHtml=run(`renderMinutesDeck(${JSON.stringify(pptMode)})`);
assert.match(deckHtml,/class="minutes-deck"/);
assert.match(deckHtml,/slide-cover-exec/);
assert.match(deckHtml,/全盘总览与品牌结构/);
assert.match(deckHtml,/重点调量车型排行/);
assert.match(deckHtml,/分月SOP计划明细/);
assert.match(deckHtml,/会议决议与后续待办/);

const deckRedHtml=run(`renderMinutesDeck(${JSON.stringify({...pptMode,theme:'redhead'})})`);
assert.match(deckRedHtml,/slide-cover-red/);

// Pagination test: 14 models in 1 brand = 15 rows -> splits across 2 monthly slides.
const manyModels=Array.from({length:14},(_,i)=>({
  brand:'智界',model:`M${i+1}`,label:`智界 M${i+1}`,isRoot:true,
  monthly:{'2026-10':100},total:100,baseTotal:100,delta:0,peaks:[],versions:[],
}));
const pagedModel={
  ...pptMode,
  brandRows:[{brand:'智界',models:manyModels,monthly:{'2026-10':1400},total:1400,baseTotal:1400,delta:0}],
  modelRows:manyModels,
  periodMonths:['2026-10'],
  grandMonths:[1400],
  grandTotal:1400,
};
const pagedDeck=run(`renderMinutesDeck(${JSON.stringify(pagedModel)})`);
assert.match(pagedDeck,/分月SOP计划明细（续）/);

const serialized=plain(run(`serializeMinutesPayload(${JSON.stringify(pptMode)})`));
assert.equal(serialized.modelCount,2);
assert.equal(serialized.grandTotal,5000);
assert.equal(serialized.brandRows.length,2);

console.log('PASS: meeting minutes studio entry, zero double-counting, draft/committee baselines, Word/PPT modes, 16:9 deck pagination, themes, inline/standalone HTML, Markdown, and XSS escaping.');
