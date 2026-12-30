/* Run with Node, an optional absolute path to Playwright and an optional origin.
 * Use http://sop-grid.test to cover insecure intranet HTTP without randomUUID.
 * All routes use synthetic data; no local service or business file is accessed.
 */
const {chromium} = require(process.argv[2] || 'playwright');
const fs = require('node:fs/promises');
const path = require('node:path');
const assert = require('node:assert/strict');
const root = path.resolve(__dirname, '..');
const out = path.join(root, 'output_file/grid-check');
const origin = process.argv[3]?.startsWith('--') ? 'http://127.0.0.1:18877' : process.argv[3] || 'http://127.0.0.1:18877';

async function openPage(page, key) {
  if (key === 'matching' || key === 'adjustments') {
    const subNav = page.locator('#sub-nav');
    if (!await subNav.isVisible()) await page.locator('.top-nav [data-page="history"]').click();
    await subNav.locator(`[data-page="${key}"]`).click();
    return;
  }
  await page.locator(`.top-nav [data-page="${key}"]`).click();
}

function fixture(mode='detail') {
  const product=(id,brand,model,version)=>({id,brand,model,version,catalog_model:model.replace(/ 20\d\d款$/,''),
    generation:brand+' '+model,source_generation:brand+' '+model,source_generations:[brand+' '+model],
    revision:1,active:true,start_month:'2026-01',end_month:null});
  const members=[product('a','享界','S9 2026款','Max'),product('b','享界','S9 2026款','Ultra')];
  const summaryGeneration='享界 X4 2026款汇总';
  const r7Source={id:'src_r7',file:'测试锁单月报.xlsx',sheet:'智界 R7 2026款by月',metric:'locked_orders'};
  const data={data_revision:'fixture-1',current_month:'2026-10',plan_end:'2027-12',now:'2026-10-29T12:00:00+08:00',
    settings:{generation_mode:mode},generation_view:{mode,rule_signature:'fixture-rules',warnings:[]},
    meta:{quality:[],metrics:[]},workbook_sync:{status:'absent',message:'未建立维护表'},
    products:[{...product('x','智界','R7 2026款','Pro'),source_backed:true,source_present:true,
          source_ids:['x'],configuration:'原始配置',source_version:'2026款 · 原始配置'},
      {...product('x2','智界','R7 2026款','Plus'),source_backed:true,source_present:true,configuration:'原始Plus'},
      {...product('old','享界','S9 2024款','Max'),source_backed:false,source_present:false,
          source_ids:[],source_generation:'',source_generations:[]},
      ...(mode==='summary'?[{...product('group','享界','X4 2026款','Max'),read_only:true,summary_generation:summaryGeneration,member_product_ids:['a','b']}]:members),
      product('w','问界','M5 2025款','Max'),product('sh','尚界','H5 2026款','Pro')],
    plans:[{product_id:'a',month:'2026-10',sop:100,forecast:111,revision:1},
      {product_id:'a',month:'2026-11',sop:150,forecast:160,revision:1},
      {product_id:'b',month:'2026-10',sop:200,forecast:220,revision:1},
      {product_id:'old',month:'2026-10',sop:80,forecast:81,revision:1},
      {product_id:'x',month:'2026-10',sop:20,forecast:22,revision:1},
      {product_id:'w',month:'2026-10',sop:40,forecast:44,revision:1},
      {product_id:'sh',month:'2026-10',sop:30,forecast:30,revision:1},
      {product_id:'group',month:'2026-10',sop:300,forecast:331,revision:0}],
    sources:[r7Source],
    sales:[{product_id:'x',month:'2026-08',metric:'locked_orders',value:25,
      source_id:r7Source.id,source_cell:'D19',source_row:19},
      {product_id:'x2',month:'2026-08',metric:'locked_orders',value:45,source_id:r7Source.id,source_cell:'D20',source_row:20}],
    model_sales:[{brand:'智界',model:'R7',generation:'智界 R7 2026款',month:'2026-08',
      metric:'locked_orders',value:70,source_id:r7Source.id,source_cell:'D8'}],
    receipts:[],history_months:['2026-07','2026-08','2026-09']};
  if(mode==='summary'){
    const ids=new Set(members.map(member=>member.id));
    data.generation_members={
      products:members.map(member=>({...member,parent_generation:summaryGeneration})),
      plans:data.plans.filter(plan=>ids.has(plan.product_id)),
    };
    data.plans=data.plans.filter(plan=>!ids.has(plan.product_id));
  }
  return data;
}

function matchingFixture(params) {
  const year=params.get('year');
  const sunday=i=>new Date(Date.UTC(2025,9,5+7*i)).toISOString().slice(0,10);
  const decisions={
    7:{level:2,period:'2025-09',meeting_no:2,meeting_date:'2025-09-30',recorded_at:'2025-11-09T12:00:00+08:00'},
    8:{level:3,period:'2025-10',meeting_no:1,meeting_date:null,recorded_at:'2025-10-08T10:00:00+08:00'}
  };
  if(!year) return {score:95,actual:95,actual_status:'settled',actual_source:'IoC / SP',complete_weeks:14,decisions,
    rows:Array.from({length:14},(_,i)=>({week:13-i,business_date:sunday(i+(params.get('month')==='2026-01'?0:4)),decision_ids:[7],
      plan:100,actual:95,match:95,status:'complete',weight:1/14,contribution:95/14}))};
  const months=Array.from({length:12},(_,i)=>year+'-'+String(i+1).padStart(2,'0'));
  if(year!=='2026')return {year,months,rows:[],weeks:[]};
  const row=(kind,brand='',model='')=>({kind,brand,model,scores:[0,95,...Array(10).fill(null)],
    actuals:[5,95,1000,...Array(9).fill(null)],statuses:months.map((_,i)=>i<2?'official':i===2?'pending':'missing')});
  const rows=[['智界','R7 2026款'],['享界','S9 2026款']]
    .filter(([b,m])=>(!params.get('brand')||params.get('brand')===b)&&(!params.get('model')||params.get('model')===m))
    .flatMap(([b,m])=>[row('model',b,m),row('brand',b)]);
  rows.push(row('total'));
  const zero_weeks=[13,17,21,25,30,34,38,43,47,52,56,60].map(sunday);
  const weeks=Array.from({length:66},(_,i)=>({business_date:sunday(i),plans:[100,100,...Array(10).fill(null)],
    decision_ids:months.map((_,j)=>j<2?[7]:[])}));
  const model_counts=months.map(()=>rows.filter(r=>r.kind==='model').length);
  weeks[0].confirmed_counts=[1,model_counts[1],...Array(10).fill(0)];
  weeks[1].decision_ids[0]=[7,8];
  decisions[9]={...decisions[7]};
  decisions[10]={...decisions[7]};
  decisions[11]={...decisions[7],meeting_no:3};
  weeks[1].decision_ids[1]=[7,11];
  weeks[2].decision_ids[0]=[7,9,10,11];
  return {year,months,rows,zero_weeks,weeks,decisions,model_counts};
}

async function checkCommitteeComparison(page,state) {
  state.committee={amounts:[]};
  const months=Array.from({length:12},(_,i)=>new Date(Date.UTC(2026,9+i,1)).toISOString().slice(0,7));
  const products=[{id:'b',brand:'享界',model:'S9',version:'Max'},{id:'a',brand:'智界',model:'R7',version:'Pro'}];
  const plans=[{product_id:'a',month:months[3],sop:12345,actual_receipt:0},
    {product_id:'a',month:months[0],sop:0,forecast:50,owner:'维护人甲',reason:'复核',notes:'<原始说明>'},
    {product_id:'b',month:months[2],sop:98}];
  await page.route(origin+'/api/snapshots/2?view=plans',route=>route.fulfill({json:{
    snapshot:{id:2,label:'月度快照',kind:'manual'},meta:{months},products,plans,
    brand_totals:[{brand:'智界',month:months[3],sop:12345,actual_receipt:0},
      {brand:'智界',month:months[0],sop:0,forecast:50},{brand:'享界',month:months[2],sop:98}]
  }}));
  const items=[1,2,3,4].map(id=>({id,level:3,period:'2026-10',meeting_no:id===3?2:1,
    scope:'all',model_count:2,owner:'测试'+id,recorded_at:'2026-10-22T08:00:00+08:00'}));
  const amounts=(model_key,month,values)=>values.map((sop,i)=>({decision_id:[1,2,4][i],model_key,month,sop}));
  const rows=[
    ...amounts('智界|空车型','2025-12',[null,null]),
    ...amounts('享界|S9','2026-10',[0,0]),
    ...amounts('享界|S9','2026-11',[null,0]),
    ...amounts('智界|R7','2026-11',[10500,12500,11700]),
    ...amounts('智界|R7','2026-12',[9500]),
    ...amounts('智界|R7','2027-01',[null,null]),
    {decision_id:4,month:'2027-02',model_key:'问界|M9',sop:3100},
    ...amounts('尚界|H5','2027-01',[1500,1500]),
    {decision_id:2,month:'2027-02',model_key:JSON.stringify(['member','S800 汇总','尊界','S800']),sop:800},
    {decision_id:3,month:'2026-11',model_key:'享界|S9',sop:9000},
    {decision_id:3,month:'2026-11',model_key:'享界|S9T',sop:0},
    ...['2026-11','2026-12'].map(month=>({decision_id:3,month,
      model_key:JSON.stringify(['member','享界 S9 汇总','享界','S9 2026款']),sop:200}))
  ];
  items[0].meeting_date=items[3].meeting_date='2026-10-03';
  items[2].meeting_date='2026-10-20';
  const batchCells=rows.filter(r=>r.decision_id!==3);
  const member=batchCells.find(r=>r.model_key.startsWith('['));
  let editableIds=[1,2,4],correction;
  await page.route(origin+'/api/corrections?kind=committee-batch&id=1',route=>route.fulfill({json:{
    kind:'committee-batch',id:1,base_revision:'rev-1',cells:batchCells,editable_ids:editableIds
  }}));
  await page.route(origin+'/api/corrections',route=>{
    correction=route.request().postDataJSON();
    member.sop=correction.changes[0].sop;
    return route.fulfill({json:{ok:true,count:1}});
  });
  const deleted=new Set();
  await page.route(origin+'/api/committee-decisions',route=>route.fulfill({json:{
    items:[items[2],items[3],items[0],items[1]].filter(item=>!deleted.has(item.id)),
    filled_model_counts:{1:3,2:4,3:3,4:2}
  }}));
  await page.route(origin+'/api/committee-decisions/delete',route=>{
    const {id,revision}=route.request().postDataJSON();
    assert.equal(route.request().method(),'POST');
    assert.equal(revision,id+':1:0');
    assert.ok(!deleted.has(id));
    deleted.add(id);
    return route.fulfill({json:{ok:true,id}});
  });
  for(const decision of items){
    const batch_amounts=rows.filter(row=>items[row.decision_id-1].meeting_no===decision.meeting_no);
    await page.route(origin+'/api/committee-decisions/'+decision.id,route=>route.fulfill({json:{
      decision,delete_revision:decision.id+':1:0',batch_amounts:batch_amounts.filter(row=>!deleted.has(row.decision_id)),
      summary_models:{'享界 S9 汇总':'享界|S9'},
      ...(decision.id===1?{products,plans}:{}),
      amounts:rows.filter(row=>row.decision_id===decision.id)
    }}));
  }
  await page.goto(origin+'/');
  await page.locator('.top-nav [data-page="history"]').click();
  const detail=page.locator('.committee-decision-detail');
  const check=detail.getByRole('button',{name:'同次计委决策核对'});
  const onlySelected=detail.getByRole('button',{name:'仅看本条'});
  const order=['智界','享界','尊界','尚界','问界'];
  const brands=async labels=>(await labels.allTextContents()).map(name=>name.split(' · ')[0]);
  const selected=id=>detail.getByText('已选记录 #'+id,{exact:true}).waitFor();
  const backToMeeting=async id=>{
    await detail.getByRole('heading',{name:new RegExp('记录 #'+id+'$')}).waitFor();
    await detail.getByRole('button',{name:'查看合集'}).click();
    await selected(id);
    assert.equal(await detail.locator('#committee-selected-only').count(),0);
  };
  for(const width of [1440,375]){
    await page.setViewportSize({width,height:900});
    const panels=page.locator('.history-archive-nav > .card');
    await panels.nth(1).waitFor();
    assert.deepEqual(await panels.locator('h2').allTextContents(),['计委记录','计划快照']);
    assert.ok(await panels.evaluateAll(([committee,plans])=>committee.getBoundingClientRect().bottom<plans.getBoundingClientRect().top));
    assert.equal(await page.locator('[data-committee-decision="1"] .badge').innerText(),'3 个车型');
    const meetings=panels.first().locator('.committee-batch');
    assert.equal(await meetings.count(),2);
    assert.match(await meetings.first().locator('.committee-entry').getAttribute('title'),/决议日 2026-10-20/);
    assert.deepEqual(await meetings.last().locator('.committee-entry > span:nth-child(2)').allTextContents(),['10-03','10-03','待补填']);
    assert.match(await page.locator('[data-committee-decision="4"]').getAttribute('title'),/录入 2026-10-22/);
    const meeting=meetings.last().locator('[data-committee-batch]');
    const entry=meetings.last().locator('.committee-entry').first();
    assert.ok((await meeting.boundingBox()).height>(await entry.boundingBox()).height);
    await meeting.click();
    await selected(4);
    assert.equal(await meeting.getAttribute('aria-pressed'),'true');
    assert.equal(await detail.locator('#committee-selected-only').count(),0);
    assert.equal(await onlySelected.count(),0);
    await page.locator('[data-snapshot="2"]').click();
    await page.locator('#snapshot-detail h2').filter({hasText:'月度快照'}).waitFor();
    const grid=page.locator('#snapshot-detail .table-scroll');
    const headers=months.map(m=>m.replace('-','.'));
    const columns=count=>[...headers.slice(0,3),'2026总计',...headers.slice(3,count),'2027总计'];
    assert.deepEqual((await grid.locator('thead th').allTextContents()).slice(2),columns(12));
    const primary=grid.locator('.model-row.metric-plan-row');
    assert.equal(await primary.count(),2);
    assert.deepEqual(await brands(grid.locator('.archive-model')),order.slice(0,2));
    assert.deepEqual((await primary.first().locator('td.number').allTextContents()).slice(0,5),['0','—','—','0','12,345']);
    assert.deepEqual(await grid.locator('.total-row.metric-plan-row .annual-total').allTextContents(),['98','12,345']);
    assert.deepEqual(await grid.locator('.total-row').filter({hasText:'实际入库量'}).locator('.annual-total').allTextContents(),['—','0']);
    assert.deepEqual(await grid.locator('.total-row').filter({hasText:'预测销量'}).locator('.annual-total').allTextContents(),['50','—']);
    assert.equal(await grid.locator('[data-edit],input:not(.table-pan)').count(),0);
    const notes=grid.getByText('<原始说明>');
    assert.ok(await notes.isHidden());
    await page.getByRole('button',{name:'维护信息'}).click();
    assert.ok(await notes.isVisible());
    assert.ok(await grid.getByText('维护人甲').isVisible());
    await page.getByRole('button',{name:'维护信息'}).click();
    if(width===1440){
      assert.ok((await panels.first().boundingBox()).width<300);
      assert.ok(await grid.evaluate(el=>el.scrollWidth<=el.clientWidth+200));
    }else{
      assert.ok(await grid.evaluate(el=>{
        const columns=[...el.querySelectorAll('thead th')].slice(0,2);
        const left=columns.map(c=>c.getBoundingClientRect().left);
        el.scrollLeft=el.scrollWidth;
        return el.scrollLeft>0&&columns.every((c,i)=>Math.abs(c.getBoundingClientRect().left-left[i])<1);
      }));
    }
    assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
    await page.locator('[data-committee-decision="1"]').click();
    await detail.getByRole('heading',{name:/记录 #1$/}).waitFor();
    assert.ok(await detail.getByRole('button',{name:'查看合集'}).isVisible());
    assert.equal(await detail.locator('#committee-selected-only.lock-toggle').count(),0);
    assert.equal(await page.locator('[data-committee-decision="1"]').getAttribute('aria-pressed'),'true');
    assert.equal(await meeting.getAttribute('aria-pressed'),'false');
    assert.deepEqual(await brands(detail.locator('[aria-label="计委车型总量"] .archive-model')),['智界','享界','尚界']);
    assert.equal(await detail.locator('[data-action="correct-record"]').getAttribute('data-kind'),'committee');
    assert.equal(await detail.getByText('数量冲突').count(),0);
    await backToMeeting(1);
    const totals=detail.locator('[aria-label="计委车型总量"]');
    const modelNames=totals.locator('.archive-model');
    const cells=name=>totals.locator('tr.model-row').filter({hasText:name}).locator('td.number:not(.annual-total,.past-month)');
    const committeeColumns=(count,metric='计委量')=>[
      ...Array.from({length:9},(_,i)=>'2026.0'+(i+1)+'实际入库'),
      ...columns(count).map(label=>label.includes('总计')?label:label+metric)
    ];
    assert.deepEqual(await brands(modelNames),order);
    assert.deepEqual((await totals.locator('thead th').allTextContents()).slice(2),committeeColumns(5));
    assert.deepEqual(await totals.locator('.group-row .sticky-name').allTextContents(),order.map(b=>b+'总计'));
    assert.equal(await totals.locator('.total-row .sticky-name').innerText(),'全部总计');
    assert.deepEqual(await totals.locator('.total-row .number').allTextContents(),[...Array(9).fill('—'),'0','有冲突','9,500','有冲突','1,500','3,900','5,400']);
    assert.ok(await totals.locator('.group-row .number,.total-row .number,.annual-total').evaluateAll(els=>
      els.every(el=>getComputedStyle(el).color==='rgb(180, 35, 35)')));
    assert.ok(await detail.getByText('同次 3 条有效记录 · 5 个填报车型').isVisible());
    assert.ok(await detail.getByText('1 项冲突').isVisible());
    assert.equal(await cells('尊界').last().innerText(),'800');
    assert.equal(await cells('尚界').nth(3).innerText(),'1,500');
    assert.equal(await cells('问界').last().innerText(),'3,100');
    assert.equal(await cells('享界').first().innerText(),'0');
    assert.equal(await cells('享界').last().innerText(),'—');
    assert.equal(await cells('智界').nth(3).innerText(),'—');
    assert.equal(await cells('享界').nth(1).innerText(),'0');
    assert.deepEqual(await cells('智界').nth(1).locator('span').allTextContents(),['#1 10,500','#2 12,500','#4 11,700']);
    assert.ok(await detail.getByText('版本明细 · 记录 #1').isVisible());
    assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
    const edit=detail.locator('[data-action="correct-record"]');
    await edit.click();
    const form=page.locator('#correction-form');
    await form.waitFor();
    await form.getByLabel('作废记录 #1 的明细').check();
    assert.equal(await form.locator('tbody tr:visible').count(),batchCells.filter(r=>r.decision_id===1).length);
    await form.getByLabel('修改数量').check();
    await form.getByLabel('筛选明细').fill('单代际');
    assert.equal(await form.locator('tbody tr:visible').count(),1);
    const quantity=form.getByLabel(/尊界.*单代际.*#2 2027-02 新数量/);
    assert.equal(await quantity.inputValue(),'800');
    assert.ok(await form.locator('.table-scroll').evaluate(el=>el.scrollWidth<=el.clientWidth));
    await quantity.fill('0');
    await form.locator('[name="reason"]').fill('核对单代际');
    page.once('dialog',async d=>{assert.match(d.message(),/记录 #2/);await d.accept();});
    await form.getByRole('button',{name:'保存修改'}).click();
    await totals.locator('tr.model-row').filter({hasText:'尊界'}).locator('td.number').filter({hasText:/^0$/}).first().waitFor();
    assert.deepEqual(correction,{kind:'committee-batch',id:1,action:'edit',reason:'核对单代际',base_revision:'rev-1',
      changes:[{index:batchCells.indexOf(member),model_key:member.model_key,month:member.month,decision_id:2,sop:0}]});
    assert.equal(await totals.locator('.total-row .annual-total').last().innerText(),'4,600');
    member.sop=800;
    await page.locator('[data-committee-decision="1"]').click();
    await detail.getByRole('heading',{name:/记录 #1$/}).waitFor();
    assert.equal(await edit.getAttribute('data-kind'),'committee');
    assert.deepEqual(await brands(modelNames),['智界','享界','尚界']);
    assert.deepEqual((await totals.locator('thead th').allTextContents()).slice(2),committeeColumns(4));
    assert.deepEqual(await totals.locator('.total-row .annual-total').allTextContents(),['20,000','1,500']);
    assert.deepEqual(await cells('享界').allTextContents(),['0','—','—','—']);
    assert.equal(await detail.getByText('数量冲突').count(),0);
    await detail.getByText('版本明细').click();
    const versions=detail.locator('[aria-label="计委版本明细"]');
    assert.deepEqual(await brands(versions.locator('.archive-model')),order.slice(0,2));
    assert.deepEqual((await versions.locator('thead th').allTextContents()).slice(2),committeeColumns(4,'版本计划'));
    assert.deepEqual(await versions.locator('tbody tr').first().locator('td.number').allTextContents(),[...Array(9).fill('—'),'0','—','—','0','12,345','12,345']);
    await page.locator('[data-committee-decision="2"]').click();
    await backToMeeting(2);
    assert.deepEqual(await brands(modelNames),order);
    assert.equal(await cells('智界').nth(2).innerText(),'9,500');
    assert.equal(await detail.getByText('数量冲突').count(),1);
    assert.equal(await detail.locator('table').count(),1);
    assert.ok(await check.isVisible());
    assert.ok(await check.evaluate(el=>Math.abs(el.getBoundingClientRect().right-el.closest('.panel-head').getBoundingClientRect().right)<20));
    await check.click();
    const dialog=page.getByRole('dialog',{name:'同次计委决策核对'});
    await dialog.waitFor();
    const body=dialog.locator('tbody tr');
    const statuses=dialog.locator('.check-status');
    assert.deepEqual(await brands(body.locator('th')),['智界','智界','智界','享界','享界','尊界','尚界','问界']);
    assert.deepEqual(await brands(dialog.getByLabel('车型',{exact:true}).locator('option:not(:first-child)')),order);
    assert.deepEqual(await statuses.allTextContents(),['数量冲突','单条记录','—','一致','已补录','单条记录','一致','单条记录']);
    assert.deepEqual(await body.nth(4).locator('.check-amount > span:last-child').allTextContents(),['—','0','未覆盖']);
    assert.deepEqual(await dialog.locator('.check-spread').evaluateAll(cells=>cells.map(c=>c.lastChild.textContent)),['2,000','—','—','0','—','—','0','—']);
    assert.match(await dialog.locator('thead').textContent(),/#2 · 已选.*测试2/);
    assert.ok(await dialog.evaluate(el=>el.scrollWidth<=el.clientWidth));
    if(width===375)assert.ok(await dialog.locator('.table-scroll').evaluate(el=>el.scrollWidth<=el.clientWidth));
    await dialog.getByRole('button',{name:'仅看冲突 1'}).click();
    assert.equal(await body.count(),1);
    await dialog.getByLabel('车型',{exact:true}).selectOption('享界|S9');
    assert.equal(await body.count(),0);
    assert.ok(await dialog.getByText('所选范围内没有数量冲突').isVisible());
    await dialog.getByLabel('目标月',{exact:true}).selectOption('2026-10');
    assert.ok(await dialog.getByText('所选范围内没有数量冲突').isVisible());
    await dialog.getByRole('button',{name:'全部 1'}).click();
    assert.equal(await statuses.innerText(),'一致');
    await dialog.getByLabel('目标月',{exact:true}).selectOption('2026-12');
    assert.ok(await dialog.getByText('所选车型在该月没有记录').isVisible());
    await dialog.press('Escape');
    assert.ok(await detail.getByRole('button',{name:'补填决议日期'}).isVisible());
    await page.locator('[data-committee-decision="3"]').click();
    await detail.getByRole('heading',{name:/记录 #3$/}).waitFor();
    assert.equal(await check.count(),0);
    assert.equal(await onlySelected.count(),0);
    assert.equal(await detail.locator('#committee-selected-only').count(),0);
    assert.deepEqual(await cells('享界 · S9T').allTextContents(),['—','0','—']);
    const yearTotals=[...Array(10).fill('—'),'9,000','200','9,200'];
    assert.deepEqual(await totals.locator('.group-row .number').allTextContents(),yearTotals);
    assert.deepEqual(await totals.locator('.total-row .number').allTextContents(),yearTotals);
    assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
    const remove=detail.getByRole('button',{name:'删除记录'});
    await page.locator('[data-committee-decision="2"]').click();
    await detail.getByRole('heading',{name:/记录 #2$/}).waitFor();
    const confirm=page.getByRole('dialog',{name:'永久删除计委记录 #2？'});
    await remove.click();
    await confirm.waitFor();
    assert.match(await confirm.innerText(),/测试2/);
    assert.ok(await confirm.evaluate(el=>el.scrollWidth<=el.clientWidth));
    await confirm.getByRole('button',{name:'取消'}).click();
    assert.equal(deleted.size,0);
    await remove.click();
    await confirm.getByRole('button',{name:'永久删除'}).click();
    await selected(4);
    assert.deepEqual([...deleted],[2]);
    assert.equal(await page.locator('[data-committee-decision="2"]').count(),0);
    assert.deepEqual(await brands(modelNames),['智界','享界','尚界','问界']);
    assert.equal(await cells('享界').nth(1).innerText(),'—');
    assert.deepEqual(await cells('智界').nth(1).locator('span').allTextContents(),['#1 10,500','#4 11,700']);
    await check.click();
    await dialog.waitFor();
    assert.doesNotMatch(await dialog.innerText(),/测试2/);
    await dialog.press('Escape');
    deleted.clear();
    await page.reload();
    await page.locator('.top-nav [data-page="history"]').click();
  }
  await page.route(origin+'/api/session',route=>route.fulfill({json:{
    mode:'console',user:'测试2',canWrite:true,canManageModels:false
  }}));
  await page.reload();
  await page.locator('.top-nav [data-page="history"]').click();
  editableIds=[2];
  await page.locator('[data-committee-decision="1"]').click();
  await backToMeeting(1);
  await detail.locator('[data-action="correct-record"]').click();
  await page.locator('#correction-form').waitFor();
  assert.ok(await page.locator('#correction-form [name=mode][value=void]').isHidden());
  assert.ok(await page.locator('#correction-form tbody tr').evaluateAll(rows=>rows.every(r=>r.innerText.includes('#2'))));
  await page.keyboard.press('Escape');
  await page.locator('[data-committee-decision="2"]').click();
  await detail.getByRole('heading',{name:/记录 #2$/}).waitFor();
  assert.equal(await detail.getByRole('button',{name:'删除记录'}).count(),0);
  assert.ok(await detail.getByRole('button',{name:'修改 / 作废'}).isVisible());
  await page.route(origin+'/api/committee-decisions/1',route=>route.fulfill({json:{
    decision:{...items[0],correction_status:'已作废'},amounts:[],batch_amounts:rows.filter(r=>r.decision_id===4)
  }}));
  await page.locator('[data-committee-decision="1"]').click();
  await detail.getByRole('heading',{name:/记录 #1 · 已作废/}).waitFor();
  assert.equal(await detail.locator('table').count(),0);
  assert.equal(await detail.getByRole('button',{name:'修改 / 作废'}).count(),0);
  assert.equal(await check.count(),0);
  await page.route(origin+'/api/committee-decisions/3',route=>route.fulfill({json:{
    decision:items[2],amounts:[{model_key:'智界|空车型',month:'2026-11',sop:null}]
  }}));
  await page.locator('[data-committee-decision="3"]').click();
  await detail.getByText('暂无已填写的计委量').waitFor();
  assert.equal(await detail.locator('table').count(),0);
  await checkCommitteeSupplement(page,state);
  await checkArchiveReceipts(page,state);
  await checkEarlyReceipts(page,state);
  await checkArchiveHeight(page,items[0]);
}

async function checkCommitteeSupplement(page,state){
  const model_key='尊界|M6U 2028款', month='2027-12';
  state.products.push({id:'m6u',brand:'尊界',model:'M6U 2028款',version:'车型总量',
    generation:'尊界 M6U 2028款',plan_level:'model',active:true,revision:1});
  const original={id:11,level:2,period:'2026-10',meeting_no:1,meeting_date:'2026-10-20',
    recorded_at:'2026-10-21T10:00:00+08:00',scope:'all',owner:'测试2',model_count:1,
    start_month:'2026-10',end_month:month};
  const saved={...original,id:12,start_month:month};
  const amounts=Array.from({length:15},(_,i)=>({model_key,decision_id:11,sop:null,
    month:new Date(Date.UTC(2026,9+i,1)).toISOString().slice(0,7)}));
  let supplement;
  await page.route(origin+'/api/committee-decisions',route=>route.fulfill({json:{items:supplement?[original,saved]:[original]}}));
  await page.route(origin+'/api/committee-decisions/11',route=>route.fulfill({json:{
    decision:original,amounts,batch_amounts:amounts
  }}));
  await page.route(origin+'/api/history-entries',route=>{
    const {changes}=route.request().postDataJSON();
    assert.deepEqual(changes,[{model_key,month,quantity:500}]);
    supplement={model_key,month,decision_id:12,sop:changes[0].quantity};
    return route.fulfill({json:{ok:true,decision_id:12}});
  });
  await page.route(origin+'/api/committee-decisions/12',route=>route.fulfill({json:{
    decision:saved,amounts:[supplement],batch_amounts:[...amounts.map(r=>({...r,supplemented:r.month===month})),supplement]
  }}));
  for(const width of [1440,375]){
    supplement=null;
    await page.setViewportSize({width,height:900});
    await page.reload();
    await page.locator('.top-nav [data-page="history"]').click();
    await page.locator('[data-committee-decision="11"]').click();
    await page.getByText('暂无已填写的计委量').waitFor();
    await page.locator('.sub-nav [data-page="matching"]').click();
    await page.locator('main .empty-state, .match-scores').first().waitFor();
    const edit=page.locator('#page-tools [data-action="edit-receipts"]');
    if(!await edit.isVisible()&&await page.locator('#tools-btn').isVisible())await page.locator('#tools-btn').click();
    await edit.click();
    await page.locator('#receipt-meeting').selectOption({index:1});
    await page.locator('#receipt-grid tr').filter({hasText:'M6U'}).locator('input[data-col="14"]').fill('500');
    await page.locator('#receipt-save').click();
    await page.locator('main .empty-state, .match-scores').first().waitFor();
    await page.locator('.top-nav [data-page="history"]').click();
    await page.locator('.committee-batch:has([data-committee-decision="12"]) .committee-meeting.active').waitFor();
    const table=page.locator('[aria-label="计委车型总量"]');
    await table.waitFor();
    assert.ok(await table.locator('.model-row td.number').filter({hasText:/^500$/}).first().evaluate(cell=>{
      const box=cell.getBoundingClientRect();
      return box.left>=cell.parentElement.querySelector('.sticky-metric').getBoundingClientRect().right-1 &&
        box.right<=cell.closest('.table-scroll').getBoundingClientRect().right+1;
    }));
    for(const row of ['.model-row','.group-row','.total-row']){
      const cells=await table.locator(row+' td.number').allTextContents();
      assert.deepEqual(cells.slice(-3),['—','500','500']);
    }
    assert.equal(await table.locator('.committee-conflict').count(),0);
    await page.locator('#open-committee-comparison').click();
    await page.locator('#committee-comparison').getByText('已补录',{exact:true}).waitFor();
    await page.keyboard.press('Escape');
    // A save from another tab should refresh the selected batch without waiting for the timer.
    state.data_revision+='-updated';
    supplement.sop=0;
    await page.evaluate(()=>{
      const channel=new BroadcastChannel('sop-committee-updates');
      channel.postMessage('saved');
      channel.close();
    });
    await table.locator('.total-row .annual-total').filter({hasText:/^0$/}).waitFor({timeout:4000});
    assert.equal(await page.locator('.committee-batch:has([data-committee-decision="12"]) .committee-meeting.active').count(),1);
  }
}

async function checkArchiveReceipts(page,state){
  const model_key='智界|R7 2026款',parent='智界 R7 汇总';
  const child=JSON.stringify(['member',parent,'智界','R7 单代际']);
  const receipt=(month,quantity,status='settled')=>({model_key,month,quantity,status});
  state.receipt_actuals=[receipt('2026-01',0),receipt('2026-02',666,'pending'),
    receipt('2026-09',50),receipt('2026-10',900),receipt('2027-01',700),
    {...receipt('2026-09',20),model_key:child},{...receipt('2026-09',888),model_key:'智界|空车型'}];
  state.version_receipt_actuals=[{product_id:'x',month:'2026-09',quantity:12,status:'settled'}];
  const decision={id:21,level:2,meeting_no:1,period:'2026-11',scope:'all',model_count:2,owner:'测试',
    meeting_date:'2026-10-20',recorded_at:'2026-12-01T10:00:00+08:00'};
  const amounts=[120,80,100,10].map((sop,i)=>({model_key,sop,month:['2026-10','2026-11','2026-12','2027-01'][i]}));
  const batch_amounts=[...amounts.map(a=>({...a,decision_id:21})),{...amounts[0],decision_id:22},
    {...amounts[1],decision_id:22,model_key:child,sop:5},{...amounts[1],decision_id:22,model_key:'智界|空车型',sop:null}];
  await page.route(origin+'/api/committee-decisions',route=>route.fulfill({json:{items:[decision,{...decision,id:22}]}}));
  await page.route(origin+'/api/committee-decisions/21',route=>route.fulfill({json:{
    decision,amounts,batch_amounts,summary_models:{[parent]:model_key},
    products:[{id:'x',brand:'智界',model:'R7 2026款',version:'Pro'}],
    plans:[{product_id:'x',month:'2026-09',sop:999},{product_id:'x',month:'2026-10',sop:10}]
  }}));
  // The snapshot includes a September plan, but the committee record starts in October.
  const months=['2026-09',...amounts.map(r=>r.month)];
  const plans=[{product_id:'m',month:months[0],sop:999,forecast:600},
    ...amounts.map(({month,sop})=>({product_id:'m',month,sop})),{product_id:'x',month:months[1],sop:10}];
  await page.route(origin+'/api/snapshots/2?view=plans',route=>route.fulfill({json:{
    snapshot:{id:2,kind:'daily',label:'月末快照',business_date:'2026-10-31',cutoff_at:'2026-11-01T00:00:00+08:00'},
    meta:{months},plans,products:[{id:'m',brand:'智界',model:'R7 2026款',version:'车型总量（不分版本）'},
      {id:'x',brand:'智界',model:'R7 2026款',version:'Pro'}],
    receipt_scope:{m:{model_key,is_model:true},x:{model_key,is_model:false}},
    brand_totals:plans.filter(p=>p.product_id==='m').map(p=>({...p,brand:'智界'}))
  }}));
  const totals=async (grid,includeEarlier=false)=>{
    for(const selector of ['.total-row','.group-row','.model-row']){
      const row=grid.locator(selector+'.metric-plan-row').filter({hasNotText:/单代际|Pro/}).first();
      const annual=row.locator('td.annual-total');
      const extra=includeEarlier&&selector!=='.model-row';
      assert.deepEqual(await annual.allTextContents(),[extra?'1,238':'350','10']);
      assert.ok((await annual.first().getAttribute('title')).includes(`实际入库 ${extra?938:50} 台（2/9 个月） · 计划 300 台`));
    }
  };
  for(const width of [1440,375]){
    await page.setViewportSize({width,height:900});
    await page.reload();
    await page.locator('.top-nav [data-page="history"]').click();
    await page.locator('[data-committee-batch="21"]').click();
    const committee=page.locator('[aria-label="计委车型总量"]');
    await committee.waitFor();
    await totals(committee,true);
    assert.equal(await committee.locator('.total-row .past-month').last().innerText(),'938');
    const previous=committee.locator('.model-row').filter({hasText:'空车型'});
    assert.equal(await previous.locator('.past-month').last().innerText(),'888');
    assert.deepEqual(await previous.locator('.annual-total').allTextContents(),['888','—']);
    await page.locator('.committee-version-detail summary').click();
    const versions=page.locator('[aria-label="计委版本明细"]');
    assert.equal(await versions.locator('td.past-month').last().innerText(),'12');
    assert.equal(await versions.locator('td.annual-total').first().innerText(),'22');
    assert.equal(await committee.locator('.model-row').filter({hasText:'单代际'}).locator('.annual-total').first().innerText(),'25');
    await page.locator('[data-snapshot="2"]').click();
    await page.locator('#snapshot-detail h2').filter({hasText:'月末快照'}).waitFor();
    const grid=page.locator('[aria-label="快照计划明细"]');
    await totals(grid);
    assert.equal(await grid.locator('.total-row.metric-plan-row td.number').first().innerText(),'999');
    assert.equal(await grid.locator('.total-row.metric-lock-row .annual-total').first().innerText(),'600');
    assert.equal(await grid.locator('.model-row').filter({hasText:'Pro'}).locator('.annual-total').first().innerText(),'22');
  }
}

async function checkEarlyReceipts(page,state){
  const active='智界|R7 2026款',retired='智界|S7 2025款',other='享界|S9 2024款';
  const decision={id:31,level:2,meeting_no:1,period:'2026-09',meeting_date:'2026-09-12',
    recorded_at:'2026-10-01T10:00:00+08:00',scope:'brands',brands:['智界'],owner:'测试',model_count:1};
  const second={...decision,id:32,scope:'models',brands:[],model_keys:[other]};
  const full={...decision,id:33,scope:'all',level:1,brands:[]};
  const zero={...full,id:34,level:3};
  // Matching backfills can store just the edited model, even when the brand has retired models.
  const byModel=[1,2,3].map(level=>({...full,id:34+level,meeting_no:2,level,scope:'models',model_keys:[active]}));
  const amounts=[{decision_id:31,model_key:active,month:'2026-09',sop:300}];
  const batch_amounts=[...amounts,{decision_id:32,model_key:other,month:'2026-09',sop:null}];
  const months=[1,2,3,4,5].map(n=>'2026-0'+n);
  state.products.push({id:'s7-old',brand:'智界',model:'S7 2025款',version:'Pro',active:false,end_month:'2026-05'});
  state.plans.push(...months.map(month=>({product_id:'s7-old',month,sop:130})),
    {product_id:'x',month:'2026-07',sop:1234}); // No receipt: an earlier plan cannot fill the gap.
  const actual=(model_key,month,quantity,status='settled')=>({model_key,month,quantity,status});
  state.receipt_actuals=[...months.map(m=>actual(retired,m,100)),actual(active,'2026-08',50),
    actual(retired,'2026-06',200,'pending'),actual(retired,'2026-09',700),actual(retired,'2025-12',900),
    actual(active,'2026-01',0),actual(active,'2026-09',900),actual(other,'2026-01',400)];
  const original=[...Array.from({length:8},(_,i)=>({model_key:active,month:'2026-0'+(i+1),sop:999})),
    {model_key:active,month:'2026-09',sop:300}];
  await page.route(origin+'/api/committee-decisions',route=>route.fulfill({json:{items:[decision,second,full,zero,...byModel]}}));
  for(const item of byModel){
    const cells=amounts.map(row=>({...row,decision_id:item.id}));
    await page.route(origin+'/api/committee-decisions/'+item.id,route=>route.fulfill({json:{
      decision:item,amounts:cells,batch_amounts:cells
    }}));
  }
  await page.route(origin+'/api/committee-decisions/31',route=>route.fulfill({json:{decision,amounts,batch_amounts}}));
  await page.route(origin+'/api/committee-decisions/32',route=>route.fulfill({json:{decision:second,amounts:batch_amounts.slice(1),batch_amounts}}));
  await page.route(origin+'/api/committee-decisions/33',route=>route.fulfill({json:{decision:full,amounts:original}}));
  await page.route(origin+'/api/committee-decisions/34',route=>route.fulfill({json:{
    decision:zero,amounts:[{model_key:other,month:'2026-09',sop:0}]
  }}));
  for(const width of [1440,375]){
    await page.setViewportSize({width,height:900});
    await page.reload();
    await page.locator('.top-nav [data-page="history"]').click();
    await page.locator('[data-committee-batch="31"]').click();
    const grid=page.locator('[aria-label="计委车型总量"]');
    await grid.waitFor();
    const annual=['100','100','100','100','100','—','—','50','300','—','—','—','850'];
    assert.deepEqual(await grid.locator('.total-row .number').allTextContents(),annual);
    assert.deepEqual(await grid.locator('.group-row .sticky-name').allTextContents(),['智界总计']);
    assert.deepEqual(await grid.locator('.group-row .number').allTextContents(),annual);
    assert.deepEqual(await grid.locator('.model-row .annual-total').allTextContents(),['350','500']);
    assert.deepEqual(await grid.locator('.model-row').filter({hasText:'S7'}).locator('.past-month').allTextContents(),
      ['100','100','100','100','100','—','—','—']);
    assert.equal(await grid.locator('.model-row').filter({hasText:'R7'}).locator('.past-month').first().innerText(),'0');
    assert.doesNotMatch(await grid.innerText(),/仅前月入库|享界/);
    assert.equal(await grid.locator('thead .past-month').count(),8);
    assert.ok(await grid.locator('.model-row').first().evaluate(row=>{
      const bg=n=>getComputedStyle(row.cells[n]).backgroundColor;
      return bg(2)===bg(9)&&bg(9)!==bg(10);
    }));
    const combined=await grid.innerText();
    assert.equal(await page.locator('#committee-selected-only').count(),0);
    await page.locator('[data-committee-decision="31"]').click();
    await page.locator('.committee-decision-detail h2').filter({hasText:'#31'}).waitFor();
    assert.ok(await page.getByRole('button',{name:'查看合集'}).isVisible());
    assert.equal(await grid.innerText(),combined);
    await page.locator('[data-committee-decision="32"]').click();
    await page.getByText('暂无已填写的计委量').waitFor();
    await page.getByRole('button',{name:'查看合集'}).click();
    await page.getByText('已选记录 #32',{exact:true}).waitFor();
    assert.equal(await page.locator('#committee-selected-only').count(),0);
    assert.equal(await grid.innerText(),combined);
    await page.locator('[data-committee-decision="33"]').click();
    await grid.waitFor();
    assert.equal(await grid.innerText(),combined);
    await page.locator('[data-committee-decision="34"]').click();
    await page.locator('.committee-decision-detail h2').filter({hasText:'#34'}).waitFor();
    assert.deepEqual(await grid.locator('.group-row .sticky-name').allTextContents(),['享界总计']);
    assert.deepEqual(await grid.locator('.total-row .number').allTextContents(),
      ['400',...Array(7).fill('—'),'0','—','—','—','400']);
    for(const {id} of byModel){
      await page.locator(`[data-committee-decision="${id}"]`).click();
      await page.locator('.committee-decision-detail h2').filter({hasText:'#'+id}).waitFor();
      assert.equal(await grid.innerText(),combined);
    }
  }
}

async function checkArchiveHeight(page,decision){
  const snapshots=Array.from({length:59},(_,i)=>({id:100-i,kind:'daily',label:'快照 '+(100-i),cutoff_at:'2026-12-24T00:00:00+08:00'}));
  const products=Array.from({length:96},(_,i)=>({id:'v'+i,brand:'享界',model:'V8',version:'版本 '+i}));
  await page.route(origin+'/api/committee-decisions',route=>route.fulfill({json:{
    items:Array.from({length:18},(_,i)=>({...decision,id:i+1,meeting_no:i+1,
      level:i<6?1:i<12?2:3,
      scope:i===0?'models':'brands',
      brands:i===0?[]:[i%2?'智界':'享界'],
      model_keys:i===0?['尊界|S800 2026款']:[],
      owner:i===0?'张伟':'测试'+(i+1)}))
  }}));
  await page.route(origin+'/api/snapshots',route=>route.fulfill({json:{items:snapshots}}));
  await page.route(origin+'/api/snapshots/100?view=plans',route=>route.fulfill({json:{
    snapshot:snapshots[0],products,plans:products.map((p,i)=>({product_id:p.id,month:'2026-12',sop:i})),
    brand_totals:[{brand:'享界',month:'2026-12',sop:4560}]
  }}));
  await page.setViewportSize({width:1897,height:914});
  await page.reload();
  await page.locator('.top-nav [data-page="history"]').click();
  await page.locator('#snapshot-detail h2').filter({hasText:'快照 100'}).waitFor();
  const grid=page.locator('#snapshot-detail .table-scroll');
  const panels=page.locator('.history-archive-nav > .card');
  for(const height of [914,2160]){
    await page.setViewportSize({width:1897,height});
    await page.waitForFunction(()=>{
      const el=document.querySelector('#snapshot-detail .table-scroll');
      return el.scrollHeight>el.clientHeight;
    });
    assert.ok(await grid.evaluate(el=>{
      const box=selector=>document.querySelector(selector).getBoundingClientRect();
      const left=box('.history-archive-nav'),right=box('#snapshot-detail > .card');
      return Math.abs(left.bottom-right.bottom)<1 && right.bottom<=innerHeight &&
        Math.abs(box('#snapshot-detail .table-footer').top-el.getBoundingClientRect().bottom)<1;
    }));
    const [committeeBox,snapshotBox]=await panels.evaluateAll(cards=>cards.map(c=>c.getBoundingClientRect()));
    assert.ok(committeeBox.height>snapshotBox.height*2,`committee ${committeeBox.height} should exceed 2x snapshot ${snapshotBox.height}`);
    assert.ok(snapshotBox.height>=140,`snapshot card height ${snapshotBox.height} should be >= 140`);
    if(height===914){
      const layout=await panels.first().locator('.snapshot-list').evaluate(list=>{
        const listBox=list.getBoundingClientRect();
        const visible=[...list.querySelectorAll('[data-committee-decision]')].filter(el=>{
          const b=el.getBoundingClientRect();
          return b.top>=listBox.top-1 && b.bottom<=listBox.bottom+1;
        }).length;
        return {visible,overflowX:list.scrollWidth>list.clientWidth+1};
      });
      assert.ok(layout.visible>=6,`expected >= 6 full committee items visible at 914px, got ${layout.visible}`);
      assert.equal(layout.overflowX,false,'committee list should not overflow horizontally');
    }
  }
  await grid.evaluate(el=>el.scrollTop=el.scrollHeight);
  await grid.getByText('版本 95',{exact:true}).waitFor();
  assert.equal(await grid.locator('.total-row .annual-total').innerText(),'4,560');
  await grid.evaluate(el=>el.scrollTop=el.scrollHeight);
  assert.ok(await grid.evaluate(el=>el.querySelector('tbody:last-child').getBoundingClientRect().bottom<=el.getBoundingClientRect().bottom+1));
  // Test combined multi-token and level filtering without affecting snapshots.
  const filter=page.locator('#snapshot-filter');
  const levelFilter=page.locator('#history-level-filter');
  await filter.fill('S800 张伟');
  assert.equal(await page.locator('[data-committee-decision]:visible').count(),1);
  assert.equal(await page.locator('.committee-batch:visible').count(),1);
  assert.equal(await page.locator('#committee-filter-count').innerText(),'1/18');
  assert.ok(await page.locator('#snapshot-filter-empty').isVisible());
  await filter.fill('');
  await levelFilter.selectOption('1');
  assert.equal(await page.locator('[data-committee-decision]:visible').count(),6);
  assert.equal(await page.locator('[data-snapshot]:visible').count(),59);
  assert.equal(await page.locator('#committee-filter-count').innerText(),'6/18');
  assert.equal(await page.locator('#snapshot-filter-count').isVisible(),false);
  await filter.fill('快照 100');
  assert.ok(await page.locator('#committee-filter-empty').isVisible());
  assert.equal(await page.locator('[data-snapshot]:visible').count(),1);
  assert.equal(await page.locator('#snapshot-filter-count').innerText(),'1/59');
  await levelFilter.selectOption('');
  await filter.fill('');
  assert.equal(await page.locator('[data-committee-decision]:visible').count(),18);
  assert.equal(await page.locator('.committee-batch:visible').count(),18);
  assert.equal(await page.locator('#committee-filter-count').isVisible(),false);
  assert.equal(await page.locator('#snapshot-filter-count').isVisible(),false);
  await page.setViewportSize({width:375,height:812});
  await page.locator('#tools-btn').click();
  await levelFilter.waitFor();
  assert.ok(await page.locator('#page-tools').evaluate(el=>el.scrollWidth<=el.clientWidth));
  await page.keyboard.press('Escape');
  await page.setViewportSize({width:1897,height:914});
}

async function checkSnapshotComparison(page) {
  await page.locator('[data-snapshot="2"]').click();
  await page.locator('#snapshot-detail h2').filter({hasText:'测试快照2'}).waitFor();
  await page.locator('.history-archive-nav').getByRole('button',{name:'比较快照',exact:true}).click();
  assert.equal(await page.getByLabel('基准快照').inputValue(),'1');
  assert.equal(await page.getByLabel('对比快照').inputValue(),'2');
  await page.getByRole('button',{name:'查看变化'}).click();
  const result=page.locator('#comparison-result');
  await result.getByText('2 条计划有变化').waitFor();
  assert.match(await result.innerText(),/旧款 → 新款/);
  for(const [field,before,after] of [
    ['维护人','甲','乙'],['调整原因','原原因','新原因'],['调整说明','—','<已复核>'],['SOP计划量','待维护','0'],
  ]) {
    const row=result.getByRole('row').filter({has:page.getByRole('cell',{name:field,exact:true})});
    assert.deepEqual((await row.getByRole('cell').allTextContents()).slice(-3),[before,after,'—']);
  }
  await result.getByLabel('目标月').selectOption('2026-11');
  assert.equal(await result.locator('tbody tr').count(),1);
  await result.getByLabel('目标月').selectOption('2026-10');
  assert.equal(await result.locator('td.number').first().innerText(),'+100');
  assert.equal(await result.locator('td.number').nth(1).innerText(),'-50');
  assert.ok(await page.getByRole('dialog').evaluate(el=>el.scrollWidth<=el.clientWidth));
  await page.getByRole('button',{name:'互换快照'}).click();
  assert.equal(await result.innerText(),'');
  assert.equal(await page.getByLabel('基准快照').inputValue(),'2');
  assert.equal(await page.getByLabel('对比快照').inputValue(),'1');
  await page.getByRole('button',{name:'互换快照'}).click();
  await page.getByLabel('基准快照').selectOption('2');
  assert.equal(await page.getByRole('button',{name:'查看变化'}).isDisabled(),true);
  assert.equal(await result.innerText(),'');
  await page.getByRole('dialog').press('Escape');
}

async function checkModuleControls(page) {
  const tab=name=>page.locator('.top-nav').getByRole('button',{name,exact:true});
  const header=page.locator('.app-header');
  const scope=header.locator('#scope-filters');
  const brand=scope.locator('#brand-filter');
  const model=scope.locator('#scope-model-search');
  const capture=async (name,selector)=>{
    const tools=header.locator('#page-tools');
    await header.locator(selector).first().waitFor();
    assert.equal(await page.locator('#app '+selector).count(),0);
    const gap=await page.evaluate(()=>{
      const content=document.querySelector('#app > :not(.visually-hidden)');
      return content.getBoundingClientRect().top-document.querySelector('.app-header').getBoundingClientRect().bottom;
    });
    assert.ok(gap>=0 && gap<=18,name+' starts directly below the navigation');
    await page.screenshot({path:path.join(out,'controls-'+name+'.png')});
    await page.setViewportSize({width:375,height:812});
    if(name==='planning'){
      assert.ok(await header.locator('#plan-period #range-filter').isVisible());
      await header.locator(selector).selectOption('2026');
      await header.locator(selector).selectOption('rolling');
    }
    await header.locator('#tools-btn').click();
    await header.locator(selector).first().waitFor();
    assert.ok(await tools.evaluate(el=>el.scrollWidth<=el.clientWidth),name+' controls fit the popover');
    assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),name+' should fit a phone viewport');
    if(name==='option'){
      await tools.locator(selector).selectOption('annual');
      await tools.locator('#option-year').waitFor();
      await tools.locator(selector).selectOption('rolling');
    }
    await page.keyboard.press('Escape');
    await page.setViewportSize({width:1440,height:1000});
  };
  await scope.waitFor();
  await brand.selectOption('智界');
  await model.fill('Pro');
  await page.locator('[data-version="x"]').first().waitFor();
  assert.equal(await page.locator('[data-version="a"]').count(),0);
  await model.fill('R7');
  await scope.locator('#scope-model-list').getByRole('option').filter({hasText:'R7 2026款'}).first().click();
  await capture('planning','#range-filter');

  await tab('选配拆分').click();
  await page.locator('.option-model-row').first().waitFor();
  assert.equal(await brand.inputValue(),'智界');
  assert.match(await model.inputValue(),/R7 2026款/);
  assert.deepEqual(await page.locator('.option-model-row').evaluateAll(rows=>rows.map(r=>r.dataset.optionGeneration)),['智界 R7 2026款']);
  await capture('option','#option-range');

  await tab('历史分析').click();
  const matchRequest=()=>page.waitForRequest(req=>new URL(req.url()).pathname==='/api/matching');
  const initial=matchRequest();
  await page.locator('.sub-nav [data-page="matching"]').click();
  const matchScope=new URL((await initial).url()).searchParams;
  assert.equal(matchScope.get('brand'),'智界');
  assert.equal(matchScope.get('model'),'R7 2026款');
  assert.equal(matchScope.get('year'),'2027');
  assert.equal(matchScope.has('month'),false);
  await header.getByRole('button',{name:'上一年'}).click();
  await page.locator('.match-scores').waitFor();
  await page.locator('[data-match-metric="weeks"]').click();
  assert.equal(await page.locator('.match-scope').innerText(),'R7 2026款');
  await model.fill('Pro');
  assert.equal(await scope.locator('#scope-model-list').getByRole('option').count(),0);
  assert.equal(await page.locator('#match-product').count(),0);
  assert.equal(matchScope.has('product_id'),false);
  await model.press('Escape');
  await capture('matching','.match-year');

  await tab('资料对账').click();
  await header.locator('[data-rec-change="brand"]').waitFor();
  assert.equal(await page.locator('main .rec-more').count(),0);
  for(const name of ['资料导入','指标维护','导出 Excel','例会摘要','保存当前对账批次'])
    await page.locator('main').getByRole('button',{name,exact:true}).waitFor();
  await page.getByRole('checkbox',{name:'仅看异常'}).waitFor();
  assert.equal(await scope.isVisible(),false);
  await capture('reconcile','[data-rec-change="result-month"]');
  const results=page.locator('#rec-panel');
  assert.deepEqual(await results.locator('[data-rec="result-filter"]').allTextContents(),
    ['计划量改动','计划量达成','销量预测偏差','计划与供应']);
  const locks=results.getByRole('button',{name:'计划量达成',exact:true});
  assert.equal(await header.locator('[data-rec="result-filter"], .rec-filter-checks').count(),0);
  await locks.click();
  assert.equal(await locks.getAttribute('aria-pressed'),'true');
  assert.ok(await locks.evaluate(el=>document.activeElement===el));
  const onlyIssues=results.getByRole('checkbox',{name:'仅看异常'});
  await onlyIssues.check();
  assert.ok(await onlyIssues.isChecked());
  assert.ok(await onlyIssues.evaluate(el=>document.activeElement===el));
  await page.locator('#rec-tab-sources').click();
  assert.equal(await header.locator('[data-rec-change="result-month"]').count(),0);
  await header.locator('[data-rec-change="report"]').waitFor();

  await tab('历史分析').click();
  await page.getByRole('button',{name:'保存临时计划快照',exact:true}).waitFor();
  assert.equal(await scope.isVisible(),false);
  assert.equal(await page.locator('#snapshot-left').isVisible(),false);
  await capture('history','#snapshot-filter');
  await header.locator('#snapshot-filter').fill('快照2');
  assert.equal(await page.locator('[data-snapshot]:visible').count(),1);
  await header.locator('#snapshot-filter').clear();
  await checkSnapshotComparison(page);

  await tab('操作记录').click();
  await page.locator('.operation-log-table').waitFor();
  await capture('operations','#operation-log-search');
  await header.locator('#operation-log-search').fill('无匹配的操作');
  assert.equal(await page.locator('.operation-log-table tbody tr:visible').count(),0);
  await header.locator('#operation-log-search').clear();
  assert.equal(await page.locator('.operation-log-table tbody tr:visible').count(),1);

  await tab('SOP计划').click();
  await brand.waitFor();
  assert.equal(await brand.inputValue(),'智界');
  assert.match(await model.inputValue(),/R7 2026款/);
  await brand.selectOption('');
  await model.fill('');
  await model.press('Escape');
}

async function checkAnnualMatching(page) {
  const download=async selector=>{
    const [file]=await Promise.all([page.waitForEvent('download'),page.locator(selector).click()]);
    return fs.readFile(await file.path(),'utf8');
  };
  await openPage(page,'matching');
  await page.getByText('2027年',{exact:true}).waitFor();
  await page.getByRole('button',{name:'上一年'}).click();
  for(const width of [1440,390]) {
    await page.setViewportSize({width,height:width===1440?1000:812});
    const scores=page.locator('.match-scores'), weeks=page.locator('.match-weeks');
    await scores.waitFor();
    assert.equal(await weeks.count(),0);
    assert.equal(await page.locator('.match-key').count(),0);
    assert.equal(await page.locator('main input[type="month"]').count(),0);
    assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
    assert.deepEqual(await scores.locator('thead th').allTextContents(),
      ['品牌 / 车型',...Array.from({length:12},(_,i)=>'2026.'+String(i+1).padStart(2,'0')),'年度匹配率']);
    assert.equal(await scores.locator('.match-total .match-sum').innerText(),'90.3%');
    assert.match(await page.locator('.match-report .sheet-meta').innerText(),/90\.3%/);
    const toggle=scores.locator('[data-match-brand="享界"]');
    const modelRow=scores.locator('.match-model[data-brand="享界"]');
    assert.equal(await modelRow.locator('th').innerText(),'S9 2026款');
    await toggle.click();
    assert.equal(await toggle.getAttribute('aria-expanded'),'false');
    assert.equal(await modelRow.isVisible(),false);
    await page.locator('[data-match-metric="actuals"]').click();
    assert.equal(await weeks.count(),0);
    assert.equal(await modelRow.isVisible(),false);
    assert.equal(await scores.locator('.match-model[data-brand="智界"]').isVisible(),true);
    assert.deepEqual((await scores.locator('.match-total [data-month]').allTextContents()).slice(0,3),['5','95','1,000']);
    assert.equal(await scores.locator('.match-total .match-sum').innerText(),'1,100');
    const weekly=page.getByRole('button',{name:'周度计委确认量',exact:true});
    await weekly.click();
    assert.equal(await weekly.getAttribute('aria-pressed'),'true');
    assert.equal(await scores.count(),0);
    assert.equal(await page.locator('.match-scroll').count(),1);
    assert.equal(await page.locator('.match-key').innerText(),'14 周计分区间');
    assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
    const weeklyLayout=await weeks.evaluate(table=>{
      const bottom=table.closest('.match-report').getBoundingClientRect().bottom;
      const padding=parseFloat(getComputedStyle(table.closest('#app')).paddingBottom);
      const pane=table.closest('.match-scroll');
      return {gap:Math.round(innerHeight-bottom-padding),scrollable:pane.scrollHeight>pane.clientHeight};
    });
    assert.deepEqual(weeklyLayout,{gap:0,scrollable:true},'Weekly report fits the viewport at '+width+'px');
    assert.equal(await weeks.locator('tbody .match-second').first().innerText(),'2025/09/29');
    assert.equal(await weeks.locator('td.match-window').count(),12*14);
    assert.equal(await weeks.locator('tbody .match-second').last().innerText(),'2026/12/28');
    assert.equal(await weeks.locator('tbody tr').last().locator('.match-window').count(),0);
    const firstWeek=weeks.locator('tbody tr').first(), secondWeek=weeks.locator('tbody tr').nth(1);
    const label='2025/09/30 · 二级计委 第2次';
    assert.equal(await firstWeek.locator('[data-match-decision="7"]').innerText(),label+' #7');
    assert.ok((await firstWeek.locator('td').first().getAttribute('title')).includes(label));
    assert.equal(await firstWeek.locator('.match-partial').innerText(),'100');
    assert.match(await firstWeek.locator('.match-partial').getAttribute('title'),/已确认 1\/2 个车型/);
    assert.equal(await firstWeek.locator('.match-sum').innerText(),'200');
    assert.equal(await secondWeek.locator('[data-match-decision]').count(),2);
    const grouped=weeks.locator('tbody tr').nth(2);
    assert.equal(await grouped.locator('[data-match-decision]').count(),2);
    const combined=grouped.locator('[data-match-decision="7"]');
    assert.equal(await combined.innerText(),label);
    assert.ok((await combined.getAttribute('title')).includes('#7、#9、#10'));
    assert.equal((await grouped.locator('td').first().getAttribute('title')).split(label).length,2);
    assert.equal(await grouped.locator('.match-sum').innerText(),'200');
    const fallback=secondWeek.locator('[data-match-decision="8"]');
    assert.match(await fallback.innerText(),/2025\/10\/08 录入 · 三级计委 第1次/);
    assert.match(await fallback.getAttribute('title'),/决议日待补/);
    assert.ok(await secondWeek.locator('.match-sources').evaluate(cell=>cell.scrollWidth<=cell.clientWidth));
    await page.locator('[data-match-metric="scores"]').click();
    assert.equal(await weeks.count(),0);
    assert.equal(await toggle.getAttribute('aria-expanded'),'false');
    await toggle.click();
    assert.equal(await modelRow.isVisible(),true);
    const all=scores.locator('[data-match-all]');
    await all.click();
    assert.equal(await scores.locator('.match-model:visible').count(),0);
    assert.equal(await scores.locator('.match-brand:visible').count(),2);
    await all.click();
    assert.equal(await scores.locator('.match-model:visible').count(),2);
    assert.deepEqual(await scores.locator('tbody .match-sum').allTextContents(),Array(5).fill('90.3%'));
    await weekly.click();
    if(width===390)await page.locator('#tools-btn').click();
    await page.getByRole('button',{name:'下一年'}).click();
    await page.getByText('2027年',{exact:true}).waitFor();
    assert.equal(await page.locator('[data-action="export-match-year"]').isDisabled(),true);
    await page.getByRole('button',{name:'上一年'}).click();
    await weeks.waitFor();
    if(width===390)await page.keyboard.press('Escape');
    if(width===1440){
      const csv=await download('[data-action="export-match-year"]');
      assert.match(csv,/享界合计[\s\S]+WEEK[\s\S]+2025\/09\/29","100","100".*"200".*2025\/09\/30 · 二级计委 第2次/);
      assert.ok(csv.includes('2026/12/28'));
      const groupedLine=csv.split('\n').find(line=>line.includes('2025/10/13'));
      assert.equal(groupedLine.split(label).length,2);
      assert.ok(groupedLine.includes('#7、#9、#10'));
      assert.ok(csv.includes('年度匹配率（按实际入库量加权）'));
      assert.equal(csv.split('"90.3%"').length-1,5);
    }
    await page.locator('[data-match-metric="scores"]').click();
    for(const [kind,model] of [['brand',''],['model','S9 2026款']]) {
      const request=page.waitForRequest(req=>new URL(req.url()).pathname==='/api/matching');
      await scores.locator('.match-'+kind+'[data-brand="享界"] [data-month="2026-02"]').click();
      assert.deepEqual(Object.fromEntries(new URL((await request).url()).searchParams),{month:'2026-02',brand:'享界',model});
      await page.locator('.match-detail').waitFor();
      assert.doesNotMatch(await page.locator('.match-detail-info').innerText(),/IoC|SP/);
      assert.equal(await page.locator('.match-chart .match-bar-slot').count(),14);
      assert.equal(await page.locator('.match-chart .match-actual-line').count(),1);
      assert.equal(await page.locator('.match-detail tbody tr').count(),14);
      assert.equal(await page.locator('.match-detail [data-match-decision]').first().innerText(),label+' #7');
      if(model) {
        if(width===1440)assert.match(await download('[data-action="export-match"]'),/计委结论编号.*实际入库量[\s\S]+2025\/09\/30 · 二级计委 第2次/);
        await page.locator('dialog [data-action="edit-receipts"]').click();
        await page.locator('#receipt-grid input:focus').waitFor();
        assert.equal(await page.locator('#receipt-grid input:focus').getAttribute('aria-label'),'享界 · S9 2026款 2026-02 实际入库量');
        assert.equal(await page.getByRole('dialog').count(),0);
        assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
        await page.locator('#receipt-cancel').click();
        await scores.waitFor();
      } else await page.getByRole('dialog').press('Escape');
    }
  }
}

async function checkHistoryEntry(page,state) {
  const posts=[], key='智界|R7 2026款';
  state.receipt_actuals=[{model_key:key,month:'2026-02',quantity:95,status:'corrected',revision:3,source:'IoC',batch:'B1'}];
  state.committee={base_revision:12,amounts:[],model_aliases:{'2025-10|2|2':{'享界|S9  2026款':'享界|S9 2026款'}}};
  state.generation_view.signature='test-generation';
  await page.route(origin+'/api/receipts',route=>{
    posts.push(route.request().postDataJSON());
    return route.fulfill({json:{ok:true,saved_count:1}});
  });
  const decision={id:15,level:2,period:'2025-10',meeting_no:2,meeting_date:'2025-11-09',
    recorded_at:'2025-11-09T10:00:00+08:00',start_month:'2025-09',end_month:'2027-01',
    scope:'models',model_keys:[key,'享界|S9 2026款'],model_count:2,owner:'测试'};
  const batch_amounts=[{decision_id:15,model_key:key,month:'2025-09',sop:180},
    {decision_id:15,model_key:key,month:'2025-10',sop:null},
    {decision_id:15,model_key:key,month:'2025-11',sop:null},
    {decision_id:16,model_key:key,month:'2025-10',sop:0},
    {decision_id:16,model_key:'享界|S9  2026款',month:'2025-11',sop:120}];
  await page.route(origin+'/api/committee-decisions',route=>route.fulfill({json:{items:[
    decision,{...decision,id:16,correction_status:'已更正'},{...decision,id:17,meeting_no:3,correction_status:'已作废'}
  ]}}));
  await page.route(origin+'/api/committee-decisions/15',route=>route.fulfill({json:{
    decision,amounts:batch_amounts.slice(0,1),batch_amounts
  }}));
  await page.route(origin+'/api/history-entries',route=>{
    posts.push(route.request().postDataJSON());
    return route.fulfill({json:{ok:true,decision_id:1}});
  });
  await page.setViewportSize({width:1440,height:900});
  await page.reload();
  await openPage(page,'matching');
  await page.getByText('2027年',{exact:true}).waitFor();
  await page.getByRole('button',{name:'上一年'}).click();
  await page.locator('[data-match-metric="actuals"]').click();
  await page.locator('.match-model[data-brand="智界"] [data-month="2026-02"]').click();
  const input=page.locator('#receipt-grid input:focus');
  await input.waitFor();
  assert.equal(await input.inputValue(),'95');
  assert.equal(await page.locator('#receipt-source').count(),0);
  assert.equal(await page.locator('#receipt-batch').inputValue(),'B1');
  const status=page.locator('#receipt-status');
  assert.deepEqual(await status.locator('option').allTextContents(),['待结算','已结算']);
  assert.equal(await status.inputValue(),'settled');
  assert.ok(await page.locator('#receipt-save').isDisabled());
  await input.fill('0');
  await page.locator('#receipt-save').click();
  await page.locator('.match-scores').waitFor();
  assert.deepEqual(posts[0].changes,[{model_key:key,month:'2026-02',quantity:0,status:'settled',revision:3,batch:'B1'}]);
  const open=async()=>{
    const edit=page.locator('#page-tools [data-action="edit-receipts"]');
    if(!await edit.isVisible()&&await page.locator('#tools-btn').isVisible())await page.locator('#tools-btn').click();
    await edit.click();
  };
  await page.locator('[data-match-metric="scores"]').click();
  await open();
  await page.locator('#receipt-level').waitFor();
  assert.deepEqual(await page.locator('#receipt-form [data-kind]').allTextContents(),['计委决策量','实际入库量']);
  assert.equal(await page.locator('#receipt-date,#receipt-label').count(),0);
  assert.equal(await page.locator('#receipt-level').inputValue(),'');
  const scope=page.locator('#receipt-scope'), meeting=page.locator('#receipt-meeting');
  assert.deepEqual(await scope.locator('option').allTextContents(),['全部','按品牌','按车型']);
  assert.equal(await scope.inputValue(),'all');
  assert.ok(await page.locator('#receipt-import').isEnabled());
  const start=page.locator('#receipt-start'), end=page.locator('#receipt-end'), level=page.locator('#receipt-level');
  const reset=page.locator('#receipt-reset-end');
  assert.ok(await end.isEnabled());
  const columns=()=>page.locator('#receipt-grid thead th:not(.match-first)').allTextContents();
  await start.fill('2025-10');
  const first=page.locator('#receipt-grid input').first();
  const paste=text=>first.evaluate((input,value)=>{
    const clipboardData=new DataTransfer();
    clipboardData.setData('text/plain',value);
    input.dispatchEvent(new ClipboardEvent('paste',{clipboardData,bubbles:true,cancelable:true}));
  },text);
  await paste('10\t-1');
  assert.equal(await first.inputValue(),'');
  assert.equal(await page.locator('#receipt-save').isDisabled(),true);
  await paste('10\t\t0\r\n12\t15\t');
  assert.equal(await page.locator('#receipt-grid input.changed').count(),4);
  await page.locator('#receipt-save').click();
  assert.equal(posts.length,1,'Missing meeting details must block saving');
  await level.selectOption('1');
  assert.equal((await columns()).at(-1),'2026.12');
  assert.equal(await start.isDisabled(),true);
  await end.fill('2025-11');
  assert.match(await page.locator('#form-error').innerText(),/已填数量/);
  assert.equal(await end.inputValue(),'2026-12');
  await end.fill('2025-12');
  assert.deepEqual(await columns(),['2025.10','2025.11','2025.12']);
  assert.equal(await page.locator('#receipt-grid input.changed').count(),4);
  await page.locator('#receipt-day').fill('2026-01-10');
  await page.locator('#receipt-save').click();
  await page.locator('.match-scores').waitFor();
  assert.equal(posts[1].kind,'committee');
  assert.equal(posts[1].plan_start,'2025-10');
  assert.equal(posts[1].plan_end,'2025-12');
  assert.deepEqual(posts[1].changes.map(c=>c.month),['2025-10','2025-12','2025-10','2025-11']);
  assert.deepEqual(posts[1].committee,{level:1,meeting_date:'2026-01-10',period:'2026-01',meeting_no:1,scope:'all'});
  assert.ok(!('business_date' in posts[1]) && !('label' in posts[1]));
  assert.deepEqual(posts[1].changes.map(c=>c.quantity),[10,0,12,15]);
  await page.locator('[data-match-metric="actuals"]').click();
  await open();
  await page.locator('#receipt-batch').waitFor();
  await page.locator('[data-kind="committee"]').click();
  await scope.selectOption('brands');
  assert.ok(await page.locator('#receipt-import').isDisabled());
  const choices=page.locator('#receipt-selection');
  await choices.locator('input[value="智界"]').check();
  await choices.locator('input[value="享界"]').check();
  assert.equal(await page.locator('#receipt-grid tbody tr').count(),3);
  await level.selectOption('2');
  await page.locator('#receipt-day').fill('2025-11-09');
  await page.locator('#receipt-period').fill('2025-10');
  assert.equal(await start.inputValue(),'2025-10');
  await start.fill('2025-08');
  assert.equal((await columns()).at(-1),'2026.02');
  await start.fill('2025-09');
  const expectedMonths=Array.from({length:16},(_,i)=>new Date(Date.UTC(2025,8+i,1)).toISOString().slice(0,7));
  assert.deepEqual(await columns(),expectedMonths.map(m=>m.replace('-','.')));
  await level.selectOption('3');
  assert.equal(await scope.locator('option[value="all"]').evaluate(el=>el.disabled),true);
  assert.equal(await choices.locator('input[type="checkbox"]').count(),0);
  assert.ok(await choices.locator('input[type="radio"]').count()>=2);
  await choices.locator('input[value="智界"]').check();
  await page.setViewportSize({width:390,height:812});
  assert.deepEqual(await columns(),expectedMonths.slice(0,7).map(m=>m.replace('-','.')));
  assert.equal(await end.inputValue(),'2026-03');
  await end.fill('2025-08');
  assert.equal(await page.locator('#receipt-template').isDisabled(),true);
  assert.equal(await page.locator('#receipt-import').isDisabled(),true);
  await end.fill('2025-09');
  assert.deepEqual(await columns(),['2025.09']);
  await end.fill('2027-01');
  assert.ok(await end.evaluate(el=>el.clientWidth>120));
  assert.equal((await columns()).at(-1),'2027.01');
  await reset.click();
  assert.equal(await end.inputValue(),'2026-03');
  assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
  await page.setViewportSize({width:1440,height:900});
  await end.fill('2027-01');
  await level.selectOption('2');
  await choices.locator('input[value="享界"]').check();
  assert.equal(await end.inputValue(),'2027-01');
  const [template]=await Promise.all([page.waitForEvent('download'),page.locator('#receipt-template').click()]);
  assert.equal(template.suggestedFilename(),'计委决策量补录模板_二级计委_2025-09至2027-01.xlsx');
  const bytes=await fs.readFile(await template.path());
  const filled=await page.evaluate(data=>{
    const book=XLSX.read(new Uint8Array(data),{type:'array'}), sheet=book.Sheets[book.SheetNames[0]];
    const [headers,firstRow]=XLSX.utils.sheet_to_json(sheet,{header:1});
    XLSX.utils.sheet_add_aoa(sheet,[[0,null,null,null,123]],{origin:'D2'});
    XLSX.utils.sheet_add_aoa(sheet,[[45]],{origin:'T3'});
    return {headers,firstRow,file:XLSX.write(book,{bookType:'xlsx',type:'base64'})};
  },Array.from(bytes));
  assert.deepEqual(filled.headers,['品牌','车型','补录类型',...expectedMonths,'2027-01']);
  assert.deepEqual(filled.firstRow,['智界','R7 2026款','计委决策量']);
  await page.locator('#receipt-file').setInputFiles({name:'test.xlsx',mimeType:'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',buffer:Buffer.from(filled.file,'base64')});
  await page.locator('#receipt-preview tbody tr').first().waitFor();
  assert.ok(await start.isDisabled() && await end.isDisabled() && await level.isDisabled());
  assert.equal(await page.locator('#receipt-preview tbody tr').count(),3);
  assert.equal(posts.length,2,'Preview must not save');
  await page.locator('#receipt-save').click();
  await page.locator('.match-scores').waitFor();
  assert.equal(posts[2].kind,'committee');
  assert.equal(posts[2].generation_signature,'test-generation');
  assert.equal(posts[2].base_revision,12);
  assert.equal(posts[2].plan_start,'2025-09');
  assert.equal(posts[2].plan_end,'2027-01');
  assert.deepEqual(posts[2].committee,{level:2,meeting_date:'2025-11-09',period:'2025-10',meeting_no:1,
    scope:'brands',brands:['智界','享界']});
  assert.deepEqual(posts[2].changes.map(c=>[c.month,c.quantity]),[['2025-09',0],['2026-01',123],['2027-01',45]]);
  await open();
  await page.locator('#receipt-range').selectOption('rolling');
  assert.equal(await end.isVisible(),false);
  await start.fill('2025-10');
  assert.equal((await columns()).at(-1),'2026.04');
  assert.equal(await page.locator('#receipt-grid input[data-row="0"][data-col="4"]').inputValue(),'95');
  await page.locator('#receipt-range').selectOption('annual');
  assert.equal((await columns()).length,12);
  await status.selectOption('pending');
  await page.locator('#receipt-batch').fill('CSV批次');
  assert.equal(await page.locator('#receipt-source').count(),0);
  const rows=Array.from({length:52},(_,i)=>`智界,R7 2026款,${2022+Math.floor(i/12)}-${String(i%12+1).padStart(2,'0')},${i}`);
  const csv=Buffer.from(['品牌,车型,月份,实际入库量',...rows].join('\r\n'));
  await page.locator('#receipt-file').setInputFiles({name:'test.csv',mimeType:'text/csv',buffer:csv});
  const preview=page.locator('#receipt-preview');
  await preview.getByRole('button',{name:'下一页'}).click();
  assert.equal(await preview.locator('tbody tr:last-child td:last-child').textContent(),'51');
  await preview.getByRole('button',{name:'上一页'}).click();
  assert.equal(await preview.locator('tbody tr:first-child td:last-child').textContent(),'0');
  assert.equal(posts.length,3);
  await page.locator('#receipt-save').click();
  await page.locator('.match-scores').waitFor();
  assert.equal(posts[3].changes.length,52);
  assert.ok(posts[3].changes.every(row=>row.status==='pending'));
  assert.ok(posts[3].changes.every(row=>!('source' in row)));
  assert.equal(posts[3].changes.at(-1).batch,'CSV批次');

  await page.locator('[data-match-metric="scores"]').click();
  await open();
  await meeting.selectOption({index:1});
  assert.equal(await meeting.locator('option').count(),2,'One choice per active meeting');
  assert.equal(await page.locator('#receipt-day').inputValue(),'2025-11-09');
  assert.equal(await page.locator('#receipt-period').inputValue(),'2025-10');
  assert.equal(await start.inputValue(),'2025-09');
  assert.equal(await end.inputValue(),'2027-01');
  const saved=page.locator('#receipt-grid input[value]:not([value=""])');
  const reason=page.locator('#receipt-reason');
  await saved.first().waitFor();
  const blank=page.locator('#receipt-grid input[data-row="0"][data-col="2"]');
  const uncovered=page.locator('#receipt-grid input[data-row="1"][data-col="3"]');
  for (const width of [1440,390]) {
    await page.setViewportSize({width,height:850});
    assert.equal(await scope.inputValue(),'all');
    assert.deepEqual(await saved.evaluateAll(inputs=>inputs.map(input=>input.value)),['180','0','120']);
    assert.equal(await page.locator('#receipt-grid input[readonly]').count(),0);
    await first.fill('0');
    assert.ok(await reason.isVisible());
    assert.match(await page.locator('#receipt-count').innerText(),/更正 1 条 · 补录 0 条/);
    assert.ok(await page.locator('#receipt-number').isDisabled());
    assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
    await first.clear();
    await blank.focus();
    assert.equal(await first.inputValue(),'180');
    assert.ok(await reason.isHidden());
    assert.ok(await page.locator('#receipt-save').isDisabled());
    assert.ok(await blank.isEditable() && await uncovered.isEditable());
    for (const input of [blank,uncovered]) {
      assert.equal(await input.inputValue(),'');
      assert.equal(await input.evaluate(el=>el.placeholder),'—');
    }
    assert.ok(await page.locator('#receipt-template').isEnabled() && await page.locator('#receipt-import').isEnabled());
  }
  await blank.fill('200');
  await uncovered.fill('0');
  assert.match(await page.locator('#receipt-count').innerText(),/待保存 2 条/);
  assert.ok(await page.locator('#receipt-save').isEnabled());
  await blank.clear();
  await uncovered.clear();
  const [supplement]=await Promise.all([page.waitForEvent('download'),page.locator('#receipt-template').click()]);
  assert.equal(supplement.suggestedFilename(),'计委决策量补录模板_二级计委_2025-09至2027-01.xlsx');
  const [picker]=await Promise.all([page.waitForEvent('filechooser'),page.locator('#receipt-import').click()]);
  await picker.setFiles({name:'补录空格.csv',mimeType:'text/csv',
    buffer:Buffer.from('品牌,车型,2025-10,2025-11\r\n智界,R7 2026款,0,200')});
  await preview.locator('[data-existing]').first().waitFor();
  assert.deepEqual(await preview.locator('[data-existing]').allTextContents(),['0','—']);
  assert.match(await page.locator('#receipt-count').innerText(),/待保存 1 条/);
  await preview.getByRole('button',{name:'移除文件'}).click();
  await page.setViewportSize({width:1440,height:900});
  assert.ok(await page.locator('#receipt-save').isDisabled());
  await page.locator('#receipt-number').fill('1');
  assert.equal(await saved.count(),0);
  await page.locator('#receipt-number').fill('2');
  await saved.first().waitFor();
  await scope.selectOption('models');
  await choices.locator('input[value="智界|R7 2026款"]').check();
  assert.equal(await page.locator('#receipt-grid tbody tr').count(),1);
  assert.equal(await saved.count(),2);
  await page.setViewportSize({width:390,height:850});
  assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
  await paste('90\t0\t200');
  assert.equal(await page.locator('#receipt-grid input.changed').count(),2);
  assert.match(await page.locator('#receipt-count').innerText(),/更正 1 条 · 补录 1 条/);
  await paste('180\t0\t200');
  assert.equal(await page.locator('#receipt-grid input.changed').count(),1);
  await page.locator('#receipt-grid input.changed').first().fill('');
  const upload=qty=>page.locator('#receipt-file').setInputFiles({name:'补录.csv',mimeType:'text/csv',
    buffer:Buffer.from('品牌,车型,2025-09,2025-10,2025-11\r\n智界,R7 2026款,'+qty+',0,200')});
  await upload(99);
  await preview.locator('[data-existing]').first().waitFor();
  assert.equal(await preview.locator('[data-existing]').first().innerText(),'180');
  await page.locator('#receipt-save').click();
  assert.equal(posts.length,4,'A correction needs a reason');
  await reason.fill('按原件复核');
  page.once('dialog',dialog=>dialog.dismiss());
  await page.locator('#receipt-save').click();
  assert.equal(posts.length,4,'A cancelled correction must leave the preview intact');
  page.once('dialog',dialog=>dialog.accept());
  await page.locator('#receipt-save').click();
  await page.locator('.match-scores').waitFor();
  assert.equal(posts[4].reason,'按原件复核');
  assert.deepEqual(posts[4].changes,[{model_key:key,month:'2025-09',quantity:99,previous:180,decision_id:15},
    {model_key:key,month:'2025-11',quantity:200}]);
  assert.deepEqual(posts[4].committee,{level:2,meeting_date:'2025-11-09',period:'2025-10',
    meeting_no:2,scope:'models',model_keys:[key]});
  await page.locator('[data-match-metric="actuals"]').click();
  await open();
  await page.locator('#receipt-batch').fill('粘贴批次');
  assert.equal(await page.locator('#receipt-source').count(),0);
  assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
  await paste('12\t0');
  await page.locator('#receipt-save').click();
  await page.locator('.match-scores').waitFor();
  assert.deepEqual(posts[5].changes.map(row=>row.quantity),[12,0]);
  assert.ok(posts[5].changes.every(row=>!('source' in row)));
  await open();
  await page.locator('#receipt-batch').fill('Excel批次');
  const receiptFile=await page.evaluate(()=>{
    const book=XLSX.utils.book_new();
    XLSX.utils.book_append_sheet(book,XLSX.utils.aoa_to_sheet([
      ['品牌','车型','月份','实际入库量'],['智界','R7 2026款','2026-02',100]
    ]),'实际入库量');
    return XLSX.write(book,{bookType:'xlsx',type:'base64'});
  });
  await page.locator('#receipt-file').setInputFiles({name:'入库.xlsx',mimeType:'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',buffer:Buffer.from(receiptFile,'base64')});
  await preview.locator('tbody tr').first().waitFor();
  await page.locator('#receipt-save').click();
  await page.locator('.match-scores').waitFor();
  assert.deepEqual(posts[6].changes,[{model_key:key,month:'2026-02',quantity:100,status:'settled',revision:3,batch:'Excel批次'}]);
  await page.setViewportSize({width:1440,height:900});
  await page.locator('[data-match-metric="scores"]').click();
  await open();
  await meeting.selectOption({index:1});
  await saved.first().waitFor();
  await saved.nth(1).fill('42');
  await saved.nth(2).fill('0');
  await reason.fill('会议纪要');
  page.once('dialog',dialog=>dialog.accept());
  await page.locator('#receipt-save').click();
  await page.locator('.match-scores').waitFor();
  assert.deepEqual(posts[7].changes,[
    {model_key:key,month:'2025-10',previous:0,quantity:42,decision_id:16},
    {model_key:'享界|S9 2026款',month:'2025-11',previous:120,quantity:0,decision_id:16}
  ]);
  batch_amounts.push({decision_id:16,model_key:key,month:'2025-09',sop:170});
  await open();
  await meeting.selectOption({index:1});
  await saved.first().waitFor();
  assert.equal(await first.isEditable(),false);
  assert.match(await first.getAttribute('title'),/多条计委记录/);
  await upload(99);
  await preview.locator('[data-existing]').first().waitFor();
  assert.match(await page.locator('#receipt-warning').innerText(),/多条计委记录/);
  assert.ok(await page.locator('#receipt-save').isDisabled());
  await page.locator('#receipt-cancel').click();
  batch_amounts.pop();
  await openPage(page,'history');
  await page.locator('[data-committee-decision="15"]').waitFor();
  assert.match(await page.locator('[data-committee-decision="15"]').getAttribute('title'),/按车型 · 计划月份 2025-09—2027-01/);
}

async function checkLegacyMatching(page,state) {
  const month='2026-01', brand='智界', model='R7 2026款', model_key=brand+'|'+model;
  state.receipt_actuals=[{month,model_key,quantity:95,status:'settled',revision:1},
    {month:'2026-02',model_key,quantity:0,status:'settled',revision:1}];
  const decision={id:7,level:2,period:'2025-10',meeting_no:1,recorded_at:'2025-11-09T12:00:00+08:00',
    meeting_date:'2025-10-05',start_month:month,end_month:'2026-03'};
  let denied=false, reads=0;
  await page.route(origin+'/api/matching**',route=>{
    if(!new URL(route.request().url()).searchParams.has('year'))return route.fallback();
    return route.fulfill(denied ? {status:403,json:{error:'无权读取匹配率'}} :
      {status:400,json:{error:'月份格式必须为 YYYY-MM。'}});
  });
  await page.route(origin+'/api/committee-decisions',route=>{
    reads++;
    return route.fulfill({json:{items:[decision,{...decision,id:12,period:'2026-04',meeting_date:'2026-04-09',
      recorded_at:'2026-04-10T12:00:00+08:00'}]}});
  });
  await page.route(origin+'/api/committee-decisions/12',route=>route.fulfill({json:{
    products:[{id:'x',brand,model}],plans:[{product_id:'x',month,sop:900,actual_receipt:900}],
    amounts:[{month,model_key,brand,model,sop:900}]
  }}));
  await page.route(origin+'/api/committee-decisions/7',route=>route.fulfill({json:{
    decision,amounts:[month,'2026-02','2026-03'].map(month=>({month,model_key,brand,model,sop:100}))
  }}));
  await page.reload();
  await page.locator('#brand-filter').selectOption(brand);
  await openPage(page,'matching');
  const tab=page.locator('.sub-nav [data-page="matching"]');
  await page.getByText('2027年',{exact:true}).waitFor();
  await page.getByRole('button',{name:'上一年'}).click();
  const january=page.locator('.match-scores [data-month="2026-01"]');
  await january.first().waitFor();
  assert.deepEqual(await january.allTextContents(),['95.0%','95.0%','95.0%']);
  assert.equal(await page.locator('.match-total [data-month]').count(),12);
  assert.equal(await page.locator('.match-total [data-month="2026-02"]').innerText(),'0.0%');
  assert.equal(await page.locator('.match-total [data-month="2026-03"]').innerText(),'—');
  assert.equal(await page.locator('.match-total .match-sum').innerText(),'95.0%');
  await page.locator('[data-match-metric="weeks"]').click();
  assert.equal(await page.locator('.match-weeks tbody tr').first().locator('td').first().innerText(),'100');
  assert.equal(await page.locator('.match-weeks tbody .match-second').last().innerText(),'2026/12/28');
  const afterReceipt=page.locator('.match-weeks tbody tr').filter({hasText:'2026/04/13'});
  assert.equal(await afterReceipt.locator('td').first().innerText(),'100');
  assert.equal(await afterReceipt.locator('[data-match-decision="12"]').count(),0);
  assert.match(await page.locator('.match-weeks [data-match-decision]').first().innerText(),/2025\/10\/05 · 二级计委/);
  await page.locator('[data-match-metric="scores"]').click();
  const request=page.waitForRequest(req=>new URL(req.url()).pathname==='/api/matching');
  await page.locator('.match-model [data-month="2026-01"]').click();
  assert.deepEqual(Object.fromEntries(new URL((await request).url()).searchParams),{month,brand,model});
  await page.locator('.match-detail').waitFor();
  assert.equal(await page.locator('.match-detail tbody tr').count(),14);
  await page.getByRole('dialog').press('Escape');
  await page.locator('#brand-filter').selectOption('');
  await page.locator('.match-scores .match-model[data-brand="享界"]').first().waitFor();
  assert.equal(await page.locator('.match-total [data-month="2026-01"]').innerText(),'—');
  await page.locator('[data-match-metric="actuals"]').click();
  const receipts=page.locator('.match-scores .match-total');
  assert.deepEqual((await receipts.locator('[data-month]').allTextContents()).slice(0,3),['95','0','—']);
  assert.equal(await receipts.locator('.match-sum').innerText(),'95');
  assert.equal(await receipts.locator('.match-partial').count(),2);
  assert.match(await receipts.locator('.match-partial').first().getAttribute('title'),/已录入 1\/\d+ 个车型/);
  await page.locator('[data-match-metric="weeks"]').click();
  const first=page.locator('.match-weeks tbody tr').first();
  assert.equal(await first.locator('td').first().innerText(),'100');
  assert.equal(await first.locator('.match-partial').count(),3);
  assert.equal(await first.locator('.match-sum').innerText(),'300');
  denied=true;
  await tab.click();
  assert.match(await page.locator('main [role="alert"]').innerText(),/无权读取匹配率/);
  assert.equal(reads,3,'Only legacy month validation may trigger the committee fallback');
}

async function checkStickyHeaders(page, state) {
  for(let i=0;i<20;i++) {
    const model='R'+(10+i);
    state.products.push({...state.products[0],id:'scroll-'+i,model,catalog_model:model,generation:'智界 '+model});
  }
  await page.goto(origin+'/');
  for(const width of [1440,390]) {
    await page.setViewportSize({width,height:760});
    for(const [key,selector] of [['matching','.match-weeks'],['planning','.plan-table'],['option-split','.option-sheet .plan-table']]) {
      await openPage(page,key);
      if(key==='matching')await page.locator('[data-match-metric="weeks"]').click();
      const table=page.locator('#app '+selector).first();
      await table.waitFor();
      const result=await table.evaluate(async table=>{
        const box=table.closest('.table-scroll'), nav=document.querySelector('.app-header');
        const paint=()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(()=>resolve())));
        const top=el=>el.getBoundingClientRect().top;
        const first=table.querySelector('tbody tr'), start=top(first);
        const headerStart=top(table.tHead.rows[0].cells[0]);
        const period=nav.querySelector('#range-filter, #option-range, .match-year');
        const control=period?.offsetWidth ? period : nav.querySelector('#tools-btn');
        const periodStart=top(control);
        window.scrollTo(0,document.body.scrollHeight);
        box.scrollTo(180,box.scrollHeight);
        await paint();
        const edge=Math.max(nav.getBoundingClientRect().bottom,top(box));
        const pinned=[...table.tHead.rows[0].cells].every(cell=>Math.abs(top(cell)-edge)<1);
        const moved=top(first)<start-100;
        const fixedFilter=!!period && control.offsetWidth>0 && Math.abs(periodStart-top(control))<1;
        window.scrollTo(0,0);
        box.scrollTo(0,0);
        await paint();
        return {moved,pinned,fixedFilter,restored:Math.abs(top(table.tHead.rows[0].cells[0])-headerStart)<1};
      });
      assert.deepEqual(result,{moved:true,pinned:true,fixedFilter:true,restored:true},key+' at '+width+'px');
      const pane=table.locator('..');
      const track=await pane.evaluate(box=>{
        const pan=box.querySelector('.table-pan'), rect=(pan||box).getBoundingClientRect();
        const max=box.scrollWidth-box.clientWidth;
        return {max,visible:rect.bottom<=innerHeight && (!!pan||box.offsetHeight-box.clientHeight>2),
          x:rect.left+box.clientWidth**2/box.scrollWidth/2,y:rect.bottom-(pan?7:5),end:rect.left+box.clientWidth-2};
      });
      if(track.max<=0){
        assert.equal(await pane.locator('.table-pan').count(),0);
        continue;
      }
      assert.ok(track.visible,key+' horizontal scrollbar must be reachable before vertical scrolling');
      if(key==='planning'){
        await page.mouse.move(track.x,track.y);
        await page.mouse.down();
        await page.mouse.move(track.end,track.y,{steps:6});
        await page.mouse.up();
        assert.deepEqual(await pane.evaluate(box=>[box.scrollLeft,box.scrollTop,window.scrollY]),[track.max,0,0]);
      }
    }
  }
  // The narrow archive stacks the selector and the table, below the viewport edge.
  await openPage(page,'history');
  const archive=page.locator('#snapshot-detail .table-scroll').first();
  await archive.waitFor();
  await page.waitForFunction(()=>{
    const box=document.querySelector('#snapshot-detail .table-scroll');
    const pan=box?.querySelector('.table-pan');
    return pan && pan.getBoundingClientRect().bottom<=innerHeight && Number(pan.max)===box.scrollWidth-box.clientWidth;
  },null,{timeout:3000});
  await archive.evaluate(box=>{box.scrollLeft=box.scrollWidth;});
  await page.waitForFunction(()=>{
    const box=document.querySelector('#snapshot-detail .table-scroll');
    return box.scrollLeft>0 && Number(box.querySelector('.table-pan').value)===box.scrollLeft;
  },null,{timeout:3000});
}

async function checkSaveAndImport(page,apiPaths){
  let saves=0;
  await page.route('**/api/plans/batch-edit',route=>{
    saves++;
    return route.fulfill({status:500,json:{error:'模拟保存异常'}});
  });
  await page.locator('[data-action="bulk-plan"]').click();
  await page.locator('.model-row input[data-grid-month="2026-10"]').first().fill('220');
  await page.locator('[data-action="grid-save"]').click();
  const exit=page.getByRole('button',{name:'退出并核对'});
  await exit.waitFor();
  const fail=route=>route.fulfill({status:503,json:{error:'模拟读取异常'}});
  await page.route('**/api/state',fail);
  page.once('dialog',prompt=>prompt.accept());
  await exit.click();
  await page.getByText('未能核对保存结果',{exact:false}).waitFor();
  assert.equal(await page.locator('.model-row input[data-grid-month="2026-10"]').first().inputValue(),'220');
  await page.unroute('**/api/state',fail);
  page.once('dialog',prompt=>prompt.accept());
  await exit.click();
  await page.locator('[data-action="bulk-plan"]').waitFor();
  assert.equal(saves,1);

  // Keep recognition pending until cancellation. No OCR assets or real clipboard needed.
  await page.evaluate(()=>{
    window.Worker=class {
      postMessage(message){if(message.type==='abort')window.cancelled=true;else window.started=true;}
      terminate(){window.stopped=true;}
    };
  });
  await page.locator('[data-page=reconcile]').click();
  await page.locator('[data-rec=import]').click();
  await page.locator('[data-import-kind=image]').click();
  await page.evaluate(()=>{
    const data=new DataTransfer();
    data.items.add(new File(['mock'],'demo.png',{type:'image/png'}));
    document.activeElement.dispatchEvent(new ClipboardEvent('paste',{clipboardData:data,bubbles:true,cancelable:true}));
  });
  await page.locator('[data-reconcile-import] [type=submit]:enabled').click();
  await page.waitForFunction(()=>window.started);
  assert.equal(await page.locator('[data-import-command=close]').isEnabled(),true);
  await page.keyboard.press('Escape');
  await page.waitForFunction(()=>window.cancelled&&window.stopped);
  assert.equal(apiPaths.some(url=>url.endsWith('/import')),false);
}

async function main() {
  await fs.mkdir(out,{recursive:true});
  let state=fixture(),failure='',savedRequests=[],exportRequest=null,stateRequests=0,loseResponse=false;
  const mainAccount='CORP\\BrowserTest', otherAccount='CORP\\OtherTester';
  let sessionAccount=mainAccount, viewSequence=0, modelAdminEnabled=true;
  const viewsByAccount=new Map(), viewRequests=[];
  const personalViews=()=>{
    if(!viewsByAccount.has(sessionAccount))viewsByAccount.set(sessionAccount,{views:[],active:''});
    return viewsByAccount.get(sessionAccount);
  };
  const apiPaths=[],catalogRequests=[];
  const completed=new Map();
  const browser=await chromium.launch({headless:true,channel:'msedge'});
  let page;
  try {
    page=await browser.newPage({viewport:{width:1440,height:1000}});const errors=[];
    page.on('pageerror',error=>errors.push(error.message));
    await page.addInitScript(()=>localStorage.setItem('sop-owner','浏览器测试'));
    const routeApp=async route=>{
      const url=new URL(route.request().url());
      if(url.pathname.startsWith('/api/'))apiPaths.push(url.pathname);
      if(url.pathname==='/api/session')return route.fulfill({json:{mode:'console',user:sessionAccount,canWrite:true,canManageModels:modelAdminEnabled&&sessionAccount===mainAccount}});
      if(url.pathname==='/api/option-mix')return route.fulfill({json:{
        source_file:'fixture',latest_date:'2026-10-28',covered_days:28,rows:[{
          generation:'智界 R7 2026款',dimension:'外观',option:'蓝',share:1,share_display:'100%',
          is_vehicle_option:true,source_cell:'R7'
        }]
      }});
      if(url.pathname==='/api/matching')return route.fulfill({json:matchingFixture(url.searchParams)});
      if(url.pathname==='/api/reconcile')return route.fulfill({json:{rounds:[],snapshots:[],current_month:state.current_month}});
      if(url.pathname==='/api/reconcile/workspace')return route.fulfill({json:{id:'workspace',months:[],sources:[],records:[],targets:[],metrics:{},result:{groups:[],issues:[]}}});
      if(url.pathname==='/api/backups/status')return route.fulfill({json:{ready:3,total:3}});
      if(url.pathname==='/api/compare'){
        assert.equal(url.searchParams.get('left'),'1');
        assert.equal(url.searchParams.get('right'),'2');
        return route.fulfill({json:{items:[
          {product_id:'x',month:'2026-10',label_before:'旧款',label_after:'新款',changed_fields:['forecast','actual_receipt','owner','reason','notes'],
            forecast_before:0,forecast_after:100,actual_receipt_before:50,actual_receipt_after:0,
            owner_before:'甲',owner_after:'乙',reason_before:'原原因',reason_after:'新原因',notes_before:'',notes_after:'<已复核>'},
          {product_id:'b',month:'2026-11',label_before:'历史版本',changed_fields:['sop'],sop_before:null,sop_after:0},
        ]}});
      }
      if(url.pathname.startsWith('/api/snapshots')){
        const items=[3,2,1].map(id=>({id,kind:'manual',label:'测试快照'+id,business_date:'2026-10-2'+id,
          cutoff_at:'2026-10-2'+id+'T08:00:00+08:00',excel_backup:{status:'ready'}}));
        const snapshot=items.find(item=>url.pathname==='/api/snapshots/'+item.id);
        return route.fulfill({json:snapshot?{snapshot,products:state.products,plans:state.plans}:{items}});
      }
      if(url.pathname==='/api/operations'){
        assert.equal(route.request().method(),'GET');
        return route.fulfill({json:{items:[{
          recorded_at:'2026-10-28T10:00:00+08:00',owner:mainAccount,entity:'plan',action:'修改SOP计划',
          subject:'智界 R7 2026款',month:'2026-10',detail:'SOP计划量 100 → 200',reason:'月度调整',
        }],next_cursor:null,remaining_pages:1}});
      }
      if(url.pathname==='/api/user-views'){
        const record=personalViews();
        const shared=()=>({active:record.active,views:[...viewsByAccount].flatMap(([owner,account])=>
          account.views.map(v=>({...v,owner,owned:owner===sessionAccount}))).sort((a,b)=>Number(b.owned)-Number(a.owned))});
        if(route.request().method()==='GET')return route.fulfill({json:shared()});
        const request=route.request().postDataJSON();
        viewRequests.push({account:sessionAccount,request});
        if(request.action==='save'||request.action==='copy'){
          const existing=record.views.find(view=>view.name===request.name);
          if(request.action==='copy'&&existing)return route.fulfill({status:400,json:{error:'同名视图'}});
          const view=existing||{id:String(++viewSequence),name:request.name};
          view.config=request.config;
          if(!existing)record.views.push(view);
          record.active=view.id;
        }else if(request.action==='select'||request.action==='delete'){
          const allowed=request.action==='delete'?record.views:shared().views;
          if((request.id||request.action==='delete')&&!allowed.some(view=>view.id===request.id)){
            return route.fulfill({status:404,json:{error:'视图不存在'}});
          }
          if(request.action==='select')record.active=request.id;
          else{
            record.views=record.views.filter(view=>view.id!==request.id);
            for(const choice of viewsByAccount.values())if(choice.active===request.id)choice.active='';
          }
        }else if(request.action==='import'){
          let imported=0;
          for(const item of request.views){
            if(record.views.some(view=>view.name===item.name))continue;
            record.views.push({id:String(++viewSequence),name:item.name,config:item.config});
            imported++;
          }
          const chosen=request.views.find(view=>view.id===request.active);
          if(chosen&&!record.active)record.active=record.views.find(view=>view.name===chosen.name).id;
          return route.fulfill({json:{...shared(),imported}});
        }else{
          return route.fulfill({status:400,json:{error:'未知视图操作'}});
        }
        return route.fulfill({json:shared()});
      }
      if(url.pathname==='/api/state'){stateRequests++;return route.fulfill({json:state});}
      if(url.pathname==='/api/status')return route.fulfill({json:{status:'absent',generation_view:state.generation_view,data_revision:state.data_revision}});
      if(url.pathname==='/api/settings') {
        state=fixture(route.request().postDataJSON().generation_mode);
        return route.fulfill({json:{ok:true,settings:state.settings}});
      }
      if(url.pathname==='/api/products'){
        const request=route.request().postDataJSON();catalogRequests.push(request);
        for(const change of request.changes){
          const product=state.products.find(p=>p.id===change.id);
          product.active=change.active;product.revision++;
        }
        return route.fulfill({json:{ok:true}});
      }
      if(url.pathname==='/api/plans/batch-edit') {
        const request=route.request().postDataJSON();savedRequests.push(request);
        if(failure)return route.fulfill({status:409,json:{error:failure}});
        if(completed.has(request.request_id))return route.fulfill({json:completed.get(request.request_id)});
        for(const change of request.changes||[]) {
          let row=state.plans.find(p=>p.product_id===change.product_id&&p.month===change.month);
          if(!row){row={product_id:change.product_id,month:change.month,forecast:null,revision:0};state.plans.push(row);}
          row.sop=change.sop;row.revision++;
        }
        for(const change of request.catalog_changes||[])Object.assign(state.products.find(p=>p.id===change.id),change);
        if(request.model_deletions){
          const ids=new Set(request.model_deletions.flat().map(p=>p.id));
          state.products=state.products.filter(p=>!ids.has(p.id));
          state.plans=state.plans.filter(p=>!ids.has(p.product_id));
        }
        const entry_ids={};
        for(const entry of request.entries||[]) {
          const id='created-'+entry.client_id;entry_ids[entry.client_id]=id;
          state.products.push({...entry,id,active:true,revision:1,start_month:'2026-10'});
          for(const plan of entry.plans||[])state.plans.push({...plan,product_id:id,forecast:null,revision:1});
        }
        const result={ok:true,entry_ids,created_count:(request.entries||[]).length,saved_count:(request.changes||[]).length,
          deleted_model_count:request.model_deletions?.length||0};
        completed.set(request.request_id,result);
        if(loseResponse){loseResponse=false;return route.abort('connectionreset');}
        return route.fulfill({json:result});
      }
      if(url.pathname==='/api/plans/export-xlsx') {
        exportRequest=route.request().postDataJSON();
        return route.fulfill({body:Buffer.from('PKtest'),contentType:'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'});
      }
      if(url.pathname.startsWith('/api/'))throw new Error('Unexpected API: '+url.pathname);
      if(url.pathname==='/toolbar-fixture') return route.fulfill({contentType:'text/html',
        body:'<meta charset="utf-8"><style>*{box-sizing:border-box}body{margin:0}iframe{display:block;width:100vw;height:100vh;border:0}</style><iframe title="SOP" src="/"></iframe>'});
      const name=url.pathname==='/'?'index.html':url.pathname.slice(1);
      const contentType=(name.endsWith('.js')||name.endsWith('.mjs'))?'application/javascript':name.endsWith('.css')?'text/css':name.endsWith('.svg')?'image/svg+xml':name.endsWith('.png')?'image/png':name.endsWith('.ico')?'image/x-icon':'text/html';
      return route.fulfill({body:await fs.readFile(path.join(root,'web',name)),contentType});
    };
    await page.route(`${origin}/**`,routeApp);
    if(process.argv.includes('--check-save-and-import')){
      await page.goto(origin+'/');
      await checkSaveAndImport(page,apiPaths);
      assert.deepEqual(errors,[]);
      console.log('PASS: save reconciliation, clipboard paste and OCR cancellation.');
      return;
    }
    if(process.argv.includes('--check-committee-comparison')){
      await checkCommitteeComparison(page,state);
      assert.deepEqual(errors,[]);
      console.log('同次计委决策核对桌面及窄屏验收通过');
      return;
    }
    if(process.argv.includes('--check-sticky-headers')) {
      await checkStickyHeaders(page,state);
      assert.deepEqual(errors,[]);
      console.log('PASS: desktop and narrow table headers and horizontal scrolling without scrolling to the bottom.');
      return;
    }
    if(process.argv.includes('--check-toolbar') || process.argv.includes('--update-toolbar')) {
      const update=process.argv.includes('--update-toolbar');
      const baseline=path.join(out,'toolbar-baseline');
      if(update)await fs.mkdir(baseline,{recursive:true});
      await page.goto(origin+'/toolbar-fixture');
      await page.evaluate(account => document.querySelector('iframe').contentWindow.postMessage(
        {account,roleCode:'test',roleName:'验收'},location.origin),mainAccount);
      const frame=page.frameLocator('iframe');
      for(const width of [1440,1000]) {
        await page.setViewportSize({width,height:900});
        for(const mode of ['browse','edit']) {
          const action=frame.locator('[data-action="bulk-plan"]');
          await action.waitFor();
          if(mode==='edit')await action.click();
          const filename='toolbar-'+width+'-'+mode+'.png';
          const image=await frame.locator('.header-actions').screenshot({animations:'disabled',caret:'hide'});
          if(update)await fs.writeFile(path.join(baseline,filename),image);
          else {
            const expected=await fs.readFile(path.join(baseline,filename));
            if(!expected.equals(image)){
              await fs.writeFile(path.join(out,filename),image);
              throw new Error('工具栏与本机基准不同：'+filename);
            }
          }
          if(mode==='edit')await frame.locator('[data-action="grid-cancel"]').click();
        }
      }
      console.log(update?'已生成四份工具栏基准图':'四份工具栏基准图一致');
      return;
    }
    await page.goto(origin+'/');
    if(process.argv.includes('--check-page-tools')){
      await checkModuleControls(page);
      assert.deepEqual(errors,[]);
      console.log('PASS: desktop title bars, narrow filter popovers and cross-page scope.');
      return;
    }
    if(process.argv.includes('--check-annual-matching')){
      await checkAnnualMatching(page);
      await checkHistoryEntry(page,state);
      await checkLegacyMatching(page,state);
      assert.deepEqual(errors,[]);
      console.log('PASS: desktop and narrow annual matching, weekly matrix, monthly drill-down, receipt defaults and CSV exports.');
      return;
    }
    if(process.argv.includes('--check-history-sop')){
      for(const width of [1440,390]){
        state=fixture();
        state.plans.push({product_id:'x',month:'2026-08',sop:12,revision:1});
        state.receipt_actuals=[
          {model_key:'智界|R7 2026款',month:'2026-08',quantity:0,status:'settled',revision:5},
          {model_key:'智界|R7 2026款',month:'2026-09',quantity:88,status:'pending',revision:7},
          {model_key:'智界|R7 2026款',month:'2026-10',quantity:77,status:'settled',revision:9},
        ];
        state.version_receipt_actuals=[{product_id:'x',month:'2026-08',quantity:7,status:'corrected',revision:3}];
        await page.setViewportSize({width,height:900});
        await page.reload();
        const model=page.locator('[data-expand="智界|R7 2026款"]');
        await model.waitFor();
        const modelSop=model.locator('xpath=ancestor::tr/following-sibling::tr[1]');
        assert.equal(await page.locator('tr[data-plan-metric="receipt"]').count(),0,'SOP table contains no distinct receipt metric row');
        const amount=(row,index)=>row.locator('.sop-cell').nth(index).innerText();
        assert.equal(await amount(modelSop,3),'0');   // M-2 settled actual, including an explicit zero.
        assert.equal(await amount(modelSop,4),'—');   // Pending has no effect.
        assert.equal(await amount(modelSop,5),'20');  // The current month still shows SOP.
        assert.equal(await modelSop.locator('[data-plan-year="2026"]').innerText(),'20');
        // Historical zone uses one uniform cool gray; pending receipts are marked distinctly; total uses warm ivory.
        const pendingCell=modelSop.locator('.sop-cell').nth(4);
        assert.ok(await pendingCell.evaluate(el=>el.classList.contains('receipt-pending')));
        const colors=await modelSop.evaluate(row=>{
          const lock=row.previousElementSibling.querySelector('.history-cell.past-month');
          const settled=row.querySelectorAll('.sop-cell')[3];
          const pending=row.querySelectorAll('.sop-cell')[4];
          const total=row.querySelector('.annual-total');
          return {
            lock:getComputedStyle(lock).backgroundColor,
            settled:getComputedStyle(settled).backgroundColor,
            pending:getComputedStyle(pending).backgroundColor,
            pendingColor:getComputedStyle(pending).color,
            total:getComputedStyle(total).backgroundColor,
          };
        });
        assert.equal(colors.lock,'rgb(243, 246, 250)');
        assert.equal(colors.settled,'rgb(243, 246, 250)');
        assert.equal(colors.pending,'rgb(243, 246, 250)');
        assert.equal(colors.pendingColor,'rgb(180, 83, 9)');
        assert.equal(colors.total,'rgb(253, 249, 238)');
        const brandSop=page.locator('tr.group-row[data-plan-metric="sop"]').first();
        assert.equal(await amount(brandSop,3),'0');
        await model.click();
        const version=page.locator('tr[data-version="x"][data-plan-metric="sop"]');
        assert.equal(await amount(version,3),'7');
        assert.equal(await amount(page.locator('tr[data-version="x2"][data-plan-metric="sop"]'),3),'—');
        await page.locator('#scope-model-search').fill('Pro');
        await modelSop.getByText('7',{exact:true}).first().waitFor();
        assert.equal(await amount(modelSop,3),'7');
        await page.locator('#scope-model-search').fill('');
        await page.locator('#scope-model-search').press('Escape');
        assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
      }
      console.log('PASS: settled historical actual on the SOP row, filtered versions and totals on desktop and narrow screens.');
      return;
    }
    if(process.argv.includes('--check-model-admin')){
      const key='享界|S9 2026款';
      for(const width of [1440,390]){
        state=fixture();state.products.push({...state.products.find(p=>p.id==='b'),id:'inactive',version:'已停产',active:false});
        state.plans.push({product_id:'a',month:'2027-12',sop:17,revision:7});
        await page.setViewportSize({width,height:900});
        await page.locator('[data-action="bulk-plan"]').waitFor();
        for(const admin of [false,true]){
          modelAdminEnabled=admin;
          const previousSessionCount=apiPaths.filter(path=>path==='/api/session').length;
          await page.locator('#refresh-btn').click();
          await page.waitForFunction(expected=>!startupRequest && access.canManageModels===expected,admin,{timeout:5000});
          assert.equal(apiPaths.filter(path=>path==='/api/session').length,previousSessionCount+1);
          await page.locator('[data-action="bulk-plan"]').click();
          const rename=page.locator(`[data-grid-group="${key}"][data-grid-group-field="model"]`);
          const sessionsWhileEditing=apiPaths.filter(path=>path==='/api/session').length;
          assert.equal(await page.locator('#refresh-btn').isVisible(),false);
          await page.locator('#refresh-btn').evaluate(button=>button.click());
          assert.equal(apiPaths.filter(path=>path==='/api/session').length,sessionsWhileEditing);
          assert.equal(await page.locator('[data-grid-remove-model],[data-grid-choose-model],[data-grid-add-brand],[data-action=grid-add]').count(),0);
          assert.equal(await rename.count(),0);
          assert.equal(await page.locator('[data-grid-edit-model],[data-grid-group-field]').count(),0);
          assert.equal(await page.locator(`[data-expand="${key}"]`).isEnabled(),true);
          await page.locator('[data-action="grid-cancel"]').click();
          if(await page.locator('#tools-btn').isVisible())await page.locator('#tools-btn').click();
          await page.getByRole('button',{name:'车型设置',exact:true}).click();
          const catalog=page.locator('#catalog-manager');
          assert.equal(await catalog.getByRole('button',{name:'车型改名'}).count(),admin?1:0);
          const direct=catalog.getByRole('button',{name:'删除车型 享界 S9 2026款'});
          assert.equal(await direct.count(),admin?1:0);
          if(!admin){
            assert.equal(await catalog.locator('[data-catalog-delete]').count(),0);
            await catalog.locator('[data-catalog-edit="old"]').click();
            assert.equal(await page.locator('#catalog-active').isDisabled(),true);
            await page.getByRole('button',{name:'返回目录'}).click();
            await catalog.locator('[data-catalog-edit="x"]').click();
            await page.locator('#catalog-active').selectOption('inactive');
            await page.locator('#catalog-form button[type=submit]').click();
            await catalog.waitFor();
            assert.deepEqual(catalogRequests.at(-1).changes.map(c=>[c.id,c.active,c.plan_revisions]),[['x',false,{'2026-10':1}]]);
            assert.equal(state.products.find(p=>p.id==='x2').active,true);
          }
          await catalog.locator('#catalog-search').fill('Ultra');
          assert.equal(await catalog.locator('tbody tr').count(),1);
          const retire=catalog.getByRole('button',{name:'停用车型 享界 S9 2026款'});
          assert.equal(await retire.count(),admin?1:0);
          if(admin){
            const before=catalogRequests.length;
            await retire.click();
            const confirm=page.locator('#retire-catalog-model');
            assert.match(await confirm.innerText(),/享界 S9 2026款/);
            await confirm.getByRole('button',{name:'取消'}).click();
            assert.equal(catalogRequests.length,before);
            await catalog.locator('#catalog-search').fill('Ultra');
            await retire.click();
            await confirm.getByRole('button',{name:'确认停用'}).click();
            await catalog.waitFor();
            assert.deepEqual(catalogRequests.at(-1).model_groups.map(group=>group.sort()),[['a','b','inactive']]);
            assert.deepEqual(catalogRequests.at(-1).changes.map(c=>c.id).sort(),['a','b','inactive']);
            const hidden=catalogRequests.at(-1).changes.find(c=>c.id==='a');
            assert.equal(hidden.plan_revisions['2027-12'],7);
            assert.ok(catalogRequests.at(-1).changes.every(c=>c.active===false&&c.revision===1));
            assert.equal(state.products.find(p=>p.id==='old').active,true);
            assert.equal(await retire.count(),0);
            // An inactive year remains deletable. Cancel never writes.
            const savedBefore=savedRequests.length;
            await direct.click();
            const deletion=page.locator('#delete-catalog-model');
            assert.match(await deletion.innerText(),/享界 S9 2026款/);
            await deletion.getByRole('button',{name:'取消'}).click();
            assert.equal(savedRequests.length,savedBefore);

            // Search matches one version, but deletion must submit the full year, including inactive versions.
            await catalog.locator('#catalog-search').fill('Plus');
            assert.equal(await catalog.locator('tbody tr').count(),1);
            const removeR7=catalog.getByRole('button',{name:'删除车型 智界 R7 2026款'});
            await removeR7.click();
            failure='数据已更新，请刷新后重新确认要删除的车型。';
            const submit=deletion.getByRole('button',{name:'确认删除'});
            await submit.click();
            await deletion.getByRole('alert').filter({hasText:failure}).waitFor();
            assert.ok(state.products.some(p=>p.id==='x'));
            failure='';
            await deletion.getByRole('button',{name:'取消'}).click();
            await removeR7.click();
            await submit.click();
            await catalog.waitFor();
            const deleted=savedRequests.at(-1);
            assert.equal(deleted.data_revision,'fixture-1');
            assert.deepEqual(deleted.model_deletions.map(group=>group.map(p=>p.id).sort()),[['x','x2']]);
            assert.equal(await removeR7.count(),0);
            assert.equal(await direct.count(),1);
          }
          if(admin){
            await direct.click();
            await page.locator('#delete-catalog-model button[type=submit]').click();
            await catalog.waitFor();
            assert.equal(savedRequests.at(-1).data_revision,'fixture-1');
            assert.deepEqual(savedRequests.at(-1).model_deletions[0].map(p=>p.id).sort(),['a','b','inactive']);
            assert.ok(savedRequests.at(-1).model_deletions[0].every(p=>p.revision===2));
            assert.equal(state.products.some(p=>p.id==='old'),true);
            assert.equal(state.products.some(p=>p.id==='a'),false);
          }
          const title=admin?'待定 2028款':'未来 2028款';
          await catalog.locator('[data-action="new-model"]').click();
          await page.locator('#catalog-brand').fill('智界');
          await page.locator('#catalog-model').fill(title);
          const names=page.locator('#catalog-versions input');
          const before=savedRequests.length;
          if(!admin){
            await names.first().fill('纯电 Max');
            await page.locator('#catalog-add-version').click();
            await names.last().fill('纯电 Max');
            await page.locator('#catalog-form button[type=submit]').click();
            assert.match(await page.locator('#catalog-error').innerText(),/重复/);
            assert.equal(savedRequests.length,before);
            await names.last().fill('');
            await names.last().evaluate(input=>{
              const clipboardData=new DataTransfer();
              clipboardData.setData('text/plain','增程 Max\r\n纯电 Pro');
              input.dispatchEvent(new ClipboardEvent('paste',{bubbles:true,cancelable:true,clipboardData}));
            });
            assert.equal(await names.count(),3);
            await page.locator('.catalog-version-row button').last().click();
          }
          assert.equal(await page.locator('#catalog-form').evaluate(el=>el.scrollWidth<=el.clientWidth+1),true);
          await page.locator('#catalog-form button[type=submit]').click();
          await catalog.waitFor();
          const entries=savedRequests.at(-1).entries;
          assert.equal(savedRequests.length,before+1);
          assert.equal(entries[0].plan_level,'model');
          assert.deepEqual(entries.slice(1).map(p=>p.version),admin?[]:['纯电 Max','增程 Max']);
          assert.ok(entries.every(p=>p.model===title&&p.brand==='智界'));
          assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);
          await catalog.getByRole('button',{name:'关闭',exact:true}).click();
        }
      }
      assert.deepEqual(errors,[]);
      console.log('PASS: desktop/narrow model settings, optional and multiple versions, admin deletion, conflicts and member permissions.');
      return;
    }
    if(process.argv.includes('--check-history-archive')){
      state.committee={amounts:[]};
      await page.goto(origin+'/');
      await checkArchiveHeight(page,{id:1,level:2,period:'2026-10',meeting_no:1,meeting_date:'2026-10-20',
        recorded_at:'2026-10-22T08:00:00+08:00',scope:'all',model_count:2,owner:'测试1'});
      assert.deepEqual(errors,[]);
      console.log('历史快照布局与筛选验收通过');
      return;
    }
    if(process.argv.includes('--check-snapshot-comparison')){
      await page.locator('.top-nav').getByRole('button',{name:'历史快照',exact:true}).click();
      for(const width of [1440,375]){
        await page.setViewportSize({width,height:900});
        await checkSnapshotComparison(page);
      }
      assert.deepEqual(errors,[]);
      console.log('历史快照比较验收通过');
      return;
    }
    if(!origin.includes('127.0.0.1')) {
      assert.equal(await page.evaluate(()=>window.isSecureContext),false,'Use real insecure HTTP browser semantics');
      assert.equal(await page.evaluate(()=>typeof crypto.randomUUID),'undefined','Exercise UUID fallback without the native method');
    }
    await page.locator('[data-action="bulk-plan"]').waitFor();
    assert.equal(await page.locator('[data-action="bulk-plan"]').count(),1,'Direct webpage maintenance has one clear entry');
    assert.equal(await page.locator('[data-action="bulk-plan"]').innerText(),'维护');
    assert.equal(await page.locator('[data-action="import-plan"]').count(),0);
    await page.locator('[data-action="bulk-plan"]').click();
    assert.ok(await page.locator('[data-action="plan-template"]').isVisible());
    await page.locator('[data-action="import-plan"]').click();
    await page.locator('#import-plan-file').waitFor();
    await page.keyboard.press('Escape');
    await page.locator('[data-action="grid-cancel"]').click();
    assert.equal(await page.locator('[data-action="export-plan"]').innerText(),'导出');
    assert.equal(await page.locator('[data-action="bulk-plan"]').isEnabled(),true);
    assert.ok(await page.locator('[data-action="bulk-plan"]').evaluate(el=>el.classList.contains('primary')));
    assert.equal(await page.locator('[data-action="open-workbook"],#target-filter,[data-action="view-panel"]').count(),0);
    await checkModuleControls(page);
    const operationsTab=page.getByRole('button',{name:'操作记录',exact:true});
    assert.equal(await page.getByRole('button',{name:'数据与规则',exact:true}).count(),0);
    await operationsTab.click();
    await page.getByText("第 1 页 / 共 1 页",{exact:true}).waitFor();
    const recordRow=page.getByRole('row').filter({hasText:'SOP计划量 100 → 200'});
    await recordRow.waitFor();
    assert.ok((await recordRow.innerText()).includes(mainAccount));
    assert.ok((await recordRow.innerText()).includes('智界 R7 2026款'));
    assert.equal(await page.locator('#scope-filters').isVisible(),false);
    await page.screenshot({path:path.join(out,'controls-operations.png')});
    assert.equal(await operationsTab.getAttribute('aria-current'),'page');
    await page.getByRole('button',{name:'SOP计划',exact:true}).click();
    await page.getByRole('button',{name:'车型设置',exact:true}).click();
    const catalog=page.getByRole('dialog',{name:'车型设置',exact:true});
    await catalog.waitFor();
    assert.equal(await catalog.getByRole('table',{name:'车型与版本',exact:true}).isVisible(),true);
    assert.equal(await catalog.getByText(/刷新销量文件|7、8月补足M\+6|数据库目录|保存规则/).count(),0);
    function assertSalesSource(text,configuration){
      assert.ok(text.includes('智界 R7 2026款 · '+configuration));
      assert.doesNotMatch(text,/交车锁单|版本\s*[/／]\s*数量|原表版本|测试锁单月报|\.xlsx|by月|第\s*\d+\s*行|\bD(?:8|19|20)\b/i);
    }
    const r7=catalog.getByRole('row').filter({has:page.locator('[data-catalog-edit="x"]')});
    const sourceText=await r7.getByRole('cell').nth(3).innerText();
    assertSalesSource(sourceText,'原始配置');
    assert.equal(sourceText,'智界 R7 2026款 · 原始配置');
    assert.equal(await r7.getByRole('cell').nth(1).innerText(),'Pro');
    assert.equal(await r7.getByRole('cell').nth(2).innerText(),'使用中');
    const singleLine=await r7.evaluate(row=>Array.from(row.cells).filter(cell=>!cell.hasAttribute('rowspan')).every(cell=>{
      const range=document.createRange();
      range.selectNodeContents(cell);
      const rects=Array.from(range.getClientRects()).filter(rect=>rect.width && rect.height);
      return rects.length && Math.max(...rects.map(rect=>rect.top)) < Math.min(...rects.map(rect=>rect.bottom));
    }));
    assert.ok(singleLine,'Each desktop version row shows its labels, source and both actions on one line.');
    const manualRow=catalog.getByRole('row').filter({hasText:'S9 2024款'});
    assert.match(await manualRow.innerText(),/尚未关联销量来源/);
    await r7.locator('[data-catalog-edit]').click();
    const editor=page.getByRole('dialog',{name:'维护版本'});
    assertSalesSource(await editor.locator('.form-help').innerText(),'原始配置');
    await editor.getByRole('button',{name:'返回目录'}).click();
    await manualRow.locator('[data-catalog-bind]').click();
    const binding=page.getByRole('dialog',{name:'关联销量来源'});
    assert.equal(await binding.locator('#bind-source input').count(),0);
    await binding.getByRole('button',{name:'返回目录'}).click();
    await r7.locator('[data-catalog-bind]').click();
    assertSalesSource(await binding.locator('#bind-source label:has(input[value="x2"])').innerText(),'原始Plus');
    assert.ok(await binding.locator('#bind-source input[value="x"]').isDisabled());
    await binding.locator('#bind-all').check();
    assert.ok(await binding.locator('#bind-source input[value="x2"]').isChecked());
    await binding.getByRole('button',{name:'返回目录'}).click();
    await catalog.getByRole('button',{name:'关闭',exact:true}).click();
    console.log('PASS: compact version rows, source identity and associated catalog actions.');
    const openViews=async()=>{
      const trigger=page.locator('[popovertarget="plan-options"]');
      await trigger.waitFor({state:'attached'});
      if(!await page.locator('#plan-options').isVisible()){
        if(!await trigger.isVisible())await page.locator('#tools-btn').click();
        await trigger.click();
      }
      await page.locator('#table-view-name').waitFor();
    };
    await openViews();
    assert.equal(await page.locator('#table-view-name').isVisible(),true);
    assert.equal(await page.locator('[data-action="view-save"]').isVisible(),true);
    assert.equal(await page.locator('[data-action="rows-restore"]').isVisible(),true);
    assert.deepEqual(await page.locator('.display-toggles button').allTextContents(),
      ['锁单','要货计划','问界','尚界','版本','合并代际']);
    const shangjieToggle=page.getByRole('button',{name:'显示尚界',exact:true});
    const wenjieToggle=page.getByRole('button',{name:'显示问界',exact:true});
    const brandRow=name=>page.locator('tr.group-row [data-hide-level="brand"][data-hide-id="'+name+'"]');
    assert.equal(await shangjieToggle.getAttribute('aria-pressed'),'false');
    assert.equal(await wenjieToggle.getAttribute('aria-pressed'),'false');
    assert.equal(await brandRow('尚界').count()+await brandRow('问界').count(),0);
    await shangjieToggle.press('Enter');
    assert.equal(await shangjieToggle.getAttribute('aria-pressed'),'true');
    assert.equal(await shangjieToggle.evaluate(button=>document.activeElement===button),true);
    assert.equal(await brandRow('尚界').isVisible(),true);
    assert.equal(await brandRow('问界').count(),0);
    await page.locator('#brand-filter').selectOption('尚界');
    await openViews();
    await shangjieToggle.click();
    assert.equal(await page.locator('#brand-filter').inputValue(),'');
    assert.equal(await brandRow('尚界').count(),0);
    await page.keyboard.press('Escape');
    await page.screenshot({path:path.join(out,'direct-web-maintenance.png'),fullPage:true});
    const expandVersions = page.locator('[data-action="expand-versions"]');
    const ensureVersionsExpanded = async () => {
      if (await expandVersions.getAttribute('aria-expanded') !== 'true') {
        await openViews();
        await expandVersions.click();
        await page.keyboard.press('Escape');
      }
    };
    const click=async action=>{
      const display=action.startsWith('expand-') || action.startsWith('toggle-');
      if(display)await openViews();
      await page.locator(`[data-action="${action}"]`).click();
      if(display)await page.keyboard.press('Escape');
      if(action==='bulk-plan') await ensureVersionsExpanded();
    };
    const cell=(id,month)=>page.locator(`[data-grid-id="${id}"][data-grid-month="${month}"]`);
    const waitForViewWrite=()=>page.waitForResponse(response=>
      new URL(response.url()).pathname==='/api/user-views'&&response.request().method()==='POST');
    const saveNamedView=async name=>{
      await openViews();
      await page.locator('#table-view-name').fill(name);
      const reply=waitForViewWrite();
      await click('view-save');
      assert.ok((await reply).ok());
      await page.locator('[data-action="view-save"]:enabled').waitFor();
    };
    const resetViewFixture=async()=>{
      viewsByAccount.delete(sessionAccount);
      await page.evaluate(()=>localStorage.clear());
    };
    await openViews();
    await saveNamedView('初始视图');
    await click('bulk-plan');
    await page.locator('#grid-owner').waitFor();
    assert.equal(await page.locator('#scope-filters #brand-filter').isDisabled(),true);
    assert.equal(await page.locator('#scope-model-search').isDisabled(),true);
    assert.equal(await page.locator('#grid-owner').inputValue(),mainAccount);
    assert.equal(await page.locator('#grid-owner').evaluate(input=>input.readOnly),true);
    assert.equal(await page.locator('#edit-dialog').evaluate(el=>el.open),false,'Batch edit must remain inside the main table');
    assert.equal(await cell('a','2026-10').inputValue(),'100');
    await cell('a','2026-10').fill('0');
    await cell('a','2026-11').fill('');
    await cell('x','2026-10').fill('-1');
    await click('grid-save');
    assert.match(await page.locator('#grid-error').innerText(),/非负整数/);
    assert.equal(await cell('x','2026-10').getAttribute('aria-invalid'),'true');
    assert.equal(savedRequests.length,0,'Invalid input must not be submitted');
    await cell('x','2026-10').fill('20');
    assert.equal(await page.locator('[data-grid-remove="old"]').count(),0);
    await page.locator('[data-grid-id="b"][data-grid-field="version"]').fill('Ultra改名');
    assert.equal(await page.locator('[data-grid-anchor],[data-grid-remove-model]').count(),0);
    const requestsBefore=stateRequests;
    assert.equal(await page.locator('#refresh-btn').isVisible(),false);
    assert.equal(await page.locator('#primary-actions button').allTextContents().then(labels=>labels.join(',')),'保存修改,取消');
    assert.equal(await page.locator('#plan-options .display-toggles').count(),1);
    await page.evaluate(()=>pollDataStatus());
    await openPage(page,'history');
    assert.equal(stateRequests,requestsBefore,'Refreshing or polling cannot replace an active draft');
    assert.equal(await cell('a','2026-10').inputValue(),'0');
    assert.equal(await page.locator('[data-grid-id="b"][data-grid-field="version"]').inputValue(),'Ultra改名');
    await page.screenshot({path:path.join(out,'editing-desktop.png'),fullPage:true});
    failure='计划已被其他人更新，请取消后刷新核对';
    await click('grid-save');
    await page.getByText(failure,{exact:false}).first().waitFor();
    assert.equal(await cell('a','2026-10').inputValue(),'0');
    assert.equal(await page.locator('[data-grid-id="b"][data-grid-field="version"]').inputValue(),'Ultra改名');
    const payload=savedRequests.at(-1);
    assert.ok(payload.changes.some(c=>c.product_id==='a'&&c.month==='2026-10'&&c.sop===0));
    assert.ok(payload.changes.some(c=>c.product_id==='a'&&c.month==='2026-11'&&c.sop===null));
    assert.ok(payload.catalog_changes.every(c=>c.active!==false));
    assert.ok(payload.catalog_changes.some(c=>c.id==='b'&&c.version==='Ultra改名'));
    assert.deepEqual(payload.entries,[]);
    failure='';loseResponse=true;
    await click('grid-save');
    await page.getByText('重试确认保存',{exact:true}).waitFor();
    const uncertainId=savedRequests.at(-1).request_id,createdCount=state.products.filter(p=>p.id.startsWith('created-')).length;
    assert.equal(await cell('a','2026-10').isDisabled(),true,'An uncertain save must not create a second mutable request');
    await click('grid-save');
    await page.locator('#grid-owner').waitFor({state:'detached'});
    assert.equal(savedRequests.at(-1).request_id,uncertainId);
    assert.equal(state.products.filter(p=>p.id.startsWith('created-')).length,createdCount);
    assert.equal(await page.locator('#grid-owner').count(),0);
    await ensureVersionsExpanded();
    assert.ok(await page.locator('[data-version="old"]').count()>0);
    await page.locator('[data-hide-level="version"][data-hide-id="old"]').first().click();
    await page.reload();
    await page.locator('[data-action="bulk-plan"]').waitFor();
    await ensureVersionsExpanded();
    assert.equal(await page.locator('[data-version="old"]').count(),0,'Explicitly hidden row stays hidden after page reload');
    console.log('PASS: draft editing, validation, conflict recovery and uncertain-response retry.');

    // Plan maintenance does not create models or versions.
    await click('bulk-plan');
    await cell('a','2026-10').fill('99');
    assert.equal(await page.locator('[data-action="grid-add"],[data-grid-anchor],[data-grid-remove-model]').count(),0);
    const callsBefore=savedRequests.length;
    await click('grid-cancel');
    assert.equal(savedRequests.length,callsBefore);
    assert.equal(state.plans.find(p=>p.product_id==='a'&&p.month==='2026-10').sop,0);

    // Hide versions/models, preserve totals, save and reload the named view.
    const hiddenBefore=Number((await page.locator('[data-action=rows-restore]').innerText()).match(/（(\d+)）/)?.[1]||0);
    await ensureVersionsExpanded();
    const totalBefore=await page.locator('tr.total-row.metric-plan-row').innerText();
    const hideVersion=page.locator('[data-hide-level="version"][data-hide-id="a"]').first();
    assert.equal(await hideVersion.innerText(),'');
    assert.match(await hideVersion.getAttribute('aria-label'),/^隐藏.+/);
    assert.equal(await hideVersion.locator('svg[aria-hidden="true"]').count(),1);
    await hideVersion.focus();
    assert.equal(await hideVersion.evaluate(button=>getComputedStyle(button).opacity),'1');
    await hideVersion.press('Enter');
    assert.equal(await page.locator('[data-version="a"]').count(),0);
    assert.equal(await page.locator('tr.total-row.metric-plan-row').innerText(),totalBefore);
    await page.locator('[data-hide-level="model"][data-hide-id="智界|R7 2026款"]').first().click();
    assert.equal(await page.locator('[data-version="x"]').count(),0);
    await openViews();
    await saveNamedView('重点车型');
    const mainViewId=personalViews().active;
    await page.reload();
    await page.locator('[data-action="bulk-plan"]').waitFor();
    assert.equal(await page.locator('[data-version="a"],[data-version="x"]').count(),0);
    assert.match(await page.locator('[data-action=rows-restore]').innerText(),new RegExp(`（${hiddenBefore+2}）`));
    await openViews();
    await click('rows-restore');
    assert.ok(await page.locator('[data-version="a"]').count()>0);
    assert.ok(await page.locator('[data-version="x"]').count()>0);
    assert.ok(await page.locator('[data-version="old"]').count()>0,'Restoring hidden rows reveals their history');
    assert.equal(state.products.find(p=>p.id==='old').active,true,'Hiding must preserve product status');
    const selectReply=waitForViewWrite();
    await page.locator('#saved-table-view').selectOption({label:'重点车型'});
    assert.ok((await selectReply).ok());
    await page.locator('[data-version="a"],[data-version="x"],[data-version="old"]').first().waitFor({state:'detached'});
    assert.equal(await page.locator('[data-version="a"],[data-version="x"],[data-version="old"]').count(),0,'Applying a named view restores its saved hidden rows');
    await click('rows-restore');

    // The same account gets its saved view in a fresh browser context.
    const secondDevice=await browser.newPage({viewport:{width:1440,height:1000}});
    try {
      await secondDevice.route(`${origin}/**`,routeApp);
      await secondDevice.goto(origin+'/');
      await secondDevice.locator('[data-action="bulk-plan"]').waitFor();
      assert.equal(await secondDevice.locator('#saved-table-view').inputValue(),mainViewId);
      assert.equal(await secondDevice.locator('#table-view-name').inputValue(),'重点车型');
      assert.equal(await secondDevice.locator('[data-version="a"],[data-version="x"],[data-version="old"]').count(),0);
      assert.ok(await secondDevice.locator('[data-version="b"]').count()>0);
    } finally {await secondDevice.close();}

    // A second login can apply the shared view and save an independent same-name copy.
    sessionAccount=otherAccount;
    await page.reload();
    await page.locator('[data-action="bulk-plan"]').waitFor();
    assert.equal(await page.locator('#owner-btn').count(),0);
    assert.ok(!(await page.locator('.header-actions').innerText()).includes(otherAccount));
    const sharedOption=page.locator('#saved-table-view option').filter({hasText:'重点车型'});
    assert.equal(await sharedOption.textContent(),'重点车型 · '+mainAccount);
    assert.equal(await page.locator('#saved-table-view').inputValue(),'builtin-default');
    await ensureVersionsExpanded();
    assert.ok(await page.locator('[data-version="a"]').count()>0);
    assert.ok(await page.locator('[data-version="x"]').count()>0);
    await openViews();
    const applyShared=waitForViewWrite();
    await page.locator('#saved-table-view').selectOption(mainViewId);
    assert.ok((await applyShared).ok());
    await page.locator('[data-action="view-save"]:enabled').waitFor();
    assert.equal(await page.locator('[data-action="view-delete"]').isDisabled(),true);
    assert.equal(await page.locator('[data-action="view-save"]').innerText(),'另存视图');
    assert.equal(await page.locator('[data-version="a"],[data-version="x"]').count(),0);
    await saveNamedView('重点车型');
    assert.notEqual(personalViews().active,mainViewId);
    assert.equal(await sharedOption.count(),2);
    const deleteReply=waitForViewWrite();
    await click('view-delete');
    assert.ok((await deleteReply).ok());
    assert.equal(personalViews().views.length,0);
    sessionAccount=mainAccount;
    await page.reload();
    await page.locator('[data-action="bulk-plan"]').waitFor();
    assert.equal(await page.locator('#saved-table-view option').filter({hasText:'重点车型'}).getAttribute('value'),mainViewId);

    // Old views only enter the current account after an explicit import and cannot replace a same-name view.
    const beforeImport=structuredClone(personalViews().views.find(view=>view.id===mainViewId));
    await page.evaluate(config=>localStorage.setItem('sop-table-views-v1',JSON.stringify({active:'old-local',views:[
      {id:'old-local',name:'旧本机视图',config},
      {id:'old-conflict',name:'重点车型',config:{...config,showLocks:false}},
    ]})),beforeImport.config);
    const writesBeforeImport=viewRequests.length;
    await page.reload();
    await openViews();
    await page.locator('[data-action="view-import-local"]').waitFor();
    assert.equal(viewRequests.length,writesBeforeImport);
    assert.equal(await page.locator('#saved-table-view option').filter({hasText:'旧本机视图'}).count(),0);
    const importReply=waitForViewWrite();
    await click('view-import-local');
    assert.ok((await importReply).ok());
    await page.locator('[data-action="view-save"]:enabled').waitFor();
    assert.deepEqual(personalViews().views.find(view=>view.id===mainViewId),beforeImport);
    assert.ok(personalViews().views.some(view=>view.name==='旧本机视图'));
    assert.equal(viewsByAccount.get(otherAccount).views.length,0);
    await page.reload();
    await openViews();
    await page.locator('[data-action="view-save"]:enabled').waitFor();
    assert.equal(await page.locator('[data-action="view-import-local"]').count(),0);
    assert.equal(await page.locator('#saved-table-view option').filter({hasText:'旧本机视图'}).count(),1);
    assert.deepEqual(viewRequests.filter(entry=>['save','copy'].includes(entry.request.action)).map(entry=>entry.account),
      [mainAccount,mainAccount,otherAccount]);
    assert.ok(viewRequests.every(({request})=>!['account','owner','user','principal'].some(key=>key in request)),
      'Account identity comes from the session, never from a client-supplied field');
    console.log('PASS: named views persist across browsers, share templates, isolate account selections, allow separate same-name views and explicitly import older local views.');

    // Bulk expansion can show either layer of the hierarchy.
    state=fixture('summary');
    await resetViewFixture();
    await page.reload();
    await page.locator('[data-action="bulk-plan"]').waitFor();
    await click('expand-generations');
    assert.ok(await page.locator('.generation-member-row.model-row').count()>0);
    assert.equal(await page.locator('[data-version="a"]').count(),0);
    await click('expand-versions');
    assert.ok(await page.locator('[data-version="a"]').count()>0);
    await click('expand-generations');
    assert.equal(await page.locator('[data-version="a"]').count(),0);
    assert.ok(await page.locator('[data-version="x"]').count()>0);
    await click('bulk-plan');
    await cell('x','2026-10').fill('25');
    await click('expand-generations');
    assert.equal(await cell('x','2026-10').inputValue(),'25');
    assert.ok(await cell('a','2026-10').count()>0);
    assert.equal(await page.locator('[data-grid-id="group"]').count(),0);
    await page.setViewportSize({width:1000,height:900});
    await page.screenshot({path:path.join(out,'editing-summary-narrow.png'),fullPage:true});
    await click('grid-cancel');

    // Model-year entry is the default; details survive zero and clear overrides.
    state=fixture();
    await resetViewFixture();
    await page.setViewportSize({width:1440,height:1000});
    await page.reload();
    await page.locator('[data-action="bulk-plan"]').waitFor();
    assert.equal(await page.locator('.annual-heading').count(),0);
    assert.equal(await page.locator('h1.plan-title').innerText(),'SOP计划表');
    const tableTop=(await page.locator('.plan-card').boundingBox()).y;
    const header=await page.locator('.app-header').boundingBox();
    const spaceBeforeTable=tableTop-(header.y+header.height);
    assert.ok(spaceBeforeTable<=18,`The table starts ${spaceBeforeTable}px below navigation`);
    const modelCell=()=>page.locator('[data-grid-model="S9 2026款"][data-grid-month="2026-10"]');
    const beforeDetails=JSON.stringify(state.plans.filter(p=>p.product_id==='a'||p.product_id==='b'));
    for(const [input,total] of [['500',600],['0',100],['',400]]) {
      await page.locator('[data-action="bulk-plan"]').click();
      assert.equal(await page.locator('#grid-level').count(),0);
      assert.equal(await page.locator('[data-version="a"]').count(),0);
      assert.equal(await modelCell().getAttribute('placeholder'),'汇总300');
      await modelCell().fill(input);
      if(input==='500')await page.screenshot({path:path.join(out,'model-year-maintenance.png'),fullPage:true});
      await click('grid-save');
      await page.locator('#grid-owner').waitFor({state:'detached'});
      assert.equal(JSON.stringify(state.plans.filter(p=>p.product_id==='a'||p.product_id==='b')),beforeDetails);
      assert.equal(await page.evaluate(()=>sumPlan(products(),'2026-10','sop').value),total);
      await page.reload();
      await page.locator('[data-action="bulk-plan"]').waitFor();
      assert.equal(await page.evaluate(()=>sumPlan(products(),'2026-10','sop').value),total);
    }
    await page.screenshot({path:path.join(out,'compact-models.png'),fullPage:true});
    assert.equal(state.products.filter(p=>p.plan_level==='model').length,1);
    console.log('PASS: model-year default, total override, zero, clear fallback, unchanged details, compact layout and reload persistence.');

    // Numeric-cell shortcuts open the same plan-only session for existing models.
    await ensureVersionsExpanded();
    await page.locator('[data-hide-level="version"][data-hide-id="b"]').first().click();
    await page.locator('[data-edit="a"][data-month="2026-10"]').click();
    await cell('a','2026-10').waitFor();
    assert.equal(await page.locator('#edit-dialog').evaluate(el=>el.open),false);
    assert.equal(await page.locator('#grid-level').count(),0);
    const groupId='享界|S9 2026款';
    assert.equal(await page.locator('[data-grid-edit-model],[data-grid-group-field],[data-grid-remove-model],[data-grid-anchor]').count(),0);
    await cell('a','2026-10').fill('25');
    assert.equal(await cell('a','2026-10').isEnabled(),true);
    await page.locator(`[data-expand="${groupId}"]`).click();
    assert.equal(await page.locator('[data-version="a"]').count(),0);
    await page.locator(`[data-expand="${groupId}"]`).click();
    await click('toggle-locks');
    assert.equal(await cell('a','2026-10').inputValue(),'25');
    await click('grid-save');
    await page.locator('#grid-owner').waitFor({state:'detached'});
    assert.deepEqual(savedRequests.at(-1).catalog_changes,[]);
    assert.equal(savedRequests.at(-1).model_groups,undefined);
    assert.deepEqual(savedRequests.at(-1).entries,[]);
    assert.equal(state.products.find(p=>p.id==='old').model,'S9 2024款','A different year stays independent');
    await ensureVersionsExpanded();
    await page.locator('[data-hide-level="version"][data-hide-id="a"]').first().click();
    assert.equal(await page.locator(`[data-hide-level="model"][data-hide-id="${groupId}"]`).count(),1);
    const restoredModelToggle=page.locator('[data-expand="享界|S9 2026款"]');
    assert.equal(await restoredModelToggle.count(),0,'The model stays visible even when all versions are hidden');
    const modelTypography=()=>page.locator('[data-hide-id="享界|S9 2026款"]').locator('..').locator('.model-name > span').evaluate(label=>{
      const style=getComputedStyle(label);
      return [label.getBoundingClientRect().left,style.fontFamily,style.fontSize,style.fontWeight,style.lineHeight];
    });
    const leafStyle=await modelTypography();
    const versionKey=await page.evaluate(()=>rowViewKey('version','a'));
    await openViews();
    await page.locator('#restore-hidden-row').selectOption(versionKey);
    assert.equal(await restoredModelToggle.count(),1,'Restoring a version makes the model expandable again');
    assert.deepEqual(await modelTypography(),leafStyle,'Adding a disclosure preserves text alignment and typography');
    assert.equal(state.products.find(p=>p.id==='a').active,true,'Hiding and restoring preserves status');
    console.log('PASS: one inline editing path, read-only model names, hidden members, year isolation and single-row restore.');

    // A new installation with no catalog or maintenance Excel can add its first row directly.
    state={...fixture(),products:[],plans:[],sales:[],model_sales:[],sources:[]};
    await resetViewFixture();
    await page.reload();
    await page.locator('[data-action="bulk-plan"]').waitFor();
    assert.equal(await page.locator('[data-action="bulk-plan"]').isEnabled(),true);
    await page.getByRole('button',{name:'车型设置',exact:true}).click();
    await page.locator('[data-action="new-model"]').click();
    await page.locator('#catalog-brand').fill('智界');
    await page.locator('#catalog-model').fill('测试车型 2026款');
    await page.locator('#catalog-form button[type=submit]').click();
    await page.locator('#catalog-manager').getByRole('button',{name:'关闭',exact:true}).click();
    const firstId=state.products[0].id;
    await page.locator('[data-action="bulk-plan"]').click();
    await cell(firstId,'2026-10').fill('15');
    await click('grid-save');
    await page.locator('#grid-owner').waitFor({state:'detached'});
    assert.equal(state.products.length,1);
    assert.equal(state.products[0].plan_level,'model');
    assert.equal(state.plans[0].sop,15);
    assert.equal(state.workbook_sync.status,'absent');
    assert.equal(apiPaths.some(p=>['/api/plan-workbook/open','/api/plan-workbook/export','/api/plan-workbook/download'].includes(p)),false,'Direct webpage maintenance must never create or open an Excel file');
    await page.setViewportSize({width:375,height:812});
    await page.screenshot({path:path.join(out,'compact-mobile.png'),fullPage:true});
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true,'Small screens scroll the table, not the whole page');
    state=fixture();
    const touchPage=await browser.newPage({hasTouch:true, viewport:{width:375,height:812}});
    await touchPage.route(`${origin}/**`,routeApp);
    await touchPage.goto(origin+'/');
    const hideBrand=touchPage.locator('[data-hide-level="brand"][data-hide-id="智界"]').first();
    await hideBrand.waitFor();
    assert.equal(await hideBrand.evaluate(el=>getComputedStyle(el).opacity),'1');
    const tapTarget=await hideBrand.boundingBox();
    assert.ok(tapTarget.width>=44 && tapTarget.height>=44);
    await hideBrand.tap();
    await hideBrand.waitFor({state:'detached'});
    await touchPage.close();
    assert.deepEqual(errors,[]);
    console.log(`PASS (${origin}): direct webpage maintenance without Excel, empty-catalog creation, in-table editing, zero/blank, add/discard/cancel, failure recovery, idempotent retry, draft guards, persistent hidden rows/totals, named view reload and readonly summary.`);
  } catch(error) {
    if(page)await page.screenshot({path:path.join(out,'failure.png'),fullPage:true}).catch(()=>{});
    throw error;
  } finally {await browser.close();}
}
main().catch(error=>{console.error(error);process.exitCode=1;});
