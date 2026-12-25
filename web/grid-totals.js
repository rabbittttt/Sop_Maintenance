// The edit view owns its projections. Never change the saved plan/receipt indexes
// or replace an input while the user is typing.
function gridTotalLine(products,level,id,row){
  const index=gridDraft.totalLines.push({products,level,id,row})-1;
  return ` data-grid-line="${index}"`;
}

function gridMonthDrafts(){
  const drafts=new Map();
  function forMonth(month){
    if(!drafts.has(month))drafts.set(month,{cells:new Map(),models:new Map(),editedGroups:new Set()});
    return drafts.get(month);
  }
  const summaryGroups=new Map();
  for(const p of allProducts()){
    if(p.summary_generation&&isModelPlan(p))summaryGroups.set(p.summary_generation,modelGroupKey(p));
  }
  for(const row of gridDraft.rows.values()){
    for(const [month,value] of Object.entries(row.values)){
      if(month<state.current_month&&!gridDraft.historicalReceiptCorrection)continue;
      let sop;
      try{sop=gridQuantity(value);}catch{continue;} // The existing save validation reports invalid input.
      if(!gridCellChanged(row,month,sop))continue;
      const draft=forMonth(month);
      draft.cells.set(key(row.id,month),{sop});
      if(row.isModel&&row.group)draft.models.set(row.group,sop);
      if(!row.isModel&&row.group)draft.editedGroups.add(row.group);
      if(row.parent_generation){
        if(row.group)draft.editedGroups.add(row.group);
        const parentGroup=summaryGroups.get(row.parent_generation);
        if(parentGroup)draft.editedGroups.add(parentGroup);
      }
    }
  }
  return drafts;
}

function gridPlaceholder(row,month,draft){
  if(!row.isModel)return '—';
  let value;
  if(row.original?.summary_generation){
    const members=childProducts([row.original]);
    value=members.length?displayedSop(members,month,true,draft).value:row.baselines[month]?.auto_sop;
  }else{
    const versions=allProducts().filter(p=>!isModelPlan(p)&&modelGroupKey(p)===row.group);
    value=displayedSop(versions,month,false,draft).value;
  }
  return value==null?'—':`汇总${fmt(value)}`;
}

function gridLineAmount(line,month,draft){
  const {level,products}=line;
  return displayedSop(products,month,level!=='version',draft);
}

function updateGridTotals(editedRow,editedMonth){
  if(!gridDraft?.totalLines)return;
  const visible=months(),year=range==='rolling'?visible.find(m=>m.endsWith('-12'))?.slice(0,4):planYear;
  const annualMonths=year?yearMonths(year):[];
  const drafts=gridMonthDrafts();
  if(!editedRow&&!drafts.size&&!gridDraft.totalsEdited)return;
  gridDraft.totalsEdited=true;
  const touched=editedMonth?[editedMonth]:visible;
  for(const tr of $$('.grid-editing tr[data-grid-line]')){
    const line=gridDraft.totalLines[tr.dataset.gridLine];
    const {level,id,row}=line;
    if(editedRow&&editedMonth){
      if(level==='version'&&id!==editedRow.id)continue;
      if(level==='brand'&&line.products.length&&id!==editedRow.brand.trim())continue;
      if(level==='model'&&id!==(editedRow.group)&&
          !(editedRow.parent_generation&&row?.original?.summary_generation===editedRow.parent_generation))continue;
    }
    if(level!=='version'){
      const cells=$$('.sop-cell',tr);
      for(const month of touched){
        const cell=cells[visible.indexOf(month)];
        if(!cell)continue;
        const input=$('.grid-quantity',cell);
        if(input&&row)input.placeholder=gridPlaceholder(row,month,drafts.get(month));
        else if(!input&&!cell.classList.contains('closed-month')){
          cell.innerHTML=quantity(gridLineAmount(line,month,drafts.get(month)),'—');
        }
      }
    }
    if(year&&(!editedMonth||editedMonth.startsWith(year))){
      const cell=$('.annual-total',tr);
      if(!cell)continue;
      const q=annualQuantity(line.products,annualMonths,'sop',true,
        month=>gridLineAmount(line,month,drafts.get(month)));
      cell.innerHTML=q.value==null?'':`<strong>${fmt(q.value)}</strong>`;
    }
  }
}
