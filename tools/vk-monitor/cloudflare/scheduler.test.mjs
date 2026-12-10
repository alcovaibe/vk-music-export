import test from "node:test";
import assert from "node:assert/strict";
import {generateKeyPairSync, verify} from "node:crypto";
import {plan, tick} from "./scheduler.mjs";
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
        if (path.endsWith("/runs")) return Response.json({workflow_runs:[]});
        if (path.endsWith("/contents/scheduler.json")) {
          assert.equal(new URL(url).searchParams.get("ref"),"vk-monitor-state");
          assert.equal(options.headers.Accept,"application/vnd.github.raw+json");
          return Response.json({last_scheduled:now-3601});
        }
        assert.equal(path,"/repos/alcovaibe/vk-music-export/actions/workflows/vk-upstream-monitor.yml/dispatches");
        assert.equal(options.method,"POST");
        assert.deepEqual(JSON.parse(options.body),{ref:"main",inputs:{mode:"fallback"}});
        return new Response(null,{status:204});
      });
      await tick(env,now);
      assert.equal(calls.length,5);
      assert.equal(calls.filter(p=>p.endsWith("/dispatches")).length,1);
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
