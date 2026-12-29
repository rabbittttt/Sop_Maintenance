// The portal publishes versioned overview boards. Only resolve the selected
// trend, without unpacking other charts, notes or report pages.
const mountOrderTrend=(()=>{
  let grain='week',cached;
  const names={day:'日',week:'周',month:'月'};
  const colors=['#3159de','#22a99a','#e1a033','#9774d6','#4b9acf'];
  const norm=x=>String(x||'').normalize('NFKC').replace(/\s+/g,'').replace(/汇总$/,'').toLowerCase();
  async function orderJson(path){
    const url=new URL('../orderiq/api/'+path,document.baseURI);
    const response=await fetch(url,{signal:AbortSignal.timeout(8000)});
    if(!response.ok)throw new Error('订单分析暂不可用');
    return response.json();
  }
  function unpack(board){
    const read=x=>board.format==='shared-v1'&&Number.isInteger(x?.$shared)?board.pool[x.$shared]:x;
    const views=read((board.root||board).views),result={};
    for(const key of Object.keys(names)){
      const view=read(views?.[key]);
      if(!view)continue;
      const pages=read(view.pages),page=read(pages?.[view.default_period]||Object.values(pages||{})[0]);
      const sections=read(page?.sections)||[];
      const section=sections.map(read).find(s=>s.kind==='stacked_trend'&&s.title.endsWith('交车锁单趋势'));
      const data=read(section?.data);
      if(!data)continue;
      const periods=read(data.periods),totals=read(data.totals);
      if(periods?.length&&totals?.length===periods.length){
        result[key]={periods,totals,series:(read(data.series)||[]).map(read).map(s=>({name:s.name,values:read(s.values)}))};
      }
    }
    return result;
  }
  async function loadTrend(ps){
    const first=ps[0],label=first.brand+' '+first.model;
    const summary=ps.find(p=>p.summary_generation)?.summary_generation;
    const sources=[...new Set(ps.flatMap(productGenerations).filter(Boolean))];
    const candidates=[summary,...(sources.length===1?sources:[]),label].filter(Boolean);
    let result={};
    try{
      const catalog=await orderJson('catalog');
      const eligible=catalog.subjects.filter(s=>s.type==='generation'&&s.modules.includes('overview'));
      const match=candidates.map(name=>eligible.find(s=>norm(s.name)===norm(name))).find(Boolean);
      if(match){
        const query=new URLSearchParams({dataset:catalog.dataset_id,subject:match.id,module:'overview'});
        result=unpack(await orderJson('dashboard?'+query));
      }
    }catch{/* Standalone SOP can also use the published daily lock sheet. */}
    if(!result.day||!result.week||!result.month){
      const source=candidates[0];
      try{
        const local=await api('/api/lock-trend?generation='+encodeURIComponent(source));
        for(const key of Object.keys(names))if(!result[key]&&local[key]?.periods?.length)result[key]=local[key];
      }catch{/* A missing source leaves the affected period empty. */}
      if(!result.month){
        const months=[...new Set(allModelSales().filter(r=>r.metric==='locked_orders').map(r=>r.month))].sort();
        const entries=months.map(m=>[m,sumSales(ps,m,salesIndex,true).value]).filter(([,v])=>v!=null);
        if(entries.length)result.month={periods:entries.map(r=>r[0]),totals:entries.map(r=>r[1]),series:[]};
      }
    }
    return result;
  }
  function chart(data){
    if(!data)return '<div class="trend-empty">暂无锁单数据</div>';
    const {periods,totals,series}=data,peak=Math.max(1,...totals.filter(Number.isFinite));
    const step=60,base=170,width=step*periods.length;
    const point=i=>[i*step+step/2,base-132*totals[i]/peak];
    const legend=series.length>1?series.map((s,i)=>`<span style="--key:${colors[i%colors.length]}">${esc(s.name)}占比</span>`).join(''):'';
    let line='',bars='',labels='',hits='';
    periods.forEach((period,i)=>{
      const [x,y]=point(i),value=totals[i],valid=Number.isFinite(value);
      const date=String(period).replace(/^\d{4}-(\d\d-\d\d)$/,'$1');
      const tip=[period,'交车锁单 '+(valid?fmt(value):'—')];
      if(valid){
        line+=(i&&Number.isFinite(totals[i-1])?' L':' M')+x+' '+y;
        labels+=`<circle cx="${x}" cy="${y}" r="3" fill="#15348d" stroke="white"/><text x="${x}" y="${y-9}">${fmt(value)}</text>`;
        let top=base;
        if(series.length>1&&value>0)series.forEach((s,j)=>{
          const ratio=s.values?.[i];
          if(!Number.isFinite(ratio)||ratio<=0)return;
          const h=Math.min(126*ratio,top-44);
          if(h<=0)return;
          top-=h;
          bars+=`<rect x="${x-17}" y="${top}" width="34" height="${h}" fill="${colors[j%colors.length]}" opacity=".8"/>`;
          tip.push(s.name+' '+(ratio*100).toFixed(1)+'%');
        });
      }
      labels+=`<text x="${x}" y="189" fill="#606b80">${esc(date)}</text>`;
      hits+=`<rect x="${i*step}" width="${step}" height="194" fill="transparent" role="img" aria-label="${esc(tip.join(' '))}"><title>${esc(tip.join('\n'))}</title></rect>`;
    });
    return `<div class="trend-legend"><span style="--key:#15348d">锁单数</span>${legend}</div>
      <div class="trend-scroll"><svg width="${width}" height="196" text-anchor="middle">
      ${[44,86,128,170].map(y=>`<path d="M0 ${y}H${width}" stroke="#e5eaf3"/>`).join('')}
      ${bars}<path d="${line}" stroke="#15348d" stroke-width="2" fill="none"/>${labels}${hits}</svg></div>`;
  }
  return function(ps){
    const app=document.querySelector('#app');
    if(!app?.insertAdjacentHTML)return;
    const key=modelGroupKey(ps[0]);
    if(cached?.key!==key||cached.state!==state||Date.now()-cached.at>60000){
      cached={key,state,at:Date.now(),request:loadTrend(state.products.filter(p=>modelGroupKey(p)===key))};
    }
    app.insertAdjacentHTML('beforeend',`<div class="model-reports"><section class="card order-trend">
      <header><h2>交车锁单趋势</h2><div>${Object.entries(names).map(([k,v])=>`<button type="button" data-grain="${k}">${v}</button>`).join('')}</div></header>
      <div class="trend-body" aria-live="polite"></div></section><section class="card stock-placeholder"><h2>无单库存报表</h2><div class="trend-empty">待接入</div></section></div>`);
    const report=app.querySelector('.order-trend'),body=report.querySelector('.trend-body');
    let trends;
    function draw(){
      report.querySelectorAll('[data-grain]').forEach(el=>el.setAttribute('aria-pressed',String(el.dataset.grain===grain)));
      body.innerHTML=trends?chart(trends[grain]):'<div class="trend-empty">加载中…</div>';
      const scroll=body.querySelector('.trend-scroll');
      if(scroll)scroll.scrollLeft=scroll.scrollWidth;
    }
    report.onclick=e=>{if(e.target.dataset.grain){grain=e.target.dataset.grain;draw();}};
    draw();
    cached.request.then(data=>{
      if(!report.isConnected)return;
      trends=data;
      if(!data[grain])grain=Object.keys(names).find(k=>data[k])||grain;
      draw();
    }).catch(()=>{if(report.isConnected){trends={};draw();}});

  };
})();
