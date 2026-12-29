/* Execution has its own paper book. The client never decides or sends orders. */
(() => {
  const v=ExecutionView, byId=id=>document.getElementById(id);
  const expanded=new Set(), sounds=new StrategySounds();
  const tones={
    PREPARE:[480], READY:[680,920], OPEN:[540,740,970], ARM:[680,680],
    PROTECTED:[560,820], TARGET:[620,830,1050,1260], STOP:[720,510,300],
    TIME:[460,405], STALE:[260,260], SKIP:[380,320], INTERRUPTED:[330,230,330],
    MISSED:[440,355,310], LOCK:[540,540]
  };
  Object.assign(strategyTones,tones);
  let board=null,received=0,lockedOut=true,unavailable=false,lastId=null,priorBlocked=null;
  // Repaint only changed text and attributes. Buttons stay focused across quote updates.
  function sync(source,target) {
    const children=[...source.childNodes];
    for (let i=0;i<children.length;i++) {
      const next=children[i],old=target.childNodes[i];
      if (!old) { target.append(next); continue; }
      if (old.nodeName!==next.nodeName) { old.replaceWith(next); continue; }
      if (next.nodeType===3) { if (next.data!==old.data) old.data=next.data; continue; }
      if (next.nodeType!==1) continue;
      for (const k of old.getAttributeNames()) if (!next.hasAttribute(k)) old.removeAttribute(k);
      for (const k of next.getAttributeNames()) if (old.getAttribute(k)!==next.getAttribute(k)) old.setAttribute(k,next.getAttribute(k));
      sync(next,old);
    }
    while(target.childNodes.length>children.length)target.lastChild.remove();
  }
  const previous={};
  function draw(id,html){
    if(previous[id]===html)return;
    previous[id]=html;
    const tmp=document.createElement("template");
    tmp.innerHTML=html;
    sync(tmp.content,byId(id));
  }
  function tick() {
    if(!board || !Number.isFinite(board.now_ms)) return;
    const elapsed=performance.now()-received,now=board.now_ms+elapsed;
    if(elapsed>8000&&!unavailable)stop("Updates interrupted. Reconnecting…");
    byId("clock").textContent=v.time(now)+" IST";
    const age=byId("age");
    if(age&&Number.isFinite(board.quote?.age_ms))age.textContent=v.num((board.quote.age_ms+elapsed)/1000,1)+"s";
    for(const el of document.querySelectorAll("[data-end]")){
      const n=Math.max(0,Math.ceil((Number(el.dataset.end)-now)/1000));
      el.textContent=unavailable?"Paused":n?"Closes in "+String(Math.floor(n/60)).padStart(2,"0")+":"+String(n%60).padStart(2,"0"):"Closing…";
    }
  }
  function showMetrics() {
    const cards=board?.cards||[];
    draw("metrics",cards.map((c,i)=>v.metricCard(c,i,expanded.has(i))).join("")||'<p class="help">Waiting for minute data.</p>');
    const long=cards.map((c,i)=>c.rows.length>10?i:null).filter(i=>i!=null);
    const all=long.length&&long.every(i=>expanded.has(i));
    byId("expand").hidden=!long.length;
    byId("expand").setAttribute("aria-expanded",String(Boolean(all)));
    byId("expand").textContent=all?"Show fewer readings":"Show all readings";
    tick();
  }
  function showSlots() {
    draw("slots",(board?.slots||[]).map((s,i)=>v.slotCard(s,i,lockedOut)).join("")||'<p class="help">No scheduled slots available.</p>');
  }
  function render(b){
    const bias=b.bias||{}, q=b.quote||{}, events=b.events||[];
    received=performance.now();
    board=b;
    unavailable=false;
    byId("error").hidden=true;
    setPill("pill-api","ok","API connected");
    const stale=!Number.isFinite(q.mid)||q.stale||!Number.isFinite(q.age_ms);
    lockedOut=stale||b.storage!=="ready";
    setPill("pill-ws",stale?"wait":"ok",stale?"Feed stale":"Feed live");
    const msg=[];
    if(b.storage!=="ready")msg.push("Storage "+(b.storage||"unavailable"));
    if(stale)msg.push("Waiting for fresh quotes");
    if(b.message)msg.push(b.message);
    const status=byId("status");
    status.hidden=!msg.length;
    status.textContent=msg.join(" · ")+(lockedOut?". Paper entry updates paused.":"");
    byId("session").textContent=[bias.day,"IST","Up to 3 paper entries"].filter(Boolean).join(" · ");
    draw("overview",v.overview(bias,{...q,stale}));
    showSlots();
    showMetrics();
    byId("diagnostics").hidden=!b.checklists?.length;
    draw("checklists",(b.checklists||[]).map(v.checklist).join(""));
    draw("forecasts",(b.forecasts||[]).map(v.forecastCard).join("")||'<p class="help">Waiting for candle data.</p>');
    const holdouts=Object.values(b.validation?.frames||{});
    const below=holdouts.length===3&&holdouts.every(f=>f.accuracy_pct<=f.baseline_pct);
    byId("validation").hidden=!below;
    if(below)byId("validation").textContent="All three models scored at or below the always-SELL comparison on historical holdout dates. Use the forecasts for observation.";
    draw("events",events.slice(0,12).map(r=>`<div class="ex-event">
      <span class="mono muted">${v.time(r.ts_ms)}</span>
      <span>${v.tag(r.kind)}</span>
      <span>${r.slot?"<b>"+v.e(r.slot)+"</b> · ":""}${v.e(r.message)}</span>
    </div>`).join("")||'<span class="muted">No alerts yet.</span>');
    byId("source").textContent=(b.version||"Execution")+" · XAU/USD · Prices in USD per ounce. Broker orders remain manual.";
    announce(events,b.now_ms);
  }
  function announce(events,now) {
    const fresh=events.filter(r=>Number.isSafeInteger(r.id));
    const newEvents=lastId==null||lockedOut ? [] : fresh.filter(r=>r.id>lastId&&r.ts_ms>=now-15000&&r.ts_ms<=now+2000).reverse();
    if(lockedOut&&priorBlocked===false)newEvents.push({kind:"STALE"});
    if(newEvents.length)sounds.play(newEvents);
    priorBlocked=lockedOut;
    lastId=Math.max(0,...fresh.map(r=>r.id));
  }
  function stop(message){
    if(!unavailable&&board&&!lockedOut)sounds.play([{kind:"STALE"}]);
    unavailable=true;lockedOut=true;lastId=null;priorBlocked=true;
    byId("error").hidden=false;
    byId("error").textContent=message+" All displayed readings are paused.";
    byId("status").hidden=true;
    setPill("pill-api","bad","API paused");
    setPill("pill-ws","wait","Feed paused");
    if(board){ showSlots();draw("overview",v.overview(board.bias||{},{...board.quote,stale:true})); }
  }
  async function poll(){
    const ctrl=new AbortController(),timeout=setTimeout(()=>ctrl.abort(),6500);
    try{
      render(await api("/v1/execution",{admin:true,signal:ctrl.signal}));
    }catch(error){
      stop(error.status===401||error.status===403?"Check your admin key in API console.":error.message||"Execution unavailable.");
    }finally{
      clearTimeout(timeout);
      setTimeout(poll,unavailable?5000:1000);
    }
  }
  function detail(btn){
    const i=Number(btn.dataset.index),row=Number(btn.dataset.row);
    switch(btn.dataset.view){
      case "slot":{
        const s=board.slots[i];v.show(s.slot+" · "+s.name,v.slotInfo(s));break;
      }
      case "metric":{
        const c=board.cards[i],r=c.rows[row];v.show(v.tf(c.minutes)+" · "+r.label,v.metricInfo(r));break;
      }
      case "checklist":{
        const c=board.checklists[i];v.show(c.name+" · "+c.side,v.slotChecks(c.checks));break;
      }
      case "forecast":{
        const f=board.forecasts[i];v.show(v.tf(f.minutes)+" forecast",v.forecastInfo(f,board.validation));break;
      }
    }
  }
  mountNav("execution.html");
  byId("expand").addEventListener("click",()=>{
    if(!board)return;
    if(byId("expand").getAttribute("aria-expanded")==="true")expanded.clear();
    else board.cards.forEach((c,i)=>{if(c.rows.length>10)expanded.add(i);});
    showMetrics();
  });
  document.querySelector("main").addEventListener("click",ev=>{
    if(!board)return;
    const btn=ev.target.closest("button[data-view],button[data-toggle]");
    if(!btn)return;
    if(btn.dataset.toggle!==undefined){
      const i=Number(btn.dataset.toggle);
      if(expanded.has(i))expanded.delete(i);else expanded.add(i);
      showMetrics();
    }else detail(btn);
  });
  const sound=byId("sound");
  sound.addEventListener("click",async()=>{
    sound.disabled=true;
    try{
      if(sounds.enabled)sounds.disable();else await sounds.enable();
      sound.setAttribute("aria-pressed",String(sounds.enabled));
      sound.textContent=sounds.enabled?"Mute sounds":"Enable sounds";
    }catch(error){toast(error.message);}
    finally{sound.disabled=false;}
  });
  window.addEventListener("pagehide",()=>{sounds.disable();sound.textContent="Enable sounds";sound.setAttribute("aria-pressed","false");});
  setInterval(tick,500);
  loadConfig().then(()=>{
    if(!App.adminKey){stop("Configure an admin key in API console and reload.");return;}
    poll();
  }).catch(err=>stop(err.message));
})();
