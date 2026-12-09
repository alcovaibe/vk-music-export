// Cron-only fallback. No public HTTP handler, no VK credentials, no state writes.
const API = "https://api.github.com";
const REPO = "/repos/alcovaibe/vk-music-export";
const MONITOR = "/actions/workflows/vk-upstream-monitor.yml";
const WATCHDOG = "/actions/workflows/vk-monitor-watchdog.yml";
const ACTIVE = new Set(["queued", "in_progress", "requested", "waiting", "pending"]);
const encoder = new TextEncoder();
const b64url = bytes => btoa(String.fromCharCode(...bytes)).replace(/=/g, "").replace(/\+/g, "-").replace(/\//g, "_");
const json64 = value => b64url(encoder.encode(JSON.stringify(value)));
const sec = () => Math.floor(Date.now() / 1000);

export function plan(now, state, monitorRuns, watchdogRuns) {
  const valid = state && Number.isSafeInteger(state.last_scheduled) && state.last_scheduled >= 0 && state.last_scheduled <= now + 60;
  if (state && !valid) throw new Error("Invalid scheduler timestamp");
  const stale = !state || !state.last_scheduled || now - state.last_scheduled >= 3600;
  if (monitorRuns.some(r => ACTIVE.has(r.status))) return "busy";
  // A just-accepted dispatch may not yet be visible in the state branch.
  const recent = monitorRuns.some(r => now - Date.parse(r.created_at) / 1000 < 900);
  if (stale && !recent) return "monitor";
  if (watchdogRuns.some(r => ACTIVE.has(r.status))) return "busy";
  const recentWatchdog = watchdogRuns.some(r => now - Date.parse(r.created_at) / 1000 < 3600);
  return recentWatchdog ? "idle" : "watchdog";
}

async function github(path, token, options = {}) {
  const {method = "GET", body, missing = false, accept = "application/vnd.github+json"} = options;
  const response = await fetch(API + path, {
    method, redirect: "error", signal: AbortSignal.timeout(15000),
    headers: {"Authorization": "Bearer " + token, "Accept": accept,
      "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "vk-monitor-scheduler",
      ...(body ? {"Content-Type": "application/json"} : {})},
    ...(body ? {body: JSON.stringify(body)} : {})
  });
  if (missing && response.status === 404) return null;
  if (!response.ok) throw new Error("GitHub API " + method + " " + path.split("?")[0] + ": HTTP " + response.status);
  if (response.status === 204) return null;
  return response.json();
}

async function installationToken(env, now) {
  if (!env.GITHUB_APP_ID || !/^\d+$/.test(env.GITHUB_INSTALLATION_ID || "") || !env.GITHUB_APP_PRIVATE_KEY)
    throw new Error("GitHub App configuration missing");
  const pem = env.GITHUB_APP_PRIVATE_KEY.trim();
  if (!pem.startsWith("-----BEGIN PRIVATE KEY-----")) throw new Error("Expected PKCS#8 private key");
  const binary = atob(pem.replace(/-----BEGIN PRIVATE KEY-----|-----END PRIVATE KEY-----|\s/g, ""));
  const key = await crypto.subtle.importKey("pkcs8", Uint8Array.from(binary, c => c.charCodeAt(0)),
    {name: "RSASSA-PKCS1-v1_5", hash: "SHA-256"}, false, ["sign"]);
  const unsigned = json64({alg:"RS256",typ:"JWT"}) + "." + json64({iat:now-60,exp:now+540,iss:String(env.GITHUB_APP_ID)});
  const signature = await crypto.subtle.sign("RSASSA-PKCS1-v1_5", key, encoder.encode(unsigned));
  const result = await github("/app/installations/" + env.GITHUB_INSTALLATION_ID + "/access_tokens",
    unsigned + "." + b64url(new Uint8Array(signature)), {
      method:"POST", body:{repositories:["vk-music-export"],permissions:{actions:"write",contents:"read"}}
    });
  if (!result?.token) throw new Error("Missing installation token");
  return result.token;
}

export async function tick(env, now = sec()) {
  const token = await installationToken(env, now);
  const runs = async workflow => {
    const data = await github(REPO + workflow + "/runs?branch=main&per_page=30", token);
    if (!Array.isArray(data?.workflow_runs)) throw new Error("Invalid workflow runs response");
    return data.workflow_runs;
  };
  const [monitorRuns, watchdogRuns, state] = await Promise.all([
    runs(MONITOR), runs(WATCHDOG),
    github(REPO + "/contents/scheduler.json?ref=vk-monitor-state", token,
      {missing:true,accept:"application/vnd.github.raw+json"})
  ]);
  const action = plan(now, state, monitorRuns, watchdogRuns);
  if (action === "monitor") {
    await github(REPO + MONITOR + "/dispatches", token, {method:"POST",body:{ref:"main",inputs:{mode:"fallback"}}});
  } else if (action === "watchdog") {
    await github(REPO + WATCHDOG + "/dispatches", token, {method:"POST",body:{ref:"main"}});
  }
  console.log("VK scheduler decision:", action);
}

export default {
  async scheduled(_controller, env) { await tick(env); }
};
