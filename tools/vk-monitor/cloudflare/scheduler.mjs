// Cron-only fallback. No public HTTP handler, no VK credentials, no state writes.
const API = "https://api.github.com";
const REPO = "/repos/alcovaibe/vk-music-export";
const MONITOR = "/actions/workflows/vk-upstream-monitor.yml";
const WATCHDOG = "/actions/workflows/vk-monitor-watchdog.yml";
const ACTIVE = new Set(["queued", "in_progress", "requested", "waiting", "pending"]);
const RETRY_SECONDS = 900;
// Leave room for the next 15-minute tick and dispatch latency before
// sources cross the one-hour overdue threshold. Watchdog stays hourly.
const MONITOR_STALE_SECONDS = 40 * 60;
const WATCHDOG_STALE_SECONDS = 60 * 60;
const MAX_RECENT_PAGES = 3;
const encoder = new TextEncoder();
const b64url = bytes => btoa(String.fromCharCode(...bytes)).replace(/=/g, "").replace(/\+/g, "-").replace(/\//g, "_");
const json64 = value => b64url(encoder.encode(JSON.stringify(value)));
const sec = () => Math.floor(Date.now() / 1000);

function staleSchedule(now, state) {
  const valid = state && typeof state === "object" && !Array.isArray(state) &&
    Number.isSafeInteger(state.last_scheduled) && state.last_scheduled >= 0 && state.last_scheduled <= now + 60;
  if (state !== null && !valid) throw new Error("Invalid scheduler timestamp");
  return !state || !state.last_scheduled || now - state.last_scheduled >= MONITOR_STALE_SECONDS;
}

function recentRun(now, run, seconds) {
  const age = now - Date.parse(run.created_at) / 1000;
  if (!Number.isFinite(age) || age < -60) throw new Error("Invalid workflow run timestamp");
  return age >= -60 && age < seconds;
}

function automatic(run) {
  return run.event === "schedule" || (run.event === "workflow_dispatch" && run.actor?.type === "Bot");
}

function monitorDecision(now, state, active, recent) {
  if (!staleSchedule(now, state)) return "fresh";
  if (active) return "active";
  return recent ? "recent-automatic" : "dispatch";
}

function watchdogDecision(active, recent) {
  return active ? "active" : recent ? "recent" : "dispatch";
}

export function plan(now, state, monitorRuns, watchdogRuns) {
  return {
    monitor: monitorDecision(now, state, monitorRuns.some(r => ACTIVE.has(r.status)),
      monitorRuns.some(r => automatic(r) && recentRun(now, r, RETRY_SECONDS))),
    watchdog: watchdogDecision(watchdogRuns.some(r => ACTIVE.has(r.status)),
      watchdogRuns.some(r => recentRun(now, r, WATCHDOG_STALE_SECONDS)))
  };
}

async function github(path, token, options = {}) {
  const {method = "GET", body, missing = false, accept = "application/vnd.github+json"} = options;
  let response;
  try {
    response = await fetch(API + path, {
      method, redirect: "error", signal: AbortSignal.timeout(15000),
      headers: {"Authorization": "Bearer " + token, "Accept": accept,
        "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "vk-monitor-scheduler",
        ...(body ? {"Content-Type": "application/json"} : {})},
      ...(body ? {body: JSON.stringify(body)} : {})
    });
  } catch {
    throw new Error("GitHub API " + method + " " + path.split("?")[0] + ": request failed");
  }
  if (missing && response.status === 404) return null;
  if (!response.ok) throw new Error("GitHub API " + method + " " + path.split("?")[0] + ": HTTP " + response.status);
  if (response.status === 204) return null;
  try { return await response.json(); } catch { throw new Error("Invalid GitHub API JSON response"); }
}

// Web Crypto imports PKCS#8, while GitHub downloads PKCS#1 RSA PEM files.
// Wrap the existing RSA key in PrivateKeyInfo; never upload or log key bytes.
function der(tag, bytes) {
  let size = bytes.length;
  const length = [];
  if (size < 128) length.push(size);
  else {
    while (size) { length.unshift(size & 255); size = Math.floor(size / 256); }
    length.unshift(128 | length.length);
  }
  return new Uint8Array([tag, ...length, ...bytes]);
}

async function signingKey(value) {
  const formatError = "Expected an unencrypted RSA PEM private key (PKCS#1 or PKCS#8)";
  if (typeof value !== "string" || value.length > 16384) throw new Error(formatError);
  // Some secret-entry fields strip line breaks or encode them as literal \\n.
  // Only normalize line separators; PEM boundaries and key bytes stay strict.
  const normalized = value.replace(/\\r\\n|\\n|\\r/g, "\n").trim();
  const pem = normalized.match(/^-----BEGIN (RSA PRIVATE KEY|PRIVATE KEY)-----\s*([A-Za-z0-9+/=\s]+)-----END \1-----$/);
  if (!pem) {
    // Fixed labels, length and booleans only. Never include any input substring.
    const begin = /^-----BEGIN (?:RSA PRIVATE KEY|PRIVATE KEY)-----/.test(normalized);
    const end = /-----END (?:RSA PRIVATE KEY|PRIVATE KEY)-----$/.test(normalized);
    throw new Error(formatError + "; characters=" + normalized.length + "; begin=" + begin + "; end=" + end);
  }
  const base64 = pem[2].replace(/\s/g, "");
  if (!base64 || !/^(?:[A-Za-z0-9+/]{4})*(?:[A-Za-z0-9+/]{2}==|[A-Za-z0-9+/]{3}=)?$/.test(base64))
    throw new Error(formatError);
  try {
    let bytes = Uint8Array.from(atob(base64), c => c.charCodeAt(0));
    if (pem[1] === "RSA PRIVATE KEY") {
      const version = [0x02, 0x01, 0x00];
      // rsaEncryption (1.2.840.113549.1.1.1), with NULL parameters.
      const algorithm = [0x30, 0x0d, 0x06, 0x09, 0x2a, 0x86, 0x48, 0x86,
        0xf7, 0x0d, 0x01, 0x01, 0x01, 0x05, 0x00];
      bytes = der(0x30, new Uint8Array([...version, ...algorithm, ...der(0x04, bytes)]));
    }
    return await crypto.subtle.importKey("pkcs8", bytes,
      {name: "RSASSA-PKCS1-v1_5", hash: "SHA-256"}, false, ["sign"]);
  } catch {
    throw new Error("Invalid GitHub App RSA private key");
  }
}

async function installationToken(env, now) {
  if (!env.GITHUB_APP_ID || !/^\d+$/.test(env.GITHUB_INSTALLATION_ID || "") || !env.GITHUB_APP_PRIVATE_KEY)
    throw new Error("GitHub App configuration missing");
  const key = await signingKey(env.GITHUB_APP_PRIVATE_KEY);
  const unsigned = json64({alg:"RS256",typ:"JWT"}) + "." + json64({iat:now-60,exp:now+540,iss:String(env.GITHUB_APP_ID)});
  const signature = await crypto.subtle.sign("RSASSA-PKCS1-v1_5", key, encoder.encode(unsigned));
  const result = await github("/app/installations/" + env.GITHUB_INSTALLATION_ID + "/access_tokens",
    unsigned + "." + b64url(new Uint8Array(signature)), {
      method:"POST", body:{repositories:["vk-music-export"],permissions:{actions:"write",contents:"read"}}
    });
  if (!result?.token) throw new Error("Missing installation token");
  return result.token;
}

async function workflowRuns(workflow, token, query) {
  const data = await github(REPO + workflow + "/runs?" + new URLSearchParams({branch:"main",...query}), token);
  if (!Array.isArray(data?.workflow_runs) || !Number.isSafeInteger(data.total_count) ||
      data.total_count < data.workflow_runs.length || (data.total_count > 0 && !data.workflow_runs.length) ||
      data.workflow_runs.some(r => !r || typeof r.status !== "string" || typeof r.event !== "string" ||
        typeof r.created_at !== "string" || !Number.isFinite(Date.parse(r.created_at))))
    throw new Error("Invalid workflow runs response");
  return data;
}

async function activity(workflow, token, now, seconds, predicate) {
  // Query each active status directly: an old queued run cannot disappear behind
  // a busy history. Only existence matters, so one result per status is enough.
  const active = await Promise.all([...ACTIVE].map(async status => {
    const data = await workflowRuns(workflow, token, {status,per_page:"1"});
    if (data.workflow_runs.some(r => r.status !== status)) throw new Error("Invalid active workflow status");
    return data.total_count > 0;
  }));
  if (active.some(Boolean)) return {active:true,recent:false};
  // Bound both time and pages. A flood of manual jobs must not hide a recent
  // automatic dispatch; incomplete history fails closed for this workflow only.
  for (let page = 1; page <= MAX_RECENT_PAGES; page++) {
    const data = await workflowRuns(workflow, token, {per_page:"100",page:String(page),
      created:">=" + new Date((now-seconds)*1000).toISOString()});
    if (data.workflow_runs.some(r => predicate(r) && recentRun(now,r,seconds)))
      return {active:false,recent:true};
    if (data.total_count <= page*100) return {active:false,recent:false};
  }
  throw new Error("Recent workflow history limit exceeded");
}

export async function schedulerState(env, token) {
  // Before the first R2 save the old snapshot remains authoritative.
  if (env.MONITOR_BUCKET) {
    const snapshot = await env.MONITOR_BUCKET.get("scheduler.json");
    if (snapshot) return snapshot.json();
  }
  return github(REPO + "/contents/scheduler.json?ref=vk-monitor-state", token,
    {missing:true,accept:"application/vnd.github.raw+json"});
}

export async function tick(env, now = sec()) {
  const token = await installationToken(env, now);
  const decisions = {};
  const perform = async (name, workflow, decide) => {
    try {
      const decision = await decide();
      if (decision === "dispatch") await github(REPO + workflow + "/dispatches", token,
        {method:"POST",body:{ref:"main",...(name === "monitor" ? {inputs:{mode:"fallback"}} : {})}});
      decisions[name] = decision;
      console.log("VK scheduler decision:", name, decision);
    } catch (error) {
      decisions[name] = "error";
      console.error("VK scheduler failure:", name, error.message);
      throw error;
    }
  };
  // Watchdog reads a snapshot and has its own concurrency group. It must still
  // run if the monitor is stuck, its state is invalid, or its API request fails.
  const outcomes = await Promise.allSettled([
    perform("watchdog", WATCHDOG, async () => {
      const a = await activity(WATCHDOG,token,now,WATCHDOG_STALE_SECONDS,() => true);
      return watchdogDecision(a.active,a.recent);
    }),
    perform("monitor", MONITOR, async () => {
      const state = await schedulerState(env, token);
      if (!staleSchedule(now,state)) return "fresh";
      const a = await activity(MONITOR,token,now,RETRY_SECONDS,automatic);
      return monitorDecision(now,state,a.active,a.recent);
    })
  ]);
  if (outcomes.some(o => o.status === "rejected"))
    throw new Error("Scheduler checks failed: " + Object.keys(decisions).filter(k => decisions[k] === "error").sort().join(", "));
  return decisions;
}

export default {
  async scheduled(_controller, env) { await tick(env); }
};
