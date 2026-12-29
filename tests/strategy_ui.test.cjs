const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const {StrategyEventFeed, strategyTones} = require("../app/ui/js/strategy-alerts.js");

const stored = new Map();
const ctx = vm.createContext({URLSearchParams,crypto:require("node:crypto").webcrypto,
  sessionStorage:{getItem:k=>stored.get(k) ?? null,setItem:(k,v)=>stored.set(k,v),removeItem:k=>stored.delete(k)}});
const ui = path.join(__dirname,"../app/ui/js");
for (const source of ["common.js","strategy-view.js","strategy-fills.js"]) {
  vm.runInContext(fs.readFileSync(path.join(ui,source),"utf8"),ctx);
}
const view = vm.runInContext("StrategyView",ctx);
const now = 1900000000000;
const row = (cursor, ts = now) => ({cursor,ts_ms:ts,kind:"WATCH",id:"id"+cursor});
const page = (cursor,events,has_more=false) => ({cursor,events,has_more});

test("initial and repeated journal records stay silent", () => {
  const feed = new StrategyEventFeed();
  assert.deepEqual(feed.accept(page(1,[row(1)]),now),[]);
  assert.deepEqual(feed.accept(page(2,[row(1),row(2)]),now).map(e=>e.cursor),[2]);
  assert.deepEqual(feed.accept(page(2,[row(2)]),now),[]);
  assert.deepEqual(feed.rows.map(e=>e.cursor),[2,1]);
});
test("reconnecting and multi-page backlog never rings historical alerts", () => {
  const feed = new StrategyEventFeed();
  feed.accept(page(2,[row(2)]),now);
  feed.interrupted();
  assert.deepEqual(feed.accept(page(3,[row(3)],true),now),[]);
  assert.deepEqual(feed.accept(page(5,[row(4),row(5)]),now),[]);
  assert.deepEqual(feed.accept(page(6,[row(6)]),now).map(e=>e.cursor),[6]);
  assert.deepEqual(feed.accept(page(7,[row(7,now-60000)]),now),[]);
  assert.equal(feed.rows[0].cursor,7);
});
test("cursor progresses past silent rows and windows with zero history", () => {
  const feed = new StrategyEventFeed();
  feed.accept(page(0,[]),now);
  feed.accept(page(1,[row(1,now+30000)]),now);
  assert.equal(feed.cursor,1);
  assert.deepEqual(feed.accept(page(2,[row(2)]),now).map(e=>e.cursor),[2]);
});
test("sounds for entry, protection, exit and warnings are distinct", () => {
  assert.equal(new Set(Object.values(strategyTones).map(x=>x.join(","))).size,Object.keys(strategyTones).length);
  assert.ok(strategyTones.ENTRY_READY); assert.equal(strategyTones.PAPER_ENTRY,undefined);
});
test("parameter readings preserve zero, show missing and keep bands and units", () => {
  const html = view.checkRows([{label:"Tilt < current",value:0,operator:">=",threshold:0,unit:"ratio",passed:true},
    {label:"Box",value:null,operator:"between",threshold:[3,4],unit:"$",passed:false}]);
  assert.match(html,/Tilt &lt; current/);
  assert.match(html,/0 ratio/); assert.match(html,/\$3 to \$4/); assert.match(html,/Missing/);
});
test("detail navigation encodes its query and escapes external values", () => {
  const html = view.cardHtml({id:"box",name:"<x>",branches:[]},"XAU_USD");
  assert.match(html,/&lt;x&gt;/); assert.match(html,/target="_blank" rel="noopener"/);
  assert.match(html,/card=box&amp;symbol=XAU_USD/);
});
test("historical counts exclude other configurations and closed-trade rates are weighted", () => {
  const board = {config_id:"live"};
  const rows = [
    {config_id:"live",setup:"A+",side:"SELL",closed:2,targets:1,positive:1,net_points:3},
    {config_id:"live",setup:"A+",side:"BUY",closed:8,targets:1,positive:2,net_points:-8},
    {config_id:"other",setup:"A+",side:"BUY",closed:90,targets:90,positive:90,net_points:800}];
  assert.match(view.stats(rows,board),/20%/);
  assert.match(view.stats(rows,board,"A+","BUY"),/12\.5%/);
  assert.match(view.stats(rows,board,"G","BUY"),/No closed paper trades/);
});
test("journal renders saved checks and escapes feed-supplied text", () => {
  const markup = view.journal([{id:'a"b',ts_ms:now,kind:"ENTRY_READY",setup:"A+",side:"BUY",
    payload:{reason:"<img>",confirm_checks:[{label:"<test>",value:0,operator:">",threshold:-1,unit:"ratio",passed:true}]}}]);
  assert.match(markup,/Recorded checks/); assert.match(markup,/&lt;img&gt;/); assert.match(markup,/&lt;test&gt;/);
  assert.doesNotMatch(markup,/<img>|<test>/);
});
test("position view uses signed midpoint points for a short and flags protection and missing tape", () => {
  const html = view.position({last_mid:2498.5,position:{side:"SELL",entry:2500,target_price:2492,stop:2503,protect_from_ms:now,data_gap:true}});
  assert.match(html,/protect pending/); assert.match(html,/1\.5/); assert.match(html,/Feed gap/);
});

test("manual broker journal reuses a UUID for retries and scopes it to trade and input", () => {
  const journal = vm.runInContext('Object.assign(Object.create(ManualFillJournal.prototype),{symbol:"XAU_USD",pending:new Map()})',ctx);
  const replica = vm.runInContext('Object.assign(Object.create(ManualFillJournal.prototype),{symbol:"XAU_USD",pending:new Map()})',ctx);
  const body={leg:"ENTRY",ts_ms:now,quantity:.2,price:3600,fee_usd:0};
  const first=journal.retryKey("trade-1",body);
  assert.match(first.id,/^[a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}$/);
  assert.equal(replica.retryKey("trade-1",body).id,first.id);
  assert.notEqual(journal.retryKey("trade-2",body).id,first.id);
  assert.notEqual(journal.retryKey("trade-1",{...body,fee_usd:.1}).id,first.id);
});
test("broker journal actions are linked to the corresponding paper trades", () => {
  const item={id:'x"y',setup:"A+",side:"SELL",entry:3600,status:"OPEN"};
  assert.doesNotMatch(view.trades([item]),/data-trade/);
  assert.match(view.trades([item],true),/data-trade="x&amp;quot;y"|data-trade="x&quot;y"/);
});

const explorer = require("../app/ui/js/explorer.js");
const plots = require("../app/ui/js/strategy-plots.js");

test("forming readings can pass independently while closed trigger evidence still waits",()=>{
  const check={key:"jump",label:"With-side jump",stage:"proof",value:0,operator:">=",threshold:.6,unit:"$",passed:false};
  const live={...check,value:.75,passed:true};
  const html=view.cardHtml({name:"Reversal",side:"BUY",id:"reversal",state:"WATCH",phase:"rejection",
    checks:[check],all_checks:[check],live_checks:[live],all_live_checks:[live]},"XAU_USD");
  assert.match(html,/0 \/ 1 closed checks passed/);
  assert.match(html,/Live <b>\$0.75/); assert.match(html,/Close <b>\$0</);assert.match(html,/Close · Wait/);
  assert.match(html,/Requires ≥ \$0.6/);assert.match(html,/class="check-gauge"/);
  assert.doesNotMatch(html,/side-SELL/);
});

test("missing forming readings never inherit the last completed value",()=>{
  const markup=view.readings({checks:[{key:"w",label:"Wick",value:.75,threshold:.5,operator:">=",passed:true}],live_checks:[]});
  assert.match(markup,/Live <b>—/);assert.match(markup,/Close · Pass/);
});

test("each explorer filter combines numeric comparisons, ranges, and case-insensitive text",()=>{
  const rows=[{t:1,v:3,stage:"Ranging"},{t:2,v:4,stage:"RANGING"},{t:3,v:null,stage:"Ranging"},{t:4,v:6,stage:"holding"}];
  assert.deepEqual(explorer.selectRows(rows,{v:"3..4",stage:"rang"},null),rows.slice(0,2));
  assert.deepEqual(explorer.selectRows(rows,{v:"≥4"},null),[rows[1],rows[3]]);
  assert.equal(explorer.predicate("< 0")(-.01),true);assert.equal(explorer.predicate("< 0")(null),false);
});

test("column sort cycles and sees all loaded minutes, with missing values last",()=>{
  const rows=[{v:11},{v:2},{v:0},{v:null}];
  const asc=explorer.nextSort(null,"v"),desc=explorer.nextSort(asc,"v");
  assert.deepEqual(explorer.selectRows(rows,{},asc).map(x=>x.v),[0,2,11,null]);
  assert.deepEqual(explorer.selectRows(rows,{},desc).map(x=>x.v),[11,2,0,null]);
  assert.equal(explorer.nextSort(desc,"v"),null);
  assert.deepEqual(explorer.selectRows(rows,{},null),rows);
});

test("correlation reports positive and negative r, and hides undefined or undersized samples",()=>{
  assert.equal(plots.pearson([[0,1],[1,2],[2,3]]),1);
  assert.equal(plots.pearson([[0,2],[1,1],[2,0]]),-1);
  assert.equal(plots.pearson([[0,2],[0,1],[0,0]]),null);
  assert.equal(plots.pearson([[0,0],[1,1]]),null);
});

test("one jump can have distinct size, dominance and counter-tick thresholds at the same stage",()=>{
  const common={key:"max_jump_up",stage:"confirm",value:.45,unit:"$",operator:">",passed:true};
  const size={...common,label:"Jump floor",threshold:.4},dominance={...common,label:"Beats opposing jump",threshold:.3};
  const html=view.readings({all_checks:[size,dominance],all_live_checks:[size,{...dominance,threshold:.6,passed:false}]});
  assert.match(html,/Jump floor/); assert.match(html,/Beats opposing jump/);
  assert.match(html,/Live requires &gt; \$0.6 · Close required &gt; \$0.3/);
});

