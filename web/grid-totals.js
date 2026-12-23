// The edit view owns its projections. Never change the saved plan/receipt indexes
// or replace an input while the user is typing.
function gridTotalLine(products,level,id,row){
  const index=gridDraft.totalLines.push({products,level,id,row})-1;
  return ` data-grid-line="${index}"`;
}

function gridMonthDrafts(visible,annualMonths){
  const drafts=new Map();
  const deleted=new Set([...gridDraft.groups.values()].filter(g=>g.deleted).map(g=>g.id));
  function forMonth(month){
    if(!drafts.has(month))drafts.set(month,{cells:new Map(),models:new Map(),added:new Map(),deleted});
    return drafts.get(month);
  }
  const reassigned=[...gridDraft.groups.values()].some(group=>group.brand.trim()!==group.originalBrand);
  if(deleted.size||reassigned)for(const month of new Set([...visible,...annualMonths]))forMonth(month);
  for(const row of gridDraft.rows.values()){
    if(gridModelPendingDeletion(row))continue;
    for(const [month,value] of Object.entries(row.values)){
      let sop;
      try{sop=gridQuantity(value);}catch{continue;} // The existing save validation reports invalid input.
      if(!gridCellChanged(row,month,sop))continue;
      const draft=forMonth(month);
      draft.cells.set(key(row.id,month),{sop});
      if(row.isModel&&row.group)draft.models.set(row.group,sop);
      if(row.isNew&&!row.virtual&&sop!=null){
        const anchor=row.anchor||'';
        if(!draft.added.has(anchor))draft.added.set(anchor,[]);
        const group=gridDraft.groups.get(anchor);
        draft.added.get(anchor).push({id:row.id,brand:group?.originalBrand??row.brand.trim(),
          model:group?.originalModel??row.model.trim(),parent_generation:row.parent_generation,
          version:row.version,plan_level:row.isModel?'model':'version'});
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
    versions.push(...(draft?.added.get(row.group)||[]));
    value=displayedSop(versions,month,false,draft).value;
  }
  return value==null?'—':`汇总${fmt(value)}`;
}

function gridLineAmount(line,month,draft){
  const {level,id,products}=line;
  if(level==='new'){
    const value=draft?.cells.get(key(id,month))?.sop??null;
    return {value,known:value==null?0:1,total:1};
  }
  if(level==='total'||level==='brand'){
    const include=brand=>level==='total'?brandIncluded(brand,showWenjie,showShangjie):brand===id||(!products.length&&!brand);
    const source=level==='total'?products:gridDraft.totalLines.find(item=>item.level==='total')?.products||products;
    const ps=source.filter(p=>include(gridDraft.groups.get(modelGroupKey(p))?.brand.trim()??p.brand));
    const added=(draft?.added.get('')||[]).filter(p=>include(p.brand));
    return displayedSop(ps.concat(added),month,true,draft);
  }
  return displayedSop(products,month,level!=='version',draft);
}

function updateGridTotals(editedRow,editedMonth){
  if(!gridDraft?.totalLines)return;
  const visible=months(),year=range==='rolling'?visible.find(m=>m.endsWith('-12'))?.slice(0,4):planYear;
  const annualMonths=year?yearMonths(year):[];
  const drafts=gridMonthDrafts(visible,annualMonths);
  if(!editedRow&&!drafts.size&&!gridDraft.totalsEdited)return;
  gridDraft.totalsEdited=true;
  const touched=editedMonth?[editedMonth]:visible;
  for(const tr of $$('.grid-editing tr[data-grid-line]')){
    const line=gridDraft.totalLines[tr.dataset.gridLine];
    const {level,id,row}=line;
    if(editedRow&&editedMonth){
      if((level==='version'||level==='new')&&id!==editedRow.id)continue;
      if(level==='brand'&&line.products.length){
        const group=gridDraft.groups.get(editedRow.group||editedRow.anchor);
        if(id!==(group?.brand.trim()??editedRow.brand.trim()))continue;
      }
      if(level==='model'&&id!==(editedRow.group||editedRow.anchor)&&
          !(editedRow.parent_generation&&row?.original?.summary_generation===editedRow.parent_generation))continue;
    }
    if(level!=='new'&&level!=='version'){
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
