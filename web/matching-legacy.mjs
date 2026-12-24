// An older running SOP service can serve new static files before its Python
// handlers restart. Rebuild only that service's annual view from frozen amounts.
const day = 86400000;
const week = 7 * day;
const isoDate = time => new Date(time).toISOString().slice(0,10);
const weight = n => n >= 9 ? .02 : n >= 5 ? .075 : n >= 1 ? .10 : .20;

function zeroSunday(month, anchor='month_week_majority') {
  if (anchor !== 'month_week_majority' && anchor !== 'previous_sunday') return Date.parse(anchor);
  const first = Date.parse(month+'-01');
  const weekday = new Date(first).getUTCDay() || 7;
  return first + day * (anchor === 'previous_sunday' || weekday <= 3 ? -weekday : 7-weekday);
}

function matchingGroups(catalog, compareBrands) {
  const grouped = new Map();
  for (const p of catalog) {
    if (!grouped.has(p.brand)) grouped.set(p.brand,new Set());
    grouped.get(p.brand).add(p.model);
  }
  const groups = [];
  for (const brand of [...grouped.keys()].sort(compareBrands)) {
    for (const model of [...grouped.get(brand)].sort()) groups.push({kind:'model',brand,model});
    groups.push({kind:'brand',brand,model:''});
  }
  if (groups.length) groups.push({kind:'total',brand:'',model:''});
  return groups.map(group=>({...group,scores:[],actuals:[],statuses:[]}));
}

function addMonth(row, month, keys, amounts, history, zero, current) {
  const receipts = keys.map(key=>amounts.get(key));
  const actual = keys.length && receipts.every(r=>r?.quantity != null)
    ? receipts.reduce((sum,r)=>sum+r.quantity,0) : null;
  const notSettled = actual == null ? 'missing' : receipts.some(r=>r.status==='pending') ? 'pending'
    : month >= current ? 'in_progress' : '';
  let score = 0, status = keys.length ? 'official' : 'inactive';
  for (let n=13; keys.length && n>=0; n--) {
    const latest = history.get(zero-n*week);
    if (!latest) { status = 'future'; continue; }
    const plans = keys.map(key=>latest.get(key));
    if (plans.includes(undefined)) { status = 'missing_decision'; continue; }
    if (plans.some(r=>r.sop == null)) { status = 'missing_plan'; continue; }
    if (notSettled) { status = notSettled; continue; }
    if (!actual && keys.length>1) { status = 'zero_weight'; continue; }
    if (!actual && !plans[0].sop) { status = 'undefined_zero'; continue; }
    const weighted = plans.reduce((sum,{sop},i)=>{
      const quantity = receipts[i].quantity;
      return quantity ? sum + quantity * (Math.min(sop,quantity)/Math.max(sop,quantity)) : sum;
    },0);
    score += (actual ? weighted/actual : 0)*100*weight(n);
  }
  row.actuals.push(actual);
  row.scores.push(status === 'official' ? score : null);
  row.statuses.push(status);
}

function receiptCells(products=[],plans=[],{modelGroupKey,isModelPlan}) {
  const marked=plans.filter(p=>p.actual_receipt!=null || (!('actual_receipt' in p) && p.reason==='按实际入库量修正'));
  const receipts=new Set();
  if (!marked.length) return receipts;
  const byId=new Map(products.map(p=>[p.id,p]));
  const totals=new Set();
  for (const plan of plans) {
    const product=byId.get(plan.product_id);
    if (product && isModelPlan(product) && plan.sop!=null) totals.add(modelGroupKey(product)+'|'+plan.month);
  }
  for (const plan of marked) {
    const product=byId.get(plan.product_id);
    if (!product) continue;
    const key=modelGroupKey(product)+'|'+plan.month;
    if (!isModelPlan(product) && totals.has(key)) continue;
    receipts.add(key);
    for (const parent of products) {
      if (!parent.summary_member_product_ids?.includes(product.id)) continue;
      const summary=modelGroupKey(parent)+'|'+plan.month;
      if (!totals.has(summary)) receipts.add(summary);
    }
  }
  return receipts;
}

export async function legacyMatching({year,brand,model}, state, helpers) {
  const {api,yearMonths,modelGroupKey,productApplies,compareBrands,isCurrent} = helpers;
  const months = yearMonths(year);
  const anchor = state.settings?.zero_week_anchor;
  const zeros = months.map(m=>zeroSunday(m,anchor));
  const january = zeroSunday(months[0],anchor==='previous_sunday' ? anchor : undefined);
  const yearEnd = Date.UTC(Number(year),11,31);
  const displayDates = new Set();
  // The Monday of the final week is in this year, but its Sunday may be in January.
  for (let date=january-13*week; date-6*day<=yearEnd; date+=week) displayDates.add(date);
  const dates = new Set(displayDates);
  for (const zero of zeros) for (let n=0;n<14;n++) dates.add(zero-n*week);
  const timeline = [...dates].sort((a,b)=>a-b).map(date=>({
    business_date:isoDate(date),plans:[],confirmed_counts:[],decision_ids:[]
  }));
  const weeks = timeline.filter(row=>displayDates.has(Date.parse(row.business_date)));
  const today = state.now.slice(0,10); // Server clock in Beijing, Sunday closes at 24:00.
  const selection = model && !state.products.some(p=>p.model===model)
    ? state.generation_members?.products || [] : state.products;
  const catalog = selection.filter(p=>(!brand || p.brand===brand) && (!model || p.model===model));
  const existing = new Set([...(state.plans||[]).filter(p=>p.sop!=null || p.forecast!=null),...(state.receipts||[])]
    .map(p=>p.product_id+'|'+p.month));
  const periods = months.map(month=>{
    const amounts = new Map((state.receipt_actuals || []).filter(r=>r.month===month).map(r=>[r.model_key,r]));
    const products = catalog.filter(p=>productApplies(p,month) || existing.has(p.id+'|'+month) || amounts.has(modelGroupKey(p)));
    return {month,amounts,products,events:[]};
  });
  const rows = matchingGroups(periods.flatMap(p=>p.products),compareBrands);
  const report = {year,months,zero_weeks:zeros.map(isoDate),rows,weeks,model_counts:[],decisions:{}};
  if (!rows.length) return report;

  // One read per relevant decision, independent of the number of models.
  const {items} = await api('/api/committee-decisions');
  const effective = item=>item.meeting_date || item.recorded_at.slice(0,10);
  const decisions = items.filter(item=>effective(item)<today && effective(item)<=timeline.at(-1).business_date
    && (!item.start_month || item.start_month<=months[11]) && (!item.end_month || item.end_month>=months[0]));
  decisions.sort((a,b)=>effective(a).localeCompare(effective(b)) || a.recorded_at.localeCompare(b.recorded_at) || a.id-b.id);
  for (let i=0;i<decisions.length;i+=3) {
    if (!isCurrent()) return;
    const batch = decisions.slice(i,i+3);
    const details = await Promise.all(batch.map(d=>api('/api/committee-decisions/'+encodeURIComponent(d.id))));
    details.forEach(({amounts,products,plans},j)=>{
      const decision = batch[j];
      const receipts = receiptCells(products,plans,helpers);
      report.decisions[decision.id] = decision;
      for (const amount of amounts) {
        const period = periods[months.indexOf(amount.month)];
        if (!period || !period.products.length || receipts.has(amount.model_key+'|'+amount.month)) continue;
        let key = amount.model_key;
        if (!period.products.some(p=>modelGroupKey(p)===key)) {
          // Renames retain the frozen product IDs.
          const ids = new Set((products||[]).filter(p=>modelGroupKey(p)===key).map(p=>p.id));
          const renamed = new Set(period.products.filter(p=>ids.has(p.id)).map(modelGroupKey));
          if (renamed.size !== 1) continue;
          [key] = renamed;
        }
        period.events.push({key,date:effective(decision),id:decision.id,sop:amount.sop});
      }
    });
  }
  periods.forEach(({month,amounts,products,events},i)=>{
    const history = new Map(), latest = new Map();
    report.model_counts.push(new Set(products.map(modelGroupKey)).size);
    let next = 0;
    for (const row of timeline) {
      if (row.business_date<today) {
        while (next<events.length && events[next].date<=row.business_date) {
          const event = events[next++];
          latest.set(event.key,event);
        }
        history.set(Date.parse(row.business_date),new Map(latest));
      }
      const values = row.business_date<today ? [...latest.values()] : [];
      const confirmed = values.filter(v=>v.sop!=null);
      row.confirmed_counts.push(confirmed.length);
      row.plans.push(confirmed.length ? confirmed.reduce((sum,v)=>sum+v.sop,0) : null);
      row.decision_ids.push([...new Set(confirmed.map(v=>v.id))].sort((a,b)=>a-b));
    }
    for (const row of rows) {
      const selected = products.filter(p=>(!row.brand || p.brand===row.brand) && (!row.model || p.model===row.model));
      addMonth(row,month,[...new Set(selected.map(modelGroupKey))],amounts,history,zeros[i],state.current_month);
    }
  });
  return report;
}
