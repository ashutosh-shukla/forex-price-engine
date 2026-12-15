/* Present backend facts without running a second implementation of the rules in the browser. */
const StrategyView = (() => {
  const dash = "—";
  const text = value => esc(value === null || value === undefined || value === "" ? dash : value);
  const printable = value => String(value).replaceAll("_", " ").toLowerCase();
  const number = (value, places = 3) => Number.isFinite(value) ? Number(value.toFixed(places)).toString() : dash;
  const unitValue = (value, unit) => {
    if (value === null || value === undefined) return dash;
    if (Array.isArray(value)) return value.map(v => unitValue(v, unit)).join(" to ");
    if (typeof value !== "number") return String(value);
    const n = number(value, unit === "$" ? 3 : 6);
    return unit === "$" ? "$" + n : n + (unit === "%" ? "%" : unit ? " " + unit : "");
  };
  const stamp = ms => Number.isFinite(ms) && ms > 0 ? fmtIST(ms) : dash;
  const stat = (label, value) => '<div class="strategy-value"><small>' + text(label) + '</small><strong>' + text(value) + '</strong></div>';
  const values = pairs => '<div class="strategy-values">' + pairs.map(([label, value]) => stat(label, value)).join("") + '</div>';
  const dim = label => '<p class="muted">' + text(label) + '</p>';
  const stateClass = state => ["HOLD","ENTRY_READY","PAPER_ENTRY","PROTECTED"].includes(state) ? "ready" :
    ["WATCH","CONFIRMED","WARNING","PROTECT_PENDING"].includes(state) ? "pending" : "quiet";
  const badge = (state, label) => '<span class="signal-state ' + stateClass(state) + '">' + text(label || state) + '</span>';

  function required(c) {
    if(c.threshold==null)return "waiting for reference";
    const sign=({">=":"≥","<=":"≤",between:"between",inside:"inside"})[c.operator] || c.operator || "";
    return [sign,unitValue(c.threshold,c.unit)].filter(Boolean).join(" ");
  }

  // The shaded band passes the check. The marker locates the live reading.
  function gauge(c) {
    if (!Number.isFinite(c?.value)) return "";
    const bounds=Array.isArray(c.threshold) ? c.threshold : [c.threshold];
    if (!bounds.length || !bounds.every(Number.isFinite)) return "";
    const low=Math.min(c.value,...bounds), high=Math.max(c.value,...bounds);
    const pad=Math.max((high-low)*.18,Math.abs(c.value)*.00001,.000001);
    const pos=v=>100*(v-low+pad)/(high-low+2*pad);
    let a=0,b=100;
    if ([">",">="].includes(c.operator)) a=pos(bounds[0]);
    else if (["<","<="].includes(c.operator)) b=pos(bounds[0]);
    else if (bounds.length===2) { a=pos(bounds[0]); b=pos(bounds[1]); }
    else return "";
    return '<span aria-hidden="true" class="check-gauge"><i style="left:'+a+'%;width:'+Math.max(0,b-a)+'%"></i><b style="left:'+pos(c.value)+'%"></b></span>';
  }

  function readings(card) {
    const closed=new Map((card.all_checks || card.checks || []).map(c=>[[c.stage,c.key,c.label].join("|"),c]));
    const live=new Map((card.all_live_checks || card.live_checks || []).map(c=>[[c.stage,c.key,c.label].join("|"),c]));
    const keys=[...new Set([...closed.keys(),...live.keys()])];
    if (!keys.length) return dim(card.state==="DISARMED" ? "Choose Buy or Sell to arm this strategy." : "Waiting for candle evidence.");
    let heading="";
    return keys.map(key=>{
      const c=closed.get(key),l=live.get(key),ref=l || c;
      const stage=ref.stage || "", changed=stage!==heading; heading=stage;
      const outcome=c?.value==null || c.threshold==null || c.passed==null ? "Missing" : c.passed ? "Pass" : "Wait";
      const labels=l && c && required(l)!==required(c) ? "Live requires "+required(l)+" · Close required "+required(c) : "Requires "+required(ref);
      const stageLabel=changed ? '<h3 class="check-stage">'+text(printable(stage))+'</h3>' : '';
      return stageLabel+'<div class="check-reading"><div><strong>'+text(ref.label || key)+'</strong><small>'+text(labels)+'</small></div>'+
        '<div class="check-values"><span>Live <b>'+text(unitValue(l?.value,ref.unit))+'</b></span><span>Close <b>'+text(unitValue(c?.value,ref.unit))+'</b></span></div>'+
        gauge(l)+'<small class="check-status '+(outcome==="Pass"?"passed":"")+'">Close · '+outcome+'</small></div>';
    }).join("");
  }

  function cardHtml(card, symbol, supplement="") {
    const checks=card.checks || [], passed=checks.filter(c=>c.passed===true).length;
    const url="strategies.html?"+new URLSearchParams({card:card.id,symbol});
    const side=["BUY","SELL"].includes(card.side) ? card.side : "OFF";
    return '<article class="card strategy-card side-'+side+'"><div class="card-title"><h2>'+text(card.name)+'</h2>'+
      '<span class="bias-tag">'+side+'</span></div><p class="muted">'+text(card.description)+'</p>'+
      '<div class="stage-state"><b>'+text(printable(card.phase || card.state || "waiting"))+'</b><span>'+text(card.state==="HOLD" && card.hold_side ? "holding "+card.hold_side : printable(card.state || "waiting"))+'</span></div>'+
      (card.deadline_ms ? '<p class="help">Window ends '+text(stamp(card.deadline_ms))+' IST · Level '+text(unitValue(card.level,"$"))+'</p>' : '')+
      '<div class="check-count">'+passed+' / '+checks.length+' closed checks passed</div><progress aria-label="Closed checks passed" max="'+Math.max(checks.length,1)+'" value="'+passed+'"></progress>'+
      '<div class="card-readings" tabindex="0" aria-label="Parameter readings">'+readings(card)+supplement+'</div>'+
      '<a class="detail-link" href="'+text(url)+'" target="_blank" rel="noopener" aria-label="Description and readings for '+text(card.name)+', opens in a new tab">Description &amp; readings ↗</a></article>';
  }

  function checkRows(checks) {
    if (!checks.length) return '<tr><td colspan="4" class="muted">Waiting for an eligible reading.</td></tr>';
    return checks.map(c => {
      const missing = c.value == null || c.threshold == null;
      const result = missing ? "Missing" : c.passed === true ? "Pass" : c.passed === false ? "Fail" : "Pending";
      const sign = {">=":"≥","<=":"≤",between:"between",inside:"strictly inside"}[c.operator] || c.operator || "";
      return '<tr><td>' + text(c.label) + '</td><td class="mono">' + text(unitValue(c.value,c.unit)) + '</td><td class="mono">' +
        text([sign, unitValue(c.threshold,c.unit)].filter(Boolean).join(" ")) + '</td><td class="' +
        (result === "Pass" ? "up" : result === "Fail" ? "down" : "muted") + '">' + result + '</td></tr>';
    }).join("");
  }

  function checkTable(label,checks) {
    return '<div class="tablewrap"><table class="readings"><caption>'+text(label)+'</caption><thead><tr><th>Parameter</th><th>Actual</th><th>Required</th><th>Check</th></tr></thead><tbody>'+
      checkRows(checks)+'</tbody></table></div>';
  }

  function position(board) {
    const p = board.position;
    if (!p) return dim("Flat · waiting for the next eligible paper entry.");
    const direction = p.side === "BUY" ? 1 : -1;
    const openPoints = Number.isFinite(board.last_mid) && Number.isFinite(p.entry) ? (board.last_mid-p.entry)*direction : null;
    const stage = p.protected ? "PROTECTED" : p.protect_from_ms ? "PROTECT_PENDING" : "HOLD";
    return badge(stage, printable(stage)) + values([
      ["Owner",p.setup],["Side",p.side],["Entry · IST",stamp(p.entry_ms)],["Paper fill",unitValue(p.entry,"$")],
      ["Active stop",unitValue(p.stop,"$")],["Target",unitValue(p.target_price,"$")],["Open points · gross",number(openPoints)],
      ["Planned net reward / initial risk", p.risk_points + p.cost_points > 0 ?
        number((p.target_points - p.cost_points)/(p.risk_points + p.cost_points)) + " to 1" : "—"]
    ]) + (stage === "PROTECT_PENDING" ? dim("Stop change due " + stamp(p.protect_from_ms) + " IST") : "") +
      (p.warning ? '<p class="warn">Weakening · ' + text(typeof p.warning === "string" ? printable(p.warning) : "see signal journal") + '</p>' : '') +
      (p.data_gap ? dim("Feed gap during this position. Its observed path is incomplete.") : "");
  }

  function alert(e) {
    const p = e.payload || {}, t = p.trade || {};
    return '<small class="muted">Last trade alert · ' + text(stamp(e.ts_ms)) + ' IST</small><h2>' +
      text(printable(e.kind)) + ' · ' + text(e.side) + ' · ' + text(e.setup) + '</h2>' +
      (e.kind === "ENTRY_READY" ? values([["Paper reference",unitValue(t.entry ?? p.quote,"$")],["Stop",unitValue(t.stop,"$")],["Target",unitValue(t.target_price,"$")]]) :
       dim([p.reason,Number.isFinite(t.net) ? number(t.net)+" net points" : ""].filter(Boolean).join(" · ")));
  }

  function journal(events) {
    if (!events.length) return dim("No recorded signals yet.");
    return events.map(e => {
      const p = e.payload || {};
      const detail = [];
      if (typeof p.reason === "string") detail.push(printable(p.reason));
      if (Number.isFinite(p.level)) detail.push("level " + unitValue(p.level, "$"));
      if (Number.isFinite(p.trade?.entry)) detail.push("entry " + unitValue(p.trade.entry, "$"));
      if (Number.isFinite(p.trade?.net)) detail.push("net " + number(p.trade.net) + " pts");
      const groups = [["Watch",p.watch_checks],["Confirmation",p.confirm_checks],["Decision",p.checks]].filter(([,list]) => Array.isArray(list) && list.length);
      const evidence = groups.length ? '<details data-event="' + text(e.id) + '"><summary>Recorded checks</summary>' +
        groups.map(([stage,list])=>checkTable(stage,list)).join("")+'</details>' : '';
      return '<div class="journal-item"><time>' + text(stamp(e.ts_ms)) + '</time><div>' +
        badge(e.kind,printable(e.kind)) + ' ' + text([e.setup,e.side].filter(Boolean).join(" · ")) +
        '</div>' + (detail.length ? '<p class="muted">' + text(detail.join(" · ")) + '</p>' : '') + evidence + '</div>';
    }).join("");
  }

  function stats(rows, board, setup, side) {
    if (!board) return dim("Waiting for the current settings.");
    const match = rows.filter(r => (board.config_id ? r.config_id === board.config_id :
      r.version === board.version && r.target_points === board.target && r.cost_points === board.cost &&
      r.risk_mode === board.risk_mode && (r.risk_mode === "structure" || r.risk_points === board.risk) && r.window_minutes === board.window_minutes) &&
      (!setup || r.setup === setup) && (!side || r.side === side));
    const sum = key => match.reduce((s,r) => s + (Number(r[key]) || 0), 0);
    const closed = sum("closed");
    if (!closed) return dim("No closed paper trades for these settings" + (setup ? " and this selection." : "."));
    return values([["Closed trades",closed],["Reached target",sum("targets") + " / " + closed],
      ["Target rate",number(100 * sum("targets") / closed, 1) + "%"],["Positive net",number(100 * sum("positive") / closed, 1) + "%"],
      ["Mean net · points",number(sum("net_points")/closed)],["Total net · points",number(sum("net_points"))]]) +
      dim("Current rule version and bracket. Rates use closed paper trades.");
  }

  function trades(items, allowJournal = false) {
    if (!items.length) return dim("No paper trades in this view.");
    const rows = items.map(t => '<tr>' +
      [stamp(t.entry_ms),t.setup,t.side,number(t.entry),number(t.stop),number(t.target_price),stamp(t.exit_ms),
       number(t.exit), t.reason || t.status,number(t.net),t.version].map(v=>'<td>'+text(v)+'</td>').join("") +
       (allowJournal ? '<td><button type="button" class="ghost" data-trade="'+text(t.id)+'">Broker fills</button></td>' : '')+'</tr>').join("");
    return '<div class="tablewrap"><table><thead><tr>' +
      ["Entry time","Rule","Side","Paper entry","Stop","Target","Exit time","Exit price","Outcome","Net pts","Version"].map(v=>'<th>'+v+'</th>').join("") +
      (allowJournal ? '<th>Journal</th>' : '')+'</tr></thead><tbody>'+rows+'</tbody></table></div>';
  }
  return {text,printable,number,unitValue,stamp,stat,values,dim,cardHtml,readings,required,checkRows,checkTable,position,alert,journal,stats,trades};
})();
