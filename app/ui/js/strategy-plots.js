/* Two independent views over the recent one-minute tape. Only completed pairs enter r. */
const StrategyPlots = (() => {
  const limit=240;
  const names={pressure5:"5m move imbalance",rv5:"5m realised volatility (%)",count3:"3m tick-count tilt",
    run3:"3m run tilt",net15:"15m net move ($)",max_jump_up:"Largest up jump ($)",max_jump_down:"Largest down jump ($)",
    imbalance:"Tick imbalance",momentum_accel:"Momentum acceleration",tick_count:"Tick count",
    tick_volume_ratio:"Tick-volume ratio",tick_rate_ratio:"Tick-rate ratio",wick_low15:"15m lower wick share",
    wick_high15:"15m upper wick share",width5:"5m range ($)",width15:"15m range ($)",rv_pct:"1m realised volatility (%)",move_imbalance:"1m move imbalance",
    max_run_up:"1m longest up run",max_run_down:"1m longest down run",location:"1m close location",
    wick_low5:"5m lower wick share",wick_high5:"5m upper wick share",mean_down_step3:"Prior 3m mean down tick ($)",
    mean_up_step3:"Prior 3m mean up tick ($)",support60:"Prior-hour support ($)",resistance60:"Prior-hour resistance ($)"};
  const format=v=>Number.isFinite(v) ? Number(v.toFixed(5)).toString() : "—";
  function pearson(pairs) {
    if (pairs.length<3) return null;
    const mean=pairs.reduce((a,p)=>[a[0]+p[0],a[1]+p[1]],[0,0]).map(v=>v/pairs.length);
    let xx=0,yy=0,xy=0;
    for (const [x,y] of pairs) {const dx=x-mean[0],dy=y-mean[1]; xx+=dx*dx; yy+=dy*dy; xy+=dx*dy;}
    return xx && yy ? Math.min(1,Math.max(-1,xy/Math.sqrt(xx*yy))) : null;
  }
  const stamp=ms=>fmtIST(ms,false).slice(5);
  function chart(parent,mode) {
    const corr=mode==="correlation", section=document.createElement("section");
    section.className="panel plot-card";
    section.innerHTML='<div class="strategy-heading"><div><h2>'+(corr?'Price-change correlation':'Price and parameter')+
      '</h2><p class="help">'+(corr?'Each dot pairs a closed candle’s parameter with its same-minute price change ($). Pearson r measures their linear relationship.':
      'Midpoint price and parameter use separate scales. A hollow marker shows the forming minute.')+'</p></div></div>'+
      '<div class="plot-controls"><label>Parameter<select></select></label><div role="group" aria-label="Time window"><button data-act="back" class="ghost" aria-label="Pan earlier">←</button>'+
      '<button data-act="forward" class="ghost" aria-label="Pan later">→</button><button data-act="in" class="ghost" aria-label="Zoom in">+</button>'+
      '<button data-act="out" class="ghost" aria-label="Zoom out">−</button><button data-act="latest" class="ghost">Latest</button></div></div>'+
      '<canvas role="img" aria-label="'+(corr?'Parameter versus candle change scatter plot':'Price and parameter over time')+'"></canvas>'+
      '<p class="plot-readout" aria-live="off"></p><small class="help">Drag left or right to pan. Use Ctrl + wheel to zoom or Shift + wheel to pan.</small>';
    parent.append(section);
    const select=section.querySelector("select"), canvas=section.querySelector("canvas"), readout=section.querySelector(".plot-readout");
    let points=[], size=60, offset=0, live=null, frame=0, mouse=null, drag=null;
    let lastKeys="";
    const clamp=(v,a,b)=>Math.max(a,Math.min(b,v));
    function queue(){ if (!frame) frame=requestAnimationFrame(()=>{frame=0;draw();}); }
    function pan(delta){offset=clamp(offset+delta,0,Math.max(0,points.length-size));queue();}
    function zoom(factor){size=clamp(Math.round(size*factor),5,limit);pan(0);}
    select.addEventListener("change",queue);
    section.querySelector(".plot-controls").addEventListener("click",e=>{
      const a=e.target.dataset.act;
      if (a==="in" || a==="out") zoom(a==="in" ? .67 : 1.5);
      if (a==="back" || a==="forward") pan(Math.round(size/3)*(a==="back"?1:-1));
      if (a==="latest") {offset=0;queue();}
    });
    canvas.addEventListener("wheel",e=>{
      if (e.ctrlKey) {e.preventDefault();zoom(e.deltaY>0 ? 1.2 : .83);}
      else if(e.shiftKey || Math.abs(e.deltaX)>Math.abs(e.deltaY)){e.preventDefault();pan(Math.sign(e.deltaX || e.deltaY)*Math.ceil(size/10));}
    },{passive:false});
    canvas.addEventListener("pointerdown",e=>{drag={x:e.clientX,offset};canvas.setPointerCapture(e.pointerId);});
    canvas.addEventListener("pointermove",e=>{
      const rect=canvas.getBoundingClientRect(); mouse=[e.clientX-rect.left,e.clientY-rect.top];
      if(drag) offset=clamp(drag.offset+Math.round((e.clientX-drag.x)*size/rect.width),0,Math.max(0,points.length-size));
      queue();
    });
    canvas.addEventListener("pointerup",()=>{drag=null;});
    canvas.addEventListener("pointercancel",()=>{drag=null;});
    canvas.addEventListener("pointerleave",()=>{mouse=null;queue();});
    new ResizeObserver(queue).observe(canvas);
    function update(records,forming) {
      points=records;live=forming;
      const keys=new Set();
      for(const p of (forming ? [forming,...records] : records)) {
        for(const k of Object.keys(names)) if(Number.isFinite(p.f[k])) keys.add(k);
      }
      const ordered=Object.keys(names).filter(k=>keys.has(k));
      const keyList=ordered.join("|");
      if(keyList!==lastKeys) {
        const chosen=select.value; select.replaceChildren();
        for(const k of ordered) select.add(new Option(names[k] || k.replaceAll("_"," "),k));
        if(keys.has(chosen)) select.value=chosen;
        lastKeys=keyList;
      }
      pan(0);
    }
    function draw() {
      const rect=canvas.getBoundingClientRect(), w=Math.round(rect.width),h=Math.round(rect.height);
      if (!w || !h) return;
      const dpr=Math.min(window.devicePixelRatio || 1,2);
      if(canvas.width!==Math.round(w*dpr) || canvas.height!==Math.round(h*dpr)){canvas.width=Math.round(w*dpr);canvas.height=Math.round(h*dpr);}
      const c=canvas.getContext("2d"); c.setTransform(dpr,0,0,dpr,0,0);c.clearRect(0,0,w,h);
      c.font="11px system-ui"; c.lineWidth=1.5;
      const ink="#9cabbc",blue="#71a7ff",green="#40d698";
      const n=points.length, end=n-offset;
      let data=points.slice(Math.max(0,end-size),end);
      if(!corr && offset===0 && live && (!data.length || live.t>data.at(-1).t)) data=[...data,live];
      const key=select.value,left=64,right=w-16;
      function label(text,x,y){c.fillStyle=ink;c.fillText(text,x,y);}
      function line(x,y,xx,yy,color){c.strokeStyle=color;c.beginPath();c.moveTo(x,y);c.lineTo(xx,yy);c.stroke();}
      function dot(x,y,color,hollow=false){c.beginPath();c.arc(x,y,hollow?4:2.7,0,2*Math.PI);c.fillStyle=color;c.strokeStyle=color;hollow?c.stroke():c.fill();}
      function scale(values,start,stop) {
        const min=Math.min(...values),max=Math.max(...values),pad=(max-min)*.08 || Math.max(Math.abs(min)*.00001,.001);
        return v=>start+(v-min+pad)/(max-min+2*pad)*(stop-start);
      }
      if(!data.length) {label("Waiting for recorded candles",16,30);readout.textContent="";return;}
      const period=stamp(data[0].t)+" – "+stamp(data.at(-1).t)+" IST";
      if(corr) {
        const paired=data.filter(p=>Number.isFinite(p.f[key]) && Number.isFinite(p.f.open) && Number.isFinite(p.f.close));
        const pairs=paired.map(p=>[p.f[key],p.f.close-p.f.open]);
        const r=pearson(pairs);
        readout.textContent=period+" · "+pairs.length+" pairs · r "+format(r);
        if(pairs.length<2){label("Waiting for paired parameter and candle values",16,32);return;}
        const xs=pairs.map(p=>p[0]),ys=pairs.map(p=>p[1]), x=scale(xs,left,right),y=scale(ys,h-35,20);
        const minY=Math.min(...ys),maxY=Math.max(...ys);
        line(left,12,left,h-30,ink);line(left,h-30,right,h-30,ink);
        label(format(maxY),2,y(maxY)+4);label(format(minY),2,y(minY)+4);
        label(format(Math.min(...xs)),left,h-8);label(format(Math.max(...xs)),Math.max(left+30,right-50),h-8);
        if(minY<0 && maxY>0)line(left,y(0),right,y(0),"#354354");
        let closest=-1,dist=18;
        pairs.forEach(([a,b],i)=>{dot(x(a),y(b),blue);if(mouse){const d=Math.hypot(x(a)-mouse[0],y(b)-mouse[1]);if(d<dist){dist=d;closest=i;}}});
        if(closest>=0){const [a,b]=pairs[closest];dot(x(a),y(b),green,true);readout.textContent+=" · "+stamp(paired[closest].t)+" · parameter "+format(a)+" · change $"+format(b);}
        return;
      }
      const x=scale([data[0].t-data[0].t,data.at(-1).t-data[0].t],left,right);
      const px=p=>x(p.t-data[0].t);
      function trace(field,top,bottom,color,title) {
        const values=data.map(p=>p.f[field]).filter(Number.isFinite);
        label(title,left,top+10);if (!values.length) return;
        const y=scale(values,bottom,top+16);
        const hi=Math.max(...values),lo=Math.min(...values);
        label(format(hi),1,y(hi)+4);if (lo!==hi) label(format(lo),1,y(lo)+4);
        line(left,bottom,right,bottom,"#344050");
        let prev=null;
        for(const p of data) {
          const val=p.f[field];
          if (!Number.isFinite(val)) {prev=null;continue;}
          if(prev && p.t-prev.t===60000) line(px(prev),y(prev.f[field]),px(p),y(val),color);
          if(p===live || !prev || p.t-prev.t!==60000)dot(px(p),y(val),color,p===live);
          prev=p;
        }
      }
      trace("close",2,h*.49,blue,"Price · USD/oz");
      trace(key,h*.51,h-22,green,names[key] || key || "Parameter");
      label(stamp(data[0].t).slice(-5),left,h-5);label(stamp(data.at(-1).t).slice(-5),right-32,h-5);
      const current=mouse ? data.reduce((a,p)=>Math.abs(px(p)-mouse[0])<Math.abs(px(a)-mouse[0])?p:a) : data.at(-1);
      if(mouse)line(px(current),15,px(current),h-20,"#778493");
      readout.textContent=period+" · "+(current===live?"forming":"closed")+" "+stamp(current.t).slice(-5)+" · price $"+format(current.f.close)+" · parameter "+format(current.f[key]);
    }
    return {update};
  }
  function mount(parent,getRecent) {
    const views=[chart(parent,"price"),chart(parent,"correlation")], history=new Map();
    let closed=null,forming=null,busy=false,lastAttempt=0,missing=false;
    const status=document.createElement("p");status.className="help";status.hidden=true;parent.prepend(status);
    const paint=()=>{
      const rows=[...history.values()].sort((a,b)=>a.t-b.t);
      for(const row of rows.slice(0,-limit))history.delete(row.t);
      for(const v of views)v.update(rows.slice(-limit),forming);
    };
    async function hydrate(){
      if(busy)return;
      busy=true;lastAttempt=Date.now();
      try{
        const response=await getRecent();
        for(const r of response.rows || []) {const current=history.get(r.ts_ms);history.set(r.ts_ms,{t:r.ts_ms,f:{...r.raw,...r.algo,...current?.f}});}
        status.hidden=true;missing=false;paint();
      }catch(e){status.hidden=false;status.textContent="Chart history unavailable · "+e.message;missing=true;}
      finally{busy=false;}
    }
    return {update(board){
      const t=board.last_bar_ms;
      if(t!=null && board.confirmed_features)history.set(t,{t,f:{...history.get(t)?.f,...board.confirmed_features}});
      forming=Number.isFinite(board.forming_ms) && board.forming_features ? {t:board.forming_ms,f:board.forming_features}:null;
      if(!lastAttempt || (missing && Date.now()-lastAttempt>30000) || (closed!==null && t>closed+60000))hydrate();
      closed=t;paint();
    }};
  }
  return {pearson,mount};
})();
if (typeof module!=="undefined") module.exports=StrategyPlots;
