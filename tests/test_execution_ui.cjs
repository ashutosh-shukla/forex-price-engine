/* Run from the project root with node --test tests/test_execution_ui.cjs */
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const ui = path.join(__dirname,"../app/ui");
const source = file=>fs.readFileSync(path.join(ui,file),"utf8");
const elements = {};
const sandbox = vm.createContext({
  document: {getElementById(id){return elements[id] ||= {showModal(){}};}}
});
for(const s of ["js/common.js","js/execution-view.js"])vm.runInContext(source(s),sandbox);
const v=vm.runInContext("ExecutionView",sandbox);
const time=Date.parse("2026-12-14T13:00:00Z");
const slot={slot:"18:30",name:"Opposing pressure",side:"SELL",reason:"Frozen",state:"READY",
  description:"<input>",alert_ms:time-60000,entry_ms:time,deadline_ms:time+1800000,
  checks:[{label:"Pressure",passed:true,required:"Vote +1",value:.025}]};
test("Both private pages have local resources and use the admin API",()=>{
  for(const page of ["execution","execution-history"]){
    const html=source(page+".html");
    for(const match of html.matchAll(/(?:src|href)="([^"#]+)"/g))assert.ok(source(match[1]).length);
    assert.ok(source("js/common.js").includes(page+".html"));
    const file=source("js/"+page+".js");
    assert.match(file,/\/v1\/execution/);
    assert.match(file,/admin:\s*true/);
    assert.doesNotMatch(file,/method:\s*["'](?:POST|DELETE|PUT)/);
  }
});
test("quotes preserve unavailable values and show daily direction",()=>{
  const html=v.overview({locked:true,side:"SELL",weekday_note:"<svg>",tokyo:{net:0,count:1,expected:360}},{mid:null,stale:true});
  assert.match(html,/Last midpoint/);
  assert.match(html,/current sell|sell current/);
  assert.match(html,/0\.000/);
  assert.doesNotMatch(html,/<svg>|NaN|undefined/);
});
test("Readiness and decision checks have direction, time and explicit stale state",()=>{
  const html=v.slotCard(slot,0,false);
  assert.match(html,/18:29/);assert.match(html,/18:30/);assert.match(html,/19:00/);
  assert.match(v.slotCard(slot,0,true),/Updates paused/);
  assert.match(v.slotInfo(slot),/Vote \+1/);
  assert.doesNotMatch(v.slotInfo(slot),/<input>/);
  const failed={...slot,state:"SKIP",checks:[{label:"Wrong side",passed:false}]};
  assert.match(v.slotCard(failed,0,false),/Failed · Wrong side/);
  assert.match(v.slotChecks([{passed:null}]),/WAIT/);
});
test("Long cards expose every backend threshold, context and formula",()=>{
  const rows=Array.from({length:29},(_,i)=>({key:"k",label:"Marker "+i,value:.01,unit:"%",signal:"WAIT",
    buy:"> 0",sell:"< 0",formula:"A & B",meaning:"Check",priority:9}));
  const card={minutes:30,rows,forming:true,covered:2,closes_ms:time};
  assert.doesNotMatch(v.metricCard(card,0,false),/Marker 28/);
  const html=v.metricCard(card,0,true);
  assert.match(html,/Marker 28/);
  assert.match(html,/&lt; 0/);
  assert.match(v.metricInfo(rows[0]),/9\/10/);
  assert.match(v.metricInfo(rows[0]),/A &amp; B/);
});
test("Each scored horizon shows one current candle and one estimated candle",()=>{
  for(const n of [15,30,60]){
    const c={start_ms:time,end_ms:time+n*60000,open:1,close:3,low:0,high:4,body_pct:50,
      upper_pct:25,lower_pct:25,reversal_pct:-2,direction:"BUY",observed:1};
    const f={minutes:n,current:c,next:{...c,preview:true,p_up:.65},score:{n:5,correct:2}};
    const html=v.forecastCard(f,0);
    assert.equal(html.match(/<svg/g).length,2);
    assert.match(html,/2 \/ 5 correct/);assert.match(html,/65% up/);assert.match(html,/-2.0%/);
    assert.match(v.forecastCard({minutes:n},0),/No settled predictions/);
    v.historyDetail({kind:"forecast",day:"2026-12-14",key:n+"m",correct:false,
      detail:{prediction:f.next,actual:c}});
    assert.match(elements["inspect-content"].innerHTML,/Direction missed/);
  }
});
test("History detail preserves the stored trade and missing net semantics",()=>{
  v.historyDetail({kind:"strategy",day:"2026-12-14",key:"18:30",detail:{...slot,
    trade:{entry:3760,stop:3760,target:3750.5,exit:3760,protected:true,net:-.5,reason:"PROTECTED EXIT"}}});
  assert.match(elements["inspect-content"].innerHTML,/PROTECTED EXIT/);
  assert.match(elements["inspect-content"].innerHTML,/-0.500/);
  assert.equal(v.num(null),"—");
});
