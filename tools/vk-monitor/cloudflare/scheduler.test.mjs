import test from "node:test";
import assert from "node:assert/strict";
import {plan} from "./scheduler.mjs";
const now=1800000000;
const run=(status,age)=>({status,created_at:new Date((now-age)*1000).toISOString()});
test("healthy automatic collection: no monitor dispatch",()=>{
  assert.equal(plan(now,{last_scheduled:now-60},[],[run("completed",60)]),"idle");
});
test("stale schedule even after manual heartbeat triggers fallback",()=>{
  assert.equal(plan(now,{last_scheduled:now-3600,heartbeat:now-10},[],[]),"monitor");
});
test("missing initial scheduler snapshot triggers fallback",()=>{
  assert.equal(plan(now,null,[],[]),"monitor");
});
test("queued or running monitor suppresses dispatch",()=>{
  for(const s of ["queued","in_progress","waiting","pending","requested"])
    assert.equal(plan(now,null,[run(s,4000)],[]),"busy");
});
test("recent accepted or completed run delays retry",()=>{
  assert.equal(plan(now,null,[run("completed",30)],[run("completed",30)]),"idle");
});
test("watchdog gets independent fallback when idle",()=>{
  assert.equal(plan(now,{last_scheduled:now-60},[],[run("completed",3700)]),"watchdog");
  assert.equal(plan(now,{last_scheduled:now-60},[],[run("queued",3700)]),"busy");
});
test("bad timestamp fails closed",()=>{
  for(const v of [-1,now+61,"0",null])
    assert.throws(()=>plan(now,{last_scheduled:v},[],[]),/Invalid scheduler timestamp/);
});
