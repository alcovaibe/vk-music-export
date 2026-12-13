import test from "node:test";
import assert from "node:assert/strict";
import {generateKeyPairSync, verify} from "node:crypto";
import {plan, tick, schedulerState} from "./scheduler.mjs";
const now=1800000000;
const run=(status,age,event="schedule",extra={})=>({status,event,created_at:new Date((now-age)*1000).toISOString(),...extra});
test("healthy automatic collection: no monitor dispatch",()=>{
  assert.deepEqual(plan(now,{last_scheduled:now-60},[],[run("completed",60)]),{monitor:"fresh",watchdog:"recent"});
});
test("stale schedule even after manual heartbeat triggers fallback",()=>{
  assert.deepEqual(plan(now,{last_scheduled:now-3600,heartbeat:now-10},[],[]),{monitor:"dispatch",watchdog:"dispatch"});
});
test("monitor leaves time for cron jitter while watchdog stays hourly",()=>{
  for (const age of [2399,2400,3599,3600]) {
    assert.deepEqual(plan(now,{last_scheduled:now-age},[],[run("completed",age)]),
      {monitor:age<2400?"fresh":"dispatch",watchdog:age<3600?"recent":"dispatch"});
  }
  // Previous collection ended two minutes after a tick.
  const due = [15,30,45,60,75].find(m =>
    plan(now+m*60,{last_scheduled:now+120},[],[]).monitor==="dispatch");
  assert.equal(due,45);
});
test("missing initial scheduler snapshot triggers fallback",()=>{
  assert.deepEqual(plan(now,null,[],[]),{monitor:"dispatch",watchdog:"dispatch"});
});
test("queued or running monitor suppresses dispatch",()=>{
  for(const s of ["queued","in_progress","waiting","pending","requested"])
    assert.deepEqual(plan(now,null,[run(s,4000)],[]),{monitor:"active",watchdog:"dispatch"});
});
test("recent accepted or completed run delays retry",()=>{
  assert.deepEqual(plan(now,null,[run("completed",30)],[run("completed",30)]),{monitor:"recent-automatic",watchdog:"recent"});
});
test("watchdog gets independent fallback when idle",()=>{
  assert.deepEqual(plan(now,{last_scheduled:now-60},[],[run("completed",3700)]),{monitor:"fresh",watchdog:"dispatch"});
  assert.deepEqual(plan(now,{last_scheduled:now-60},[],[run("queued",3700)]),{monitor:"fresh",watchdog:"active"});
});
test("manual completions never mask missing automatic collections",()=>{
  const manual=Array.from({length:100},(_,i)=>run("completed",i,"workflow_dispatch",{actor:{type:"User"}}));
  assert.deepEqual(plan(now,null,manual,[]),{monitor:"dispatch",watchdog:"dispatch"});
});
test("failed automatic retries do not starve the watchdog",()=>{
  const failed=run("completed",30,"workflow_dispatch",{actor:{type:"Bot"},conclusion:"failure"});
  assert.deepEqual(plan(now,null,[failed],[]),{monitor:"recent-automatic",watchdog:"dispatch"});
  assert.deepEqual(plan(now,null,[{...failed,created_at:new Date((now-900)*1000).toISOString()}],[]),
    {monitor:"dispatch",watchdog:"dispatch"});
});
test("bad timestamp fails closed",()=>{
  for(const v of [-1,now+61,"0",null])
    assert.throws(()=>plan(now,{last_scheduled:v},[],[]),/Invalid scheduler timestamp/);
  for(const state of [false,0,"",[],undefined])
    assert.throws(()=>plan(now,state,[],[]),/Invalid scheduler timestamp/);
});

test("GitHub PKCS#1 and existing PKCS#8 keys sign valid JWTs and dispatch fallback", async t => {
  // Ephemeral test credentials only; no key material is committed or printed.
  const {privateKey, publicKey} = generateKeyPairSync("rsa", {modulusLength:2048});
  const layouts = {
    "multiline": pem => " \r\n" + pem.replace(/\n/g,"\r\n") + " \r\n",
    "single-line": pem => pem.replace(/\n/g,""),
    "escaped-lf": pem => pem.replace(/\n/g,"\\n"),
    "escaped-crlf": pem => pem.replace(/\n/g,"\\r\\n")
  };
  for (const type of ["pkcs1", "pkcs8"]) for (const [layout, render] of Object.entries(layouts)) {
    await t.test(type + "/" + layout, async t => {
      const pem = render(privateKey.export({type,format:"pem"}));
      const env = {GITHUB_APP_ID:"123",GITHUB_INSTALLATION_ID:"456",
        GITHUB_APP_PRIVATE_KEY:pem};
      const calls = [];
      t.mock.method(globalThis, "fetch", async (url, options) => {
        const path = new URL(url).pathname;
        calls.push(path);
        assert.equal(new URL(url).origin,"https://api.github.com");
        assert.equal(options.redirect,"error");
        assert.equal(options.headers["X-GitHub-Api-Version"],"2022-11-28");
        if (path === "/app/installations/456/access_tokens") {
          assert.equal(options.method,"POST");
          const jwt = options.headers.Authorization.slice("Bearer ".length);
          const [header, payload, signature] = jwt.split(".");
          assert.deepEqual(JSON.parse(Buffer.from(header,"base64url")),{alg:"RS256",typ:"JWT"});
          assert.deepEqual(JSON.parse(Buffer.from(payload,"base64url")),{iat:now-60,exp:now+540,iss:"123"});
          assert.ok(verify("RSA-SHA256",Buffer.from(header+"."+payload),publicKey,Buffer.from(signature,"base64url")));
          assert.deepEqual(JSON.parse(options.body),{repositories:["vk-music-export"],permissions:{actions:"write",contents:"read"}});
          return Response.json({token:"test-installation-token"},{status:201});
        }
        assert.equal(options.headers.Authorization,"Bearer test-installation-token");
        if (path.endsWith("/runs")) return Response.json({total_count:0,workflow_runs:[]});
        if (path.endsWith("/contents/scheduler.json")) {
          assert.equal(new URL(url).searchParams.get("ref"),"vk-monitor-state");
          assert.equal(options.headers.Accept,"application/vnd.github.raw+json");
          return Response.json({last_scheduled:now-3601});
        }
        assert.ok(path.endsWith("/vk-upstream-monitor.yml/dispatches") || path.endsWith("/vk-monitor-watchdog.yml/dispatches"));
        assert.equal(options.method,"POST");
        assert.deepEqual(JSON.parse(options.body),path.includes("vk-upstream-monitor") ? {ref:"main",inputs:{mode:"fallback"}} : {ref:"main"});
        return new Response(null,{status:204});
      });
      await tick(env,now);
      assert.equal(calls.length,16);
      assert.equal(calls.filter(p=>p.endsWith("/dispatches")).length,2);
    });
  }
});

test("invalid, encrypted and non-RSA keys fail without API calls or secret diagnostics", async t => {
  const {privateKey} = generateKeyPairSync("ec",{namedCurve:"prime256v1"});
  const cases = [
    "sensitive-value",
    "-----BEGIN RSA PRIVATE KEY-----\n%%%%\n-----END RSA PRIVATE KEY-----",
    "-----BEGIN RSA PRIVATE KEY-----\nAAAA\n-----END PRIVATE KEY-----",
    "-----BEGIN RSA PRIVATE KEY-----AAAA-----END PRIVATE KEY-----",
    "-----BEGIN RSA PRIVATE KEY-----\\nAAAA\\n-----END PRIVATE KEY-----",
    "-----BEGIN RSA PRIVATE KEY-----AAA=AAAA-----END RSA PRIVATE KEY-----",
    "-----BEGIN RSA PRIVATE KEY-----AAAA-----END RSA PRIVATE KEY-----trailing-data",
    "-----BEGIN PRIVATE KEY-----\nAAAA\n-----END PRIVATE KEY-----",
    "-----BEGIN ENCRYPTED PRIVATE KEY-----\nAAAA\n-----END ENCRYPTED PRIVATE KEY-----",
    "x".repeat(16385),
    privateKey.export({type:"pkcs8",format:"pem"})
  ];
  const request = t.mock.method(globalThis,"fetch",()=>assert.fail("Invalid keys must not contact GitHub"));
  for (const pem of cases) {
    await assert.rejects(tick({GITHUB_APP_ID:"123",GITHUB_INSTALLATION_ID:"456",GITHUB_APP_PRIVATE_KEY:pem},now),
      error => {
        assert.ok(error.message.startsWith("Expected an unencrypted RSA PEM private key (PKCS#1 or PKCS#8)") ||
          error.message === "Invalid GitHub App RSA private key");
        assert.ok(!error.message.includes(pem));
        return true;
      });
  }
  assert.equal(request.mock.callCount(),0);
});

test("incomplete PEM diagnostics reveal only size and boundary presence", async t => {
  const {privateKey} = generateKeyPairSync("rsa",{modulusLength:2048});
  const pem = privateKey.export({type:"pkcs1",format:"pem"});
  const header = "-----BEGIN RSA PRIVATE KEY-----";
  const footer = "-----END RSA PRIVATE KEY-----";
  const request = t.mock.method(globalThis,"fetch",()=>assert.fail("Incomplete PEM must fail before GitHub"));
  for (const [input, begin, end] of [[pem.replace(footer,""),true,false],
    [pem.replace(header,""),false,true],["masked-value",false,false]]) {
    const normalized = input.trim();
    await assert.rejects(tick({GITHUB_APP_ID:"123",GITHUB_INSTALLATION_ID:"456",GITHUB_APP_PRIVATE_KEY:input},now),
      error => {
        assert.equal(error.message,"Expected an unencrypted RSA PEM private key (PKCS#1 or PKCS#8)" +
          "; characters=" + normalized.length + "; begin=" + begin + "; end=" + end);
        const payload = pem.split("\n")[1];
        assert.ok(!error.message.includes(payload));
        return true;
      });
  }
  assert.equal(request.mock.callCount(),0);
});

test("denied installation token stops before reading state or dispatching", async t => {
  const {privateKey} = generateKeyPairSync("rsa",{modulusLength:2048});
  const request = t.mock.method(globalThis,"fetch",async()=>new Response("not logged",{status:401}));
  await assert.rejects(tick({GITHUB_APP_ID:"123",GITHUB_INSTALLATION_ID:"456",
    GITHUB_APP_PRIVATE_KEY:privateKey.export({type:"pkcs1",format:"pem"})},now),/HTTP 401/);
  assert.equal(request.mock.callCount(),1);
});

let integrationEnv;
function fakeGithub(t, handle = () => undefined) {
  if (!integrationEnv) {
    const {privateKey} = generateKeyPairSync("rsa",{modulusLength:2048});
    integrationEnv = {GITHUB_APP_ID:"123",GITHUB_INSTALLATION_ID:"456",
      GITHUB_APP_PRIVATE_KEY:privateKey.export({type:"pkcs1",format:"pem"})};
  }
  const calls = [], dispatches = [];
  t.mock.method(globalThis,"fetch",async (value,options) => {
    const url = new URL(value);
    calls.push({url,options});
    if (url.pathname.endsWith("/access_tokens")) return Response.json({token:"ephemeral-token"},{status:201});
    const custom = await handle(url,options);
    if (custom !== undefined) return custom;
    if (url.pathname.endsWith("/runs")) {
      assert.equal(url.searchParams.get("branch"),"main");
      return Response.json({total_count:0,workflow_runs:[]});
    }
    if (url.pathname.endsWith("/scheduler.json")) return Response.json({last_scheduled:now-4000});
    assert.ok(url.pathname.endsWith("/dispatches"));
    dispatches.push(url.pathname.includes("vk-upstream-monitor") ? "monitor" : "watchdog");
    return new Response(null,{status:204});
  });
  return {env:integrationEnv,calls,dispatches};
}
const listed = (runs,total=runs.length) => Response.json({total_count:total,workflow_runs:runs});
const monitorUrl = url => url.pathname.includes("vk-upstream-monitor");

test("old active monitor is found by status despite hundreds of newer completions", async t => {
  const api=fakeGithub(t,url => {
    if (monitorUrl(url) && url.searchParams.get("status") === "queued") {
      assert.equal(url.searchParams.get("per_page"),"1");
      return listed([run("queued",86400)]);
    }
  });
  assert.deepEqual(await tick(api.env,now),{monitor:"active",watchdog:"dispatch"});
  assert.deepEqual(api.dispatches,["watchdog"]);
  assert.equal(api.calls.filter(c=>monitorUrl(c.url)&&c.url.searchParams.has("created")).length,0);
});

test("manual history is paginated and does not mask fallback", async t => {
  const api=fakeGithub(t,url => {
    if (monitorUrl(url) && url.searchParams.has("created")) {
      assert.equal(url.searchParams.get("created"),">="+new Date((now-900)*1000).toISOString());
      return url.searchParams.get("page") === "1" ? listed(Array.from({length:100},(_,i)=>
        run("completed",i,"workflow_dispatch",{actor:{type:"User"}})),101) :
        listed([run("completed",200,"workflow_dispatch",{actor:{type:"User"}})],101);
    }
  });
  assert.equal((await tick(api.env,now)).monitor,"dispatch");
  assert.deepEqual(api.dispatches.sort(),["monitor","watchdog"]);
});

test("recent automatic dispatch behind a full page of manual runs prevents duplicates", async t => {
  const api=fakeGithub(t,url => {
    if (monitorUrl(url) && url.searchParams.has("created")) return url.searchParams.get("page") === "1" ?
      listed(Array.from({length:100},(_,i)=>run("completed",i,"workflow_dispatch",{actor:{type:"User"}})),101) :
      listed([run("completed",200,"workflow_dispatch",{actor:{type:"Bot"}})],101);
  });
  assert.equal((await tick(api.env,now)).monitor,"recent-automatic");
  assert.deepEqual(api.dispatches,["watchdog"]);
});

test("bounded incomplete history fails closed for monitor while watchdog still dispatches", async t => {
  const api=fakeGithub(t,url => monitorUrl(url)&&url.searchParams.has("created") ?
    listed(Array.from({length:100},()=>run("completed",60,"workflow_dispatch",{actor:{type:"User"}})),301) : undefined);
  await assert.rejects(tick(api.env,now),/Scheduler checks failed: monitor/);
  assert.deepEqual(api.dispatches,["watchdog"]);
  assert.equal(api.calls.filter(c=>monitorUrl(c.url)&&c.url.searchParams.has("created")).length,3);
});

test("monitor API failure cannot suppress watchdog", async t => {
  const api=fakeGithub(t,url => monitorUrl(url)&&url.searchParams.get("status")==="in_progress" ?
    new Response("private upstream response",{status:503}) : undefined);
  const errors=t.mock.method(console,"error",()=>{});
  await assert.rejects(tick(api.env,now),/Scheduler checks failed: monitor/);
  assert.deepEqual(api.dispatches,["watchdog"]);
  assert.ok(!JSON.stringify(errors.mock.calls).includes("private upstream response"));
});

test("invalid scheduler snapshot still allows independent watchdog", async t => {
  const api=fakeGithub(t,url => url.pathname.endsWith("/scheduler.json") ? Response.json({last_scheduled:now+61}) : undefined);
  await assert.rejects(tick(api.env,now),/Scheduler checks failed: monitor/);
  assert.deepEqual(api.dispatches,["watchdog"]);
});

test("watchdog dispatch failure cannot suppress monitor and is not swallowed", async t => {
  const api=fakeGithub(t,url => !monitorUrl(url)&&url.pathname.endsWith("/dispatches") ?
    new Response("not logged",{status:403}) : undefined);
  await assert.rejects(tick(api.env,now),/Scheduler checks failed: watchdog/);
  assert.deepEqual(api.dispatches,["monitor"]);
});

test("newly visible automatic runs suppress repeat dispatches on the next tick", async t => {
  let visible=false;
  const api=fakeGithub(t,url => visible&&url.searchParams.has("created") ?
    listed([run("completed",5,"workflow_dispatch",{actor:{type:"Bot"}})]) : undefined);
  await tick(api.env,now);
  visible=true;
  assert.deepEqual(await tick(api.env,now),{monitor:"recent-automatic",watchdog:"recent"});
  assert.equal(api.dispatches.length,2);
});

test("fresh state avoids monitor queries and missing state bootstraps both workflows", async t => {
  for (const missing of [false,true]) await t.test(missing?"bootstrap":"fresh",async t => {
    const api=fakeGithub(t,url => url.pathname.endsWith("/scheduler.json") ?
      missing ? new Response(null,{status:404}) : Response.json({last_scheduled:now-60}) : undefined);
    const result=await tick(api.env,now);
    assert.equal(result.monitor,missing?"dispatch":"fresh");
    if (!missing) assert.equal(api.calls.filter(c=>monitorUrl(c.url)).length,0);
  });
});

test("invalid run responses fail closed without starving the other workflow", async t => {
  for (const response of [
    {workflow_runs:[]},
    {total_count:1,workflow_runs:[]},
    {total_count:1,workflow_runs:[run("completed",30)]}
  ]) await t.test(JSON.stringify(response),async t => {
    const api=fakeGithub(t,url => monitorUrl(url)&&url.searchParams.get("status")==="queued" ? Response.json(response) : undefined);
    await assert.rejects(tick(api.env,now),/Scheduler checks failed: monitor/);
    assert.deepEqual(api.dispatches,["watchdog"]);
  });
});

test("transport and malformed JSON diagnostics never include response or credential text", async t => {
  for (const transport of ["network","json"]) await t.test(transport,async t => {
    const api=fakeGithub(t);
    const hidden="sensitive-token-value-must-not-appear";
    t.mock.method(globalThis,"fetch",async () => {
      if (transport==="network") throw new Error(hidden);
      return new Response(hidden,{status:201});
    });
    await assert.rejects(tick(api.env,now),error=>{
      assert.ok(!error.message.includes(hidden));
      assert.match(error.message,/request failed|Invalid GitHub API JSON response/);
      return true;
    });
  });
});

test("R2 scheduler takes precedence and storage errors propagate", async () => {
  const snapshot = {last_scheduled:now};
  const get = async key => {
    assert.equal(key, "scheduler.json");
    return Response.json(snapshot);
  };
  assert.deepEqual(await schedulerState({MONITOR_BUCKET:{get}}), snapshot);
  await assert.rejects(schedulerState({MONITOR_BUCKET:{get:async () => {throw Error("R2");}}}), /R2/);
});
