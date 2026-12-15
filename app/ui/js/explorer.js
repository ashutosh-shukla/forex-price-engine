/* Query the entire date/time selection before sorting or filtering either table. */
const CandleExplorer = (() => {
  const valueText = value => value == null ? "" : typeof value === "object" ? JSON.stringify(value) : String(value);
  function predicate(query) {
    const input = query.trim();
    if (!input) return () => true;
    const numeric = "([+-]?(?:\\d+(?:\\.\\d*)?|\\.\\d+)(?:e[+-]?\\d+)?)";
    const range = input.match(new RegExp("^" + numeric + "\\s*\\.\\.\\s*" + numeric + "$","i"));
    if (range) return value => Number.isFinite(value) && value >= Number(range[1]) && value <= Number(range[2]);
    const cmp = input.match(new RegExp("^(>=|<=|≥|≤|>|<|=)\\s*" + numeric + "$","i"));
    if (cmp) {
      const target = Number(cmp[2]);
      return value => Number.isFinite(value) && ({">=":value>=target,"≥":value>=target,"<=":value<=target,
        "≤":value<=target,">":value>target,"<":value<target,"=":value===target})[cmp[1]];
    }
    return value => valueText(value).toLowerCase().includes(input.toLowerCase());
  }
  function selectRows(rows,filters,sort) {
    const active = Object.entries(filters).filter(([,v])=>v.trim()).map(([key,v])=>[key,predicate(v)]);
    const out = rows.filter(row=>active.every(([key,fn])=>fn(row[key])));
    if (!sort) return out;
    return out.sort((a,b)=>{
      const x=a[sort.key],y=b[sort.key];
      if (x==null || y==null) return (x==null)-(y==null);
      const order = typeof x === "number" && typeof y === "number" ? x-y :
        valueText(x).localeCompare(valueText(y),undefined,{numeric:true});
      return order*sort.dir;
    });
  }
  function nextSort(sort,key) {
    if (!sort || sort.key!==key) return {key,dir:1};
    return sort.dir===1 ? {key,dir:-1} : null;
  }
  function table(section, source, type) {
    const pageSize = 30;
    const data = source.map(r=>({...r[type], "Minute · IST":fmtIST(r.ts_ms,false), "Source":r.source}));
    const keys=new Set(["Minute · IST","Source"]);
    for (const row of source) for (const key of Object.keys(row[type] || {})) keys.add(key);
    const columns=[...keys];
    const box = section.querySelector(".results");
    if (!source.length) { box.textContent="No candles in this selection."; return; }
    const wrap = document.createElement("div");
    wrap.className="tablewrap explorer-wrap";
    const grid=document.createElement("table"), head=grid.createTHead().insertRow(), body=grid.createTBody();
    const bar=document.createElement("div"), count=document.createElement("span");
    const filters={}, buttons=[];
    let sort=null, page=0, visible=data;
    function control(label,action) {
      const b=document.createElement("button"); b.type="button"; b.className="ghost"; b.textContent=label;
      b.addEventListener("click",action); return b;
    }
    const prev=control("Previous",()=>{page--; render();}), next=control("Next",()=>{page++; render();});
    function render() {
      const start=page*pageSize, end=Math.min(visible.length,start+pageSize);
      count.textContent=visible.length ? (start+1)+"–"+end+" of "+visible.length+" candles" : "0 matching candles";
      prev.disabled=page===0; next.disabled=end>=visible.length;
      const fragment=document.createDocumentFragment();
      for (const row of visible.slice(start,end)) {
        const tr=document.createElement("tr");
        for (const key of columns) {
          const cell=tr.insertCell(); cell.textContent=row[key]==null ? "—" : valueText(row[key]);
        }
        fragment.append(tr);
      }
      body.replaceChildren(fragment);
    }
    function apply() {
      page=0; visible=selectRows(data,filters,sort);
      for (const [key,th,button] of buttons) {
        const dir=sort?.key===key ? sort.dir : 0;
        th.setAttribute("aria-sort",dir===1?"ascending":dir===-1?"descending":"none");
        button.textContent=key+(dir===1?" ↑":dir===-1?" ↓":" ↕");
      }
      render();
    }
    for (const key of columns) {
      const th=document.createElement("th"); th.scope="col";
      const button=control(key,()=>{sort=nextSort(sort,key); apply();});
      const input=document.createElement("input"); input.type="search"; input.placeholder="Filter";
      input.setAttribute("aria-label","Filter "+key);
      input.addEventListener("input",()=>{filters[key]=input.value; apply();});
      th.append(button,input); head.append(th); buttons.push([key,th,button]);
    }
    const reset=control("Clear filters and sort",()=>{
      for (const input of head.querySelectorAll("input")) input.value="";
      for (const key of Object.keys(filters)) delete filters[key];
      sort=null; apply();
    });
    bar.className="explorer-pager"; count.className="muted"; count.setAttribute("aria-live","polite");
    bar.append(count,prev,next,reset); wrap.append(grid); box.replaceChildren(bar,wrap); apply();
  }

  async function init() {
    const el=id=>document.getElementById(id);
    mountNav("explorer.html"); el("pill-ws").hidden=true;
    const today=fmtIST(Date.now(),false).slice(0,10);
    el("start_date").value=today; el("end_date").value=today;
    await loadConfig(); checkApi();
    const status=(msg,tone="idle")=>{el("explorer-status").textContent=msg; el("explorer-status").className="banner "+tone;};
    if (!App.adminKey) {status("Save your admin key on the API console, then reload."); return;}
    let controller=null;
    async function load() {
      controller?.abort();
      const token=new AbortController(); controller=token;
      const fields=["start_date","end_date","start_time","end_time"], params=new URLSearchParams({symbol:"XAU_USD",limit:"500"});
      for (const name of fields) { if (el(name).value) params.set(name,el(name).value); }
      for (const section of ["raw","algo"]) el(section).querySelector(".results").replaceChildren();
      if (el("start_date").value>el("end_date").value) {status("The last date must be on or after the first date.","closed"); return;}
      try {
        const rows=[]; let cursor=null;
        do {
          status("Loading candles · "+rows.length+" received");
          if (cursor!==null) params.set("after",cursor);
          const result=await api("/v1/strategies/candles?"+params,{admin:true,signal:token.signal});
          if (token!==controller) return;
          rows.push(...result.rows);
          if (result.next_after!=null && result.next_after<=Number(cursor || 0)) throw new Error("Candle paging did not advance. Reload the selection.");
          cursor=result.next_after ?? null;
        } while(cursor!==null);
        for (const section of ["raw","algo"]) table(el(section),rows,section);
        status(rows.length+" completed candles · "+rows.filter(r=>Object.keys(r.algo || {}).length).length+" with strategy evidence",rows.length?"running":"idle");
      } catch(err) {
        if (token===controller) status(err.status===403 || err.status===401 ? "Access denied. Check the admin key on the API console." : err.message,"closed");
      }
    }
    el("range").addEventListener("submit",e=>{e.preventDefault();load();});
    window.addEventListener("pagehide",()=>controller?.abort());
    load();
  }
  return {init,selectRows,nextSort,predicate};
})();
if (typeof module!=="undefined") module.exports=CandleExplorer;
else CandleExplorer.init();
