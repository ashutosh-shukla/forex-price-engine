/* A journal entry records an existing broker execution linked to a paper trade. */
class ManualFillJournal {
  constructor(symbol) {
    this.symbol = symbol;
    this.generation = 0;
    this.trade = null;
    this.pending = new Map();
    this.byId = id => document.getElementById(id);
    this.byId("fill-form").addEventListener("submit",event => { event.preventDefault(); this.save(); });
    this.byId("fill-close").addEventListener("click",() => this.close());
  }

  close() {
    this.generation++;
    this.trade = null;
    this.byId("manual").hidden = true;
  }

  async open(trade) {
    const generation = ++this.generation;
    this.trade = trade;
    this.byId("manual").hidden = false;
    this.byId("fill-form").reset();
    this.byId("fill-time").value = fmtIST(Date.now()).replace(" ","T");
    this.byId("fill-linked").textContent = trade.setup + " · " + trade.side + " · paper entry " +
      StrategyView.unitValue(trade.entry,"$") + " at " + StrategyView.stamp(trade.entry_ms) + " IST";
    this.byId("fill-summary").textContent = "";
    this.byId("fill-history").textContent = "";
    this.byId("fill-status").textContent = "Loading recorded broker fills…";
    this.byId("fill-save").disabled = true;
    this.byId("manual-title").focus();
    try {
      await this.refresh(trade,generation);
      if (generation === this.generation) this.byId("fill-status").textContent = "";
    } catch(e) {
      if (generation === this.generation) this.byId("fill-status").textContent = "Journal unavailable · " + e.message;
    } finally {
      if (generation === this.generation) this.byId("fill-save").disabled = false;
    }
  }

  async call(path, config) {
    const cancel = new AbortController();
    const timeout = setTimeout(() => cancel.abort(),10000);
    try { return await api(path,{...config,admin:true,signal:cancel.signal}); }
    finally { clearTimeout(timeout); }
  }

  async refresh(trade,generation) {
    const params = new URLSearchParams({symbol:this.symbol,trade_id:trade.id});
    const data = await this.call("/v1/strategies/manual-fills?" + params,{});
    if (generation !== this.generation) return;
    const s = data.summary || {}, v = StrategyView;
    const amount = value => typeof value === "string" && /^-?\d+(\.\d+)?$/.test(value) ? value : v.number(value,8);
    const fields = [["Entry ounces",s.entry_qty],["Exit ounces",s.exit_qty],["Open ounces",s.open_qty],
      ["Average entry · USD/oz",s.entry_vwap],["Average exit · USD/oz",s.exit_vwap],["Realized net · USD",s.realized_net_usd]];
    this.byId("fill-summary").innerHTML = '<div class="strategy-values">' +
      fields.map(([k,n])=>v.stat(k,amount(n))).join("")+'</div>';
    const fills = data.fills || [];
    this.byId("fill-history").innerHTML = !fills.length ? v.dim("No broker fills recorded for this paper trade.") :
      '<div class="tablewrap"><table><thead><tr><th>Execution time · IST</th><th>Leg</th><th>USD/oz</th><th>Quantity · oz</th><th>Fee · USD</th></tr></thead><tbody>' +
      fills.map(f=>'<tr>'+[v.stamp(f.ts_ms),f.leg,amount(f.price),amount(f.quantity),amount(f.fee_usd)].map(x=>'<td>'+v.text(x)+'</td>').join("")+'</tr>').join("")+'</tbody></table></div>';
  }

  retryKey(tradeId, body) {
    const key = "pe_fill_retry_" + this.symbol + "_" + tradeId;
    const fingerprint = JSON.stringify(body);
    let previous = this.pending.get(key);
    try { previous = JSON.parse(sessionStorage.getItem(key)) || previous; } catch {}
    if (previous?.fingerprint === fingerprint) return {key, id:previous.id};
    const id = this.newId();
    const record = {fingerprint,id};
    this.pending.set(key,record);
    try { sessionStorage.setItem(key,JSON.stringify(record)); } catch {}
    return {key,id};
  }

  newId() {
    if (crypto.randomUUID) return crypto.randomUUID();
    const bytes = crypto.getRandomValues(new Uint8Array(16));
    bytes[6] = (bytes[6] & 15) | 64;
    bytes[8] = (bytes[8] & 63) | 128;
    const hex = Array.from(bytes,n=>n.toString(16).padStart(2,"0")).join("");
    return [hex.slice(0,8),hex.slice(8,12),hex.slice(12,16),hex.slice(16,20),hex.slice(20)].join("-");
  }

  async save() {
    const el = this.byId, generation = this.generation, trade = this.trade;
    if (!trade || el("fill-save").disabled || !el("fill-form").reportValidity()) return;
    const local = el("fill-time").value;
    const body = {symbol:this.symbol,trade_id:trade.id,leg:el("fill-leg").value,
      ts_ms:Date.parse(local + "+05:30"),price:el("fill-price").valueAsNumber,
      quantity:el("fill-qty").valueAsNumber,fee_usd:el("fill-fee").valueAsNumber};
    if (!Number.isFinite(body.ts_ms) || !(body.price>0) || !(body.quantity>0) || !(body.fee_usd>=0)) {
      el("fill-status").textContent = "Enter the execution time, a positive price and quantity, and a fee of zero or more."; return;
    }
    el("fill-save").disabled=true;
    el("fill-status").textContent = "Saving broker fill…";
    try {
      const {id,key} = this.retryKey(trade.id,body);
      await this.call("/v1/strategies/manual-fills",{method:"POST",body:{...body,fill_id:id}});
      this.pending.delete(key);
      try { sessionStorage.removeItem(key); } catch {}
      if (generation !== this.generation) return;
      el("fill-price").value = ""; el("fill-qty").value = "";
      el("fill-status").textContent = "Broker fill recorded.";
      try { await this.refresh(trade,generation); }
      catch { if (generation === this.generation) el("fill-status").textContent = "Broker fill recorded. Reopen the journal to refresh its totals."; }
    } catch(e) {
      if (generation === this.generation) el("fill-status").textContent = "Could not confirm this fill · " + e.message + ". Retry with the same values to reuse its ID.";
    } finally {
      if (generation === this.generation) el("fill-save").disabled=false;
    }
  }
}
