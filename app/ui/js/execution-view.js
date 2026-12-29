/* Read-only rendering shared by live Execution and its persisted history. */
const ExecutionView = (() => {
  const dash = "—";
  const e = x => esc(x ?? dash);
  const valid = Number.isFinite;
  const num = (x, n = 3, signed = false) => valid(x) ? (signed && x > 0 ? "+" : "") + fmt(x, n) : dash;
  const text = x => valid(x) ? String(+x.toFixed(6)) : x ?? dash;
  const hm = ms => valid(ms) ? fmtIST(ms).slice(11,16) : dash;
  const time = ms => valid(ms) ? fmtIST(ms).slice(11) : dash;
  const tf = n => n === 60 ? "1 hour" : n + " min";
  const tone = v => {
    if (valid(v)) return v > 0 ? "positive" : v < 0 ? "negative" : "quiet";
    if (["BUY","UP","PASS","TARGET","CORRECT"].includes(v)) return "positive";
    if (["SELL","DOWN","FAIL","STOP","WRONG","STALE"].includes(v)) return "negative";
    if (["PREPARE","ARM","MISSED","PROTECT_PENDING"].includes(v)) return "caution";
    if (["READY","OPEN","PROTECTED","HOLD","HOLDING"].includes(v)) return "info";
    return "quiet";
  };
  const tag = (v, label=v) => `<span class="ex-tag ${tone(v)}">${e(label)}</span>`;
  function steps(items) {
    return '<div class="ex-steps">' + items.map(([label, value]) =>
      `<span class="ex-item"><small class="muted">${e(label)}</small><b>${e(value)}</b></span>`).join("") + '</div>';
  }
  const inspect = (what, index, label, row="") =>
    `<button type="button" class="ex-btn" data-view="${what}" data-index="${index}" data-row="${row}">${e(label)} →</button>`;
  function slotChecks(checks=[]) {
    if (!checks?.length) return '<p class="help">Waiting for the scheduled reading.</p>';
    return `<table><thead><tr><th>Check</th><th>Actual</th><th>Required</th><th>Result</th></tr></thead>
      <tbody>${checks.map(k=>`<tr><td>${e(k.label)}</td><td>${e(text(k.value))}</td>
      <td>${e(text(k.required))}</td><td>${tag(k.passed == null?"WAIT":k.passed?"PASS":"FAIL")}</td></tr>`).join("")}</tbody></table>`;
  }
  function tradeInfo(t) {
    if (!t) return "";
    const fields = [["Entry",num(t.entry)],["Stop",num(t.stop)],["Target",num(t.target)],["Protect at",num(t.arm)]];
    if (valid(t.exit)) fields.push(["Exit",num(t.exit)],["Net",num(t.net,3,true)],["Result",t.reason]);
    else fields.push(["Stop at entry",t.protected?"Yes":"No"]);
    return steps(fields);
  }
  function slotInfo(s) {
    return `<div class="ex-line">${tag(s.side)}${tag(s.state)}</div>
      <p>${e(s.description)}</p>${steps([["Alert",hm(s.alert_ms)],["Entry",hm(s.entry_ms)],["Close by",hm(s.deadline_ms)]])}
      <h3>Entry rule</h3><p>${e(s.rule)}</p>
      ${slotChecks(s.checks)}
      <p class="ex-note">${e(s.reason)}</p>
      <h3>Exit rule</h3><p>${e(s.exit_rule)}</p>${tradeInfo(s.trade)}`;
  }
  function slotCard(s,i,blocked) {
    const failed = (s.checks || []).filter(v=>v.passed===false);
    const active = ["READY","OPEN","PROTECTED","HOLD","ARM"].includes(s.state);
    const summary = failed.length ? "Failed · " + failed.map(z=>z.label).join(", ") : s.reason;
    const stale = blocked && active;
    return `<article class="card ex-slot ${!blocked&&active?'highlight':''}">
      <div class="ex-row"><span class="ex-label">${e(s.slot)} IST</span>
      <div class="ex-line">${s.side==="BUY"||s.side==="SELL"?tag(s.side):""}${stale?tag("STALE","Last seen · "+s.state):tag(s.state)}</div></div>
      <h3>${e(s.name)}</h3>
      ${steps([["Alert",hm(s.alert_ms)],["Entry",hm(s.entry_ms)],["Close by",hm(s.deadline_ms)]])}
      <p class="ex-disposition help">${e(s.rule)}</p>
      ${tradeInfo(s.trade)}
      <div class="ex-note">${e(stale?"Updates paused. Check feed and storage.":summary)}</div>
      ${inspect("slot",i,"Rules and decision")}</article>`;
  }
  function overview(b,q) {
    function session(k,name,period) {
      const s=b[k]||{}, pct=s.expected?Math.min(100,100*s.count/s.expected):0;
      return `<div><span class="ex-label">${name}</span><strong class="${tone(s.net)}">${num(s.net,3,true)}</strong>
        <small class="muted">${period}</small><div class="ex-track"><i style="width:${valid(pct)?pct:0}%"></i></div>
        <small class="muted">${e(s.count)} / ${e(s.expected)} min</small></div>`;
    }
    const spread = valid(q.bid)&&valid(q.ask)?num(q.ask-q.bid):dash;
    return `<div class="ex-quote">
      <div><div class="ex-line"><span class="ex-label">XAU/USD · ${q.stale?"Last":"Live"} midpoint</span></div>
        <div class="ex-price">${num(q.mid)}</div><div class="help">Bid ${num(q.bid)} · Ask ${num(q.ask)}</div>
        <small class="muted">Spread ${spread} · Age <span id="age">${valid(q.age_ms)?num(q.age_ms/1000,1)+"s":dash}</span></small>
      </div>
      <div class="ex-bias">
        <div class="ex-row"><h2>Daily direction</h2>${tag(b.side,b.locked?(b.side==="NEUTRAL"?"Locked · skip":"Locked"):"Locks 16:59")}</div>
        <div class="ex-switch" aria-label="Daily bias ${e(b.side)}">
          ${[["BUY","↑ Buy"],["NEUTRAL","Neutral"],["SELL","↓ Sell"]].map(([k,l])=>`<span class="${k.toLowerCase()} ${k===b.side?"current":""}">${l}</span>`).join("")}
        </div><div class="help">${e(b.reason)}</div>
      </div>
      <div class="ex-bars">${session("tokyo","Tokyo","05:30 – 11:30")}${session("london","London","11:30 – 16:58")}</div>
    </div>
    <div class="ex-row ex-foot">
      <span>17:00 – 17:30 move <b class="mono ${tone(b.opening30)}">${num(b.opening30,3,true)}</b></span>
      <span class="muted">${e(b.weekday_note)}</span>
    </div>`;
  }
  function value(r) {
    if (!valid(r.value)) return dash;
    const digits = r.unit==="$"?3:r.unit==="%"&&r.key.toLowerCase().includes("rv")?4:r.unit?2:4;
    return (r.unit==="$"?"$":"")+num(r.value,digits)+(r.unit==="$"?"":r.unit||"");
  }
  function metricInfo(r) {
    return `<p>${e(r.meaning)}</p>
      ${steps([["Actual",value(r)],["Reading",r.signal],["Buy",r.buy],["Sell",r.sell],["Priority",valid(r.priority)?r.priority+"/10":"Context"]])}
      <h3>Calculation</h3><p class="ex-note mono">${e(r.formula)}</p>
      <p class="help">Readings can change while a candle forms. Priority indicates what to review first. Only the scheduled strategy rules can open a paper position.</p>`;
  }
  function metricCard(c,i,open) {
    const rows=c.rows||[];
    const compact=new Set(["rv_pct","rv_expansion","location","sell_level","buy_level","sell_risk","buy_risk","k15","delta_k15"]);
    const summary=rows.filter(r=>compact.has(r.key));
    const visible=open||rows.length<=10?rows:summary.length?summary:rows.slice(0,8);
    return `<article class="card ex-metric">
      <div class="ex-row"><h3>${e(tf(c.minutes))}</h3>
        <span class="ex-time" data-end="${valid(c.closes_ms)?c.closes_ms:""}">Closes ${hm(c.closes_ms)}</span>
      </div><small class="muted">${c.forming?"Forming":c.complete?"Closed":"Waiting"} · ${e(c.covered)} / ${e(c.minutes)} min covered</small>
      <table><thead><tr><th>Reading</th><th>Actual</th><th class="positive">Buy</th><th class="negative">Sell</th></tr></thead>
        <tbody>${visible.map(r=>`<tr>
          <td><button type="button" class="ex-trigger" data-view="metric" data-index="${i}" data-row="${rows.indexOf(r)}">${e(r.label)}</button></td>
          <td><span class="${tone(r.signal)}" aria-label="${e(value(r))} ${e(r.signal)}">${e(value(r))}</span></td>
          <td class="${r.signal==="BUY"?"positive":""}">${e(r.buy)}</td>
          <td class="${r.signal==="SELL"?"negative":""}">${e(r.sell)}</td></tr>`).join("")}</tbody>
      </table>
      ${rows.length>10?`<button class="ex-btn" type="button" data-toggle="${i}" aria-expanded="${open}">${open?"Show fewer":"Show all "+rows.length+" readings"}</button>`:""}
    </article>`;
  }
  function checklist(c,i) {
    const checks=c.checks||[], passed=checks.filter(v=>v.passed===true).length;
    const issue=checks.find(v=>!v.passed);
    return `<button class="ex-list" type="button" data-view="checklist" data-index="${i}">
      <span class="ex-row"><b>${e(c.name)} ${tag(c.side)}</b><small>${passed}/${checks.length} passed →</small></span>
      <span class="help">${issue?(issue.passed==null?"Waiting for ":"Check ")+e(issue.label):"All checks passed"}</span>
    </button>`;
  }
  function candle(a,label) {
    if (!a) return `<div class="ex-candle"><b>${label}</b><div class="ex-empty">Waiting for complete inputs.</div></div>`;
    // Normalize to this candle’s own range so the estimate does not imply a price level.
    const share=x=>valid(x)?Math.min(100,Math.max(x,0)):0;
    const top=10+share(a.upper_pct), body=Math.max(1,share(a.body_pct));
    const shape=a.high===a.low?'<path d="M20 60H60"/>':
      `<path d="M40 10V110M34 10H46M34 110H46"/><rect x="23" y="${top}" width="34" height="${body}" rx="1" fill="currentColor" stroke="none"/>`;
    const pct=(v,sign=false)=>valid(v)?num(v,1,sign)+"%":dash;
    return `<div class="ex-candle"><span class="ex-label">${label}</span>
      <div class="mono">${hm(a.start_ms)}–${hm(a.end_ms)}</div>
      <div class="ex-row"><b class="${tone(a.direction)}">${e(a.direction)}</b>
      <span class="muted">${valid(a.p_up)?num(a.p_up*100,0)+"% up":valid(a.observed)?e(a.observed)+"m":""}</span></div>
      <svg class="${tone(a.direction)}" viewBox="0 0 80 120" stroke="currentColor" stroke-width="2" role="img" aria-label="${label} candle · ${e(a.direction)}">${shape}</svg>
      ${[["Body",a.body_pct],["Upper wick",a.upper_pct],["Lower wick",a.lower_pct],["Reversal",a.reversal_pct]].map(([k,v])=>
        `<div class="ex-row"><span class="muted">${k}</span><b class="mono">${pct(v,k==="Reversal")}</b></div>`).join("")}
    </div>`;
  }
  const pair = (a,b,x,y) => `<div class="ex-pair">${candle(a,x)}${candle(b,y)}</div>`;
  function score(s) {
    return s?.n ? `${e(s.correct)} / ${e(s.n)} correct · ${num(s.correct/s.n*100,1)}%` : "No settled predictions";
  }
  function forecastCard(f,i) {
    const frozen=f.frozen;
    return `<article class="card">
      <div class="ex-row"><h3>${e(tf(f.minutes))}</h3><small class="muted">${score(f.score)}</small></div>
      ${pair(f.current,f.next,"Current",f.next?.preview===false?"Next · fixed":"Next · preview")}
      <p class="help">Frozen for this candle · ${frozen?tag(frozen.direction):"Awaiting first forecast"}</p>
      ${inspect("forecast",i,"Accuracy and model")}</article>`;
  }
  function forecastInfo(f,validation) {
    const err=x=>valid(x)?num(x,2)+" pp":dash;
    const s=f.score||{},model=f.next||f.frozen||{};
    const holdout=validation?.frames?.[String(f.minutes)];
    return `<p class="help">Next is a changing preview. Scores use a saved prediction issued before its target settled. The two drawings are scaled independently. Percent up is a model score, not a guaranteed probability.</p>
      ${f.frozen?pair(f.frozen,f.current,"Frozen","Current"):""}
      <h3>Recorded direction · ${score(s)}</h3>
      <p class="help">Mean absolute shape errors in percentage points</p>
      ${steps([["Body",err(s.body_mae)],["Upper wick",err(s.upper_mae)],["Lower wick",err(s.lower_mae)],["Reversal",err(s.reversal_mae)]])}
      <h3>Model</h3>${steps([["Version",model.model],["Training rows",model.sample_size],["Clock covered",model.in_sample_clock==null?dash:model.in_sample_clock?"Yes":"No"]])}
      ${holdout?`<p>Historical holdout · ${e(holdout.correct)} / ${e(holdout.n)} correct (${num(holdout.accuracy_pct,1)}%). Always SELL scored ${num(holdout.baseline_pct,1)}%.</p>`:""}
      <p>This estimate is for observation. It cannot qualify a trade.</p>
      <h3>Reversal</h3><p>Prior minute closes below the open weight the rebound from the low. Closes above the open weight the pullback from the high. Subtract the weighted pullback from the rebound and divide by range, expressed as a percentage.</p>`;
  }
  function show(label,html) {
    const d=document.getElementById("inspect");
    document.getElementById("inspect-title").textContent=label;
    document.getElementById("inspect-content").innerHTML=html;
    d.showModal();
    d.scrollTop=0;
  }
  function historyDetail(row) {
    const detail=row.detail||{};
    const title=[row.day,row.key,"·",row.status].join(" ");
    const evidence=(detail.evidence?.cards||[]).map(c=>
      `<details><summary>${e(tf(c.minutes))} · Stored readings</summary>
        <table><thead><tr><th>Parameter</th><th>Value</th><th>Buy</th><th>Sell</th></tr></thead>
        <tbody>${c.rows.map(r=>`<tr><td>${e(r.label)}</td><td>${e(value(r))}</td><td>${e(r.buy)}</td><td>${e(r.sell)}</td></tr>`).join("")}</tbody></table></details>`).join("");
    const html=row.kind==="forecast" ? pair(detail.prediction,detail.actual,"Prediction","Actual")+
      `<p class="help">${row.status==="UNSCORED"?"Incomplete coverage · excluded":row.correct==null?"Awaiting result":row.correct?"Direction matched":"Direction missed"}</p>` :
      slotInfo(detail)+(evidence?`<h3>Decision snapshot · ${time(detail.decision_ms)} IST</h3>${evidence}`:"");
    show(title,html);
  }
  return {e,num,hm,time,tf,tag,tone,steps,show,slotCard,slotInfo,overview,metricCard,metricInfo,checklist,slotChecks,forecastCard,forecastInfo,historyDetail};
})();
