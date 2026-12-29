/* Private journal uses the server's saved snapshots and full filtered totals. */
(() => {
  const v=ExecutionView, el=id=>document.getElementById(id);
  const state={items:new Map(),offset:0,request:null};
  function summaryCard(s) {
    const forecast=String(s.key).endsWith("m");
    const result=s.n?v.num(100*s.correct/s.n,1)+"%":"No outcomes";
    return `<div class="card">
      <div class="ex-row"><h3>${v.e(s.key)} · ${forecast?"Forecast":"Strategy"}</h3>
      <strong class="mono">${result}</strong></div>
      <p>${v.e(s.correct)} / ${v.e(s.n)} ${forecast?"directions correct":"targets reached"}</p>
      <div class="ex-row"><span class="muted">Skipped or unscored · ${v.e(s.skipped)}</span>
      ${forecast?"":'<b class="mono '+v.tone(s.net)+'">'+v.num(s.net,3,true)+' pts</b>'}</div>
    </div>`;
  }
  function journal(items){
    if(!items.length)return '<div class="ex-empty">No saved records for this selection. Try a different day or clear the filters.</div>';
    return `<div class="ex-record-head"><span>Time · IST</span><span>Record</span><span>Side</span>
      <span>Outcome</span><span>Net or score</span><span>Evidence</span></div>`+
      items.map((r,i)=>{
        const isSlot=r.kind==="strategy";
        const result=isSlot?v.num(r.net,3,true):r.correct==null?"Unscored":r.correct?"Matched":"Missed";
        const label=isSlot&&r.detail?.trade?.reason==="PROTECTED EXIT"?"PROTECTED EXIT":r.status;
        return `<div class="ex-history-row">
          <time class="mono">${v.e(fmtIST(r.ts_ms,false))}</time><span>${v.e(r.key)} · ${isSlot?"Strategy":"Forecast"}</span>
          ${v.tag(r.side)}${v.tag(label)}
          <span class="mono ${v.tone(r.net)}">${result}</span>
          <button class="ex-btn" type="button" data-record="${i}">Details →</button>
        </div>`;
      }).join("");
  }
  async function load(next=false){
    state.request?.abort();
    const req=state.request=new AbortController();
    const timer=setTimeout(()=>req.abort(),15000);
    const day=el("day").value,kind=el("kind").value;
    const query=new URLSearchParams({kind,limit:"100",offset:String(next?state.offset:0)});
    if(day)query.set("day",day);
    if(!next) {
      state.offset=0;
      state.items.clear();
      el("summary-section").hidden=true;
      el("records").replaceChildren();
      el("more").hidden=true;
    }
    el("status").textContent="Loading results…";
    el("more").disabled=true;
    el("error").hidden=true;
    try {
      const data=await api("/v1/execution/history?"+query,{admin:true,signal:req.signal});
      if(state.request!==req)return;
      for(const r of data.items)state.items.set(r.id,r);
      state.offset+=data.items.length;
      el("summary").innerHTML=data.summary.map(summaryCard).join("");
      el("summary-section").hidden=!data.summary.length;
      el("records").innerHTML=journal([...state.items.values()]);
      el("status").textContent=state.items.size+" records shown"+(data.more?" · More available":"");
      el("more").hidden=!data.more;
      setPill("pill-api","ok","API connected");
      setPill("pill-ws","ok","Saved history");
    }catch(error){
      if(state.request!==req)return;
      el("status").textContent="Unable to refresh";
      el("error").hidden=false;
      el("error").textContent=error.status===401||error.status===403 ?
        "Check your admin key in API console." : error.message;
      setPill("pill-api","bad","API error");
      setPill("pill-ws","wait","History paused");
    }finally{
      clearTimeout(timer);
      if(state.request===req)el("more").disabled=false;
    }
  }
  mountNav("execution-history.html");
  setPill("pill-ws","wait","History");
  el("records").addEventListener("click",event=>{
    const btn=event.target.closest("button[data-record]");
    if(!btn)return;
    const row=[...state.items.values()][Number(btn.dataset.record)];
    if(row)v.historyDetail(row);
  });
  el("filters").addEventListener("submit",e=>{e.preventDefault();load();});
  el("kind").addEventListener("change",()=>load());
  el("day").addEventListener("change",()=>load());
  el("reset").addEventListener("click",()=>{el("filters").reset();load();});
  el("more").addEventListener("click",()=>load(true));
  loadConfig().then(()=>load()).catch(e=>{el("status").textContent=e.message;});
})();
