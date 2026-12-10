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
