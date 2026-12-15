/* The operator chooses a direction. The server owns every strategy decision and fill. */
(() => {
  const el = id => document.getElementById(id);
  const url = new URL(location.href);
  const symbol = url.searchParams.get("symbol") || "XAU_USD";
  const cardId = url.searchParams.get("card");
  const selected = cardId || "";
  const view = StrategyView;
  const sounds = new StrategySounds();
  let fills;
  const feed = new StrategyEventFeed();
  let board = null, lastBoardAt = 0, stateFailed = false, stopped = false, syncing = false;
  let storedStats = null, lastHistory = 0, tradeRows = [], before = null, moreBusy = false, paged = false;
  const scope = 0;
  let timer, journalTimer, journalBusy=false, directionBusy=false, requestEpoch=0, plots;

  const endpoint = (name, params = {}) => "/v1/strategies/" + name + "?" +
    new URLSearchParams({symbol, ...params});
  async function get(name, params) {
    const cancel = new AbortController();
    const timeout = setTimeout(() => cancel.abort(), 7500);
    try { return await api(endpoint(name, params), {admin:true,signal:cancel.signal}); }
    finally { clearTimeout(timeout); }
  }
  const selectedCard = () => board?.cards?.find(c => c.id === cardId);
  const serverNow = () => (board?.now_ms || lastBoardAt || Date.now()) + (lastBoardAt ? Date.now() - lastBoardAt : 0);
  const historyScope = () => cardId && selected ? {setup:selected} : {};

  function replace(id, markup) {
    const node = el(id);
    if (node._lastMarkup === markup) return;
    const opened = new Set(Array.from(node.querySelectorAll("details[open]"), d => d.dataset.event));
    const cardScroll = id==="overview" ? Array.from(node.querySelectorAll(".card-readings"),x=>x.scrollTop) : [];
    const focusIndex = id==="overview" ? Array.from(node.querySelectorAll(".card-readings,.detail-link")).indexOf(document.activeElement) : -1;
    node.innerHTML = markup;
    if (cardScroll.length) node.querySelectorAll(".card-readings").forEach((x,i)=>{x.scrollTop=cardScroll[i] || 0;});
    if (focusIndex>=0) node.querySelectorAll(".card-readings,.detail-link")[focusIndex]?.focus({preventScroll:true});
    if (opened.size) for (const d of node.querySelectorAll("details")) d.open = opened.has(d.dataset.event);
    node._lastMarkup = markup;
  }
  function notice(msg, tone) {
    el("message").textContent = msg;
    el("message").className = "banner " + tone;
  }
  function errorText(e) {
    if (e.status === 401 || e.status === 403) return "Access denied. Check the admin key in the API console.";
    return e.message || "Request failed";
  }
  function age(ms,now) { return Number.isFinite(ms) ? Math.max(0,Math.floor((now-ms)/1000)) + "s ago" : "waiting"; }

  function renderStatus() {
    if (!board || stateFailed) return;
    const stale = board.feed_stale || Date.now() - lastBoardAt > 20000;
    const status = String(board.status || (board.ready ? "ready" : "waiting"));
    const detail = typeof board.message === "string" ? " · " + board.message : "";
    setPill("pill-ws", stale || !board.ready ? "wait" : "ok", stale ? "Feed stale" : "Strategy feed");
    notice(String(symbol).replace("_","/") + " · " + view.printable(status) +
      (stale ? " · stale feed, check quote age" : "") + detail, stale || !board.ready ? "idle" : "running");
    const now = serverNow();
    const strip = [
      ["Latest midpoint",view.unitValue(board.last_mid,"$")],["Quote age",age(board.quote?.ts_ms ?? board.last_quote_ms,now)],
      ["Bid / ask",view.unitValue(board.quote?.bid,"$") + " / " + view.unitValue(board.quote?.ask,"$")],
      ["Latest 1m bar opens · IST",view.stamp(board.last_bar_ms)],["Entry window",board.window_minutes === 0 ? "Until session close" :
        (Number.isFinite(board.window_minutes) ? board.window_minutes + " min" : "—")],
      ["Target / risk",view.unitValue(board.target,"$")+" / "+(board.risk_mode === "structure" ? "Structure" : view.unitValue(board.risk,"$"))],
      ["Round-trip cost",view.unitValue(board.cost,"$")],["Bias",board.bias],["Version",board.version]
    ];
    replace("market-strip",strip.map(([k,v])=>view.stat(k,v)).join(""));
  }

  function showDetail() {
    if (!cardId || !board) return;
    const card = selectedCard();
    if (!card) {
      el("detail").hidden = true;
      if (board.cards?.length) notice("This strategy card is unavailable. Open All strategies to choose another.","idle");
      return;
    }
    el("detail").hidden = false;
    el("page-title").textContent = card.name;
    el("description").textContent = card.description;
    el("detail-name").textContent = "Rule and live readings";
    document.title = card.name + " · Price Engine";
    const when=card.deadline_ms ? view.stamp(card.deadline_ms)+" IST" : "—";
    replace("rule",view.values([["Trading direction",board.bias],["Stage",view.printable(card.state)],["Phase",view.printable(card.phase)],
      ["Latest decision",card.last_reason || "—"],["Decision level",view.unitValue(card.level,"$")],["Entry deadline",when],["Closed candle · IST",view.stamp(board.last_bar_ms)],
      ["Forming candle · IST",view.stamp(board.forming_ms)]]));
    el("readings-caption").textContent="Last close · current-stage trigger checks";
    replace("checks",view.checkRows(card.checks || []));
    replace("previous-checks",'<h3>All parameters</h3>'+view.readings(card));
    replace("box-context",cardContext(cardId));
  }

  function tickMeter(m) {
    return m?.side && m.side!=="OFF" ? view.values([["Counter-side ticks",m.counter_ticks],["Counter distance",view.unitValue(m.counter_distance,"$")],
      ["Last absorption · IST",view.stamp(m.last_absorption_ms)],["With-side jump",view.unitValue(m.last_absorption_jump,"$")],
      ["Prior counter move",view.unitValue(m.last_absorption_counter,"$")]]) : "";
  }
  function cardContext(id) {
    if(id==="continuation") {
      const meter=tickMeter(board.tick_meter);
      return meter ? '<h3 class="check-stage">Live tick sequence</h3>'+meter : "";
    }
    if(id!=="consolidation")return "";
    const box=board.box, f=board.forming_features;
    return view.values([["Forming 5m width",view.unitValue(f?.width5,"$")],["Forming 15m width",view.unitValue(f?.width15,"$")]])+
      (box ? view.values([["Frozen low",view.unitValue(box.low,"$")],["Frozen high",view.unitValue(box.high,"$")],
        ["Minutes used to form box",box.minutes],["First break",box.first_side || "waiting"],["Box expires · IST",view.stamp(box.expires_ms)]]) : "");
  }
  function directionControls() {
    for (const button of el("bias-control").querySelectorAll("button")) {
      button.disabled=directionBusy || !board;
      button.setAttribute("aria-pressed",String(button.dataset.bias===board?.bias));
    }
  }
  function showBoard(next) {
    board=next;lastBoardAt=Date.now();stateFailed=false;
    renderStatus();directionControls();showDetail();
    if(!cardId) {
      const markup=(board.cards || []).map(c=>view.cardHtml(c,symbol,cardContext(c.id))).join("");
      replace("overview",markup);
    }
    replace("position",view.position(board));renderHistory();plots?.update(board);
  }
  async function chooseBias(side) {
    if(directionBusy || !board || side===board.bias)return;
    directionBusy=true;requestEpoch++;directionControls();
    el("bias-status").textContent="Saving direction…";
    try {
      const next=await api(endpoint("bias"),{admin:true,method:"POST",body:{side}});
      showBoard(next);
      el("bias-status").textContent="Direction saved · "+next.bias;
    } catch(e) {el("bias-status").textContent="Save failed · "+errorText(e);}
    finally {directionBusy=false;directionControls();}
  }

  function renderHistory() {
    const matches = r => (!cardId || !selected || r.setup === selected);
    const relevant = feed.rows.filter(matches);
    replace("journal",view.journal(relevant.slice(0,60)));
    const last = relevant.find(e=>["ENTRY_READY","EXIT","WARNING","PROTECTED","PROTECT_PENDING","BREAKOUT","FAKEOUT","EXTENSION","CONFIRMED"].includes(e.kind));
    el("latest-alert").hidden = !last;
    if (last) replace("latest-alert",view.alert(last));
    if (storedStats !== null) replace("performance",view.stats(storedStats,board,cardId ? selected : null));
    replace("ledger",view.trades(tradeRows.filter(matches),true));
    el("more").hidden = before == null;
    el("more").disabled = moreBusy;
  }
  async function state() {
    if(directionBusy) return;
    const epoch=requestEpoch;
    try {
      const next=await get("state"); 
      if(epoch===requestEpoch && !stopped) showBoard(next);
    } catch (e) {
      if(epoch!==requestEpoch || stopped)return;
      stateFailed = true;
      notice(errorText(e) + (board ? " Last successful view at " + view.stamp(lastBoardAt) + " IST." : ""), "closed");
      setPill("pill-ws","bad","Strategy feed offline");
    }
  }

  async function events(version) {
    const current = feed;
    try {
      // At most four pages per poll. A large catch-up continues on the next poll.
      for (let i=0; i<4; i++) {
        const params = {...historyScope(),limit:60};
        if (current.cursor !== null) params.after = current.cursor;
        const page = await get("events",params);
        if (scope !== version || stopped) return;
        const recent = current.accept(page,serverNow());
        if (!stateFailed && board?.ready && !board.feed_stale && !cardId && Date.now()-lastBoardAt<20000) {
          sounds.play(recent);
        }
        if (!page.has_more) break;
      }
      el("event-status").textContent = "";
      renderHistory();
    } catch (e) {
      if (scope !== version) return;
      current.interrupted();
      el("event-status").textContent = "Signal journal unavailable · " + errorText(e);
    }
  }

  async function historyList(version, older) {
    const requestedBefore = before;
    const params = {...historyScope(),limit:40};
    if (older && requestedBefore != null) params.before = requestedBefore;
    try {
      const data = await get("trades",params);
      if (version !== scope || stopped) return;
      // Refreshing page one updates open records while retaining older pages requested by the trader.
      const next = new Map((older || paged ? tradeRows : []).map(t=>[t.id,t]));
      for (const t of data.trades || []) next.set(t.id,t);
      tradeRows = [...next.values()].sort((a,b)=>b.entry_ms-a.entry_ms || b.cursor-a.cursor);
      if (older || !paged) before = data.next_before ?? null;
      if (older) paged = true;
      renderHistory();
      el("trade-status").textContent = "";
    } catch(e) {
      if (version === scope) el("trade-status").textContent = "Trade history unavailable · " + errorText(e);
    }
  }

  async function stats(version) {
    try {
      const data = await get("stats", historyScope());
      if (version !== scope || stopped) return;
      storedStats = data.stats || [];
      el("performance-status").textContent = ""; renderHistory();
    } catch(e) {
      if (version === scope) el("performance-status").textContent = "Performance unavailable · " + errorText(e);
    }
  }

  async function poll() {
    if (stopped || syncing) return;
    syncing = true;
    const started=Date.now();
    try {
      await state();
      if (stopped) return;
    } finally {
      syncing=false;
      if(!stopped) timer=setTimeout(poll,Math.max(0,1000-(Date.now()-started)));
    }
  }

  async function pollJournal() {
    if(stopped || journalBusy)return;
    journalBusy=true;
    try {
      const work=[events(scope)];
      if(Date.now()-lastHistory>=12000) {
        lastHistory=Date.now();work.push(stats(scope));
        if(!moreBusy)work.push(historyList(scope,false));
      }
      await Promise.all(work);
    } finally {
      journalBusy=false;
      if(!stopped)journalTimer=setTimeout(pollJournal,2000);
    }
  }

  async function init() {
    mountNav("strategies.html");
    setPill("pill-ws","wait","Strategy feed");
    el("back").hidden = !cardId;
    el("overview").hidden = Boolean(cardId);
    el("bias-panel").hidden=Boolean(cardId);
    if (!cardId) el("bias-control").addEventListener("click",e=>{if(e.target.dataset.bias)chooseBias(e.target.dataset.bias);});
    {
      fills = new ManualFillJournal(symbol);
      el("ledger").addEventListener("click",e => {
        const button = e.target.closest("button[data-trade]");
        if (button) {
          const trade = tradeRows.find(r => String(r.id) === button.dataset.trade);
          if (trade) fills.open(trade);
        }
      });
    }
    el("sound").hidden = Boolean(cardId);
    plots=StrategyPlots.mount(el("strategy-plots"),()=>get("candles/recent",{limit:240}));
    el("more").addEventListener("click",async () => {
      if (before == null || moreBusy) return;
      const version = scope;
      moreBusy = true; el("more").disabled = true;
      await historyList(version,true);
      if (version === scope) { moreBusy=false; el("more").disabled=false; }
    });
    el("sound").addEventListener("click",async () => {
      const button = el("sound");
      button.disabled = true;
      try {
        if (sounds.enabled) sounds.disable(); else await sounds.enable();
        button.setAttribute("aria-pressed",String(sounds.enabled));
        button.textContent = sounds.enabled ? "Mute alert sounds" : "Enable alert sounds";
      } catch(e) { sounds.disable(); toast(e.message); }
      finally { button.disabled = false; }
    });
    await loadConfig(); checkApi();
    if (!App.adminKey) {
      notice("An admin key is required. Save it on the API console, then reload this page.","idle");
      el("sound").disabled = true; return;
    }
    window.addEventListener("pagehide",()=>{ stopped=true; clearTimeout(timer); clearTimeout(journalTimer); sounds.disable(); });
    window.addEventListener("pageshow",e=>{ if(e.persisted) location.reload(); });
    pollJournal();
    poll();
  }

  init().catch(e=>notice(errorText(e),"closed"));
})();
