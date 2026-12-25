"""Public upstream signals. No VK account, media, cookies or token required."""
import argparse
import hashlib
import json
import os
import re
import subprocess
import time
from html.parser import HTMLParser
from itertools import zip_longest
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, build_opener, HTTPRedirectHandler

import store_versions
import store_metadata
import state_store
import net
import contracts
import operations
import legal_documents
import legal_browser
import probe_report
from http.client import HTTPException

ROOT = Path(__file__).parent
LIMIT = 8 * 1024 * 1024
# Space public VK navigations by more than a minute, including the time
# spent on other sources. Keep the existing soft deadline and cooldowns.
VK_DOCUMENT_SPACING = 65
PREFIX = "[VK Monitor]"
SCHEMA_DIRS = {"audio", "catalog", "auth", "users", "friends"}
SHA = re.compile(r"[a-f0-9]{40}\Z")


class Unavailable(Exception):
    """Sanitized failure category (never an upstream response body)."""


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class HTTPSRedirect(HTTPRedirectHandler):
    def __init__(self, allowed_hosts=()):
        super().__init__()
        self.allowed_hosts = frozenset(allowed_hosts)

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        from urllib.parse import urlsplit
        old, new = urlsplit(req.full_url), urlsplit(newurl)
        # Exact official hosts only; no wildcard, credentials or alternate ports.
        if (new.scheme != "https" or new.username is not None or new.password is not None
                or new.netloc not in ({old.netloc} | self.allowed_hosts)):
            raise Unavailable("unsafe-redirect")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class PageText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.hidden = 0
        self.parts = []
        self.title_parts = []
        self.in_title = False
        self.doc_links = set()
        self.challenge_form = False

    def handle_starttag(self, tag, attrs):
        from urllib.parse import urlsplit
        attrs = dict(attrs)
        if tag == "title":
            self.in_title = True
        if tag == "a":
            link = urlsplit(attrs.get("href") or "")
            if (not link.netloc or link.netloc in {"dev.vk.ru", "dev.vk.com"}) and (link.path.startswith(("/ru/method/", "/ru/api/", "/ru/reference/"))):
                self.doc_links.add(link.path)
        if tag == "form" and re.search(r"captcha|challenge", attrs.get("action") or "", re.I):
            self.challenge_form = True
        if tag in {"script", "style", "noscript", "template", "svg"}:
            self.hidden += 1

    def handle_endtag(self, tag):
        if tag == "title":
            self.in_title = False
        if tag in {"script", "style", "noscript", "template", "svg"}:
            self.hidden = max(0, self.hidden - 1)

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)
            if self.in_title:
                self.title_parts.append(data)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                     separators=(",", ":")).encode()).hexdigest()


def github_probe_token(url):
    from urllib.parse import urlsplit
    parsed = urlsplit(url)
    if (parsed.scheme == "https" and parsed.netloc == "api.github.com"
            and parsed.path.startswith("/repos/VKCOM/")
            and os.environ.get("GITHUB_EVENT_NAME") == "pull_request"):
        return os.environ.get("VK_MONITOR_READ_TOKEN", "")
    return ""


def read_source(source):
    request = Request(source["url"], headers={
        "User-Agent": "VK-Music-Export-Upstream-Monitor/1.0",
        "Accept-Language": "ru-RU,ru;q=0.9" if source["kind"] == "legal" else "en",
        "Accept": "application/json" if source["kind"] in {"api", "schema", "tags", "api_read", "contract_schema", "sdk_tree", "sdk_releases"} else "text/html",
    })
    token = github_probe_token(source["url"])
    if token:
        # urllib never forwards an unredirected header to a new request.
        request.add_unredirected_header("Authorization", "Bearer " + token)
    try:
        # Reachability treats redirects as an edge response, not a successful login.
        # Other sources can follow ordinary HTTPS redirects without credentials.
        opener = build_opener(NoRedirect()) if source["kind"] == "reachability" else build_opener(HTTPSRedirect(
            ("dev.vk.com", "dev.vk.ru") if source["id"] in {"vk-api-docs", "vk-rules"} else
            ("vk.com", "vk.ru", "m.vk.com", "m.vk.ru") if source["kind"] == "legal" and source["url"].startswith("https://vk.com/") else
            ("id.vk.com", "id.vk.ru") if source["kind"] == "legal" and source["url"].startswith("https://id.vk.com/") else ()))
        url, body = net.read(opener, request, LIMIT, source["kind"] == "reachability")
        if source["kind"] == "reachability":
            return None
        if not url.startswith("https://"):
            raise Unavailable("insecure-redirect")
        if source["kind"] == "legal" and not legal_browser.same_document(source["url"],url):
            print(f"{source['id']}: legal HTTP redirect: "+legal_browser.redirect_diagnostic(url))
            raise Unavailable("legal-document-redirect")
        if len(body) > LIMIT:
            raise Unavailable("response-too-large")
        return body
    except HTTPError as exc:
        if source["kind"] == "reachability" and 300 <= exc.code < 400:
            return None
        if net.github_rate_limit(exc):
            print(f"{source['id']}: confirmed GitHub rate limit; cooldown until {net.github_cooldown(exc)} UTC epoch")
            raise Unavailable("github-rate-limited") from None
        raise Unavailable("http-" + str(exc.code)) from None
    except (URLError, TimeoutError, OSError, HTTPException):
        raise Unavailable("network") from None


def normalize(kind, body, source=None):
    if kind == "reachability":
        return {"edge": "reachable"}
    if kind == "legal":
        try:
            return legal_documents.extract(body, source["legal_document"])
        except legal_documents.DocumentUnverified as exc:
            print(f"{source['id']}: legal diagnostic={exc.reason}; chars={exc.characters}; blocks={exc.block_count}")
            error = Unavailable("legal-document-unverifiable")
            error.legal_reason = exc.reason
            raise error from None
        except (ValueError, UnicodeError, RecursionError):
            raise Unavailable("legal-document-unverifiable") from None
    if kind == "html":
        parser = PageText()
        parser.feed(body.decode("utf-8", errors="replace"))
        value = " ".join(" ".join(parser.parts).split())
        # Documentation itself can legitimately mention CAPTCHA and API
        # access-denied errors. A challenge in a title/form is stronger evidence.
        challenge = r"captcha|checking your browser|access denied|just a moment|проверка браузера"
        title = " ".join(parser.title_parts)
        mentions_challenge = bool(re.search(challenge, value, re.I))
        doc_context = (source and source.get("id") == "vk-api-docs"
                       and len(parser.doc_links) >= 3 and len(value) >= 500
                       and bool(re.search(r"\bAPI\b|документаци[яию]|методы", value, re.I)))
        reason = None
        if parser.challenge_form or re.search(challenge, title, re.I):
            reason = "challenge"
        elif len(value) < 150:
            reason = "short"
        elif mentions_challenge and not doc_context:
            reason = "challenge-text"
        if reason:
            # No response body or page title in the log.
            print(f"HTML diagnostic: {reason}; text-length={len(value)}; doc-links={len(parser.doc_links)}")
            raise Unavailable("page-unverifiable")
        return {"text_sha256": digest(value)}
    try:
        data = json.loads(body)
        if kind in {"api_read", "contract_schema", "sdk_tree", "sdk_releases"}:
            return contracts.normalize(kind, data, source or {})
        if kind == "api":
            # Expected public signal is an API error without credentials.
            # Do not mistake this for an authorized music/login test.
            code = data["error"]["error_code"]
            if type(code) is not int:
                raise ValueError()
            if code not in {5, 15}:
                raise Unavailable("unexpected-api-error-" + str(code))
            fields = sorted(data["error"])
            if len(fields) > 64 or not all(state_store.SAFE_KEY.fullmatch(k) for k in fields):
                raise ValueError()
            return {"error_code": code, "error_fields": fields}
        if kind == "schema":
            if data.get("truncated"):
                raise ValueError()
            result = {}
            for entry in data["tree"]:
                path, sha = entry["path"], entry["sha"]
                if entry["type"] == "blob" and (path.split("/")[0] in SCHEMA_DIRS
                        or path in {"errors.json", "schema.json"}):
                    if not re.fullmatch(r"[a-zA-Z0-9_./-]+", path) or not SHA.fullmatch(sha):
                        raise ValueError()
                    result[path] = sha
            if not result:
                raise ValueError()
            return result
        if kind == "tags":
            if not isinstance(data, list):
                raise ValueError()
            result = {}
            for item in data:
                name, sha = item["name"], item["commit"]["sha"]
                if not SHA.fullmatch(sha):
                    raise ValueError()
                # Never place arbitrary upstream tag text in issue Markdown.
                result[digest(name)] = sha
            return result
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        raise Unavailable("unexpected-response") from None
    raise ValueError("Unknown source type")


def transition(previous, snapshot, failure, now, source=None):
    """Two matching changes or consecutive failures; keep last good baseline."""
    state = dict(previous)
    state["checked_at"] = now
    events = []
    if source and source.get("store") == "galaxy-store":
        code = store_metadata.unresolved_code(snapshot) or store_metadata.unresolved_failure_code(failure)
        if code:
            # A recognized, inconclusive storefront response is neither a
            # release baseline nor a transport outage. Keep any real incident
            # and last verified version until a conclusive observation arrives.
            state["failure"] = failure or store_metadata.catalog_failure(snapshot)
            if store_metadata.unresolved_code(previous.get("baseline")) or store_metadata.unresolved_code(previous.get("candidate")):
                # Old collectors advanced last_success on inconclusive data.
                # Its true verified time cannot be reconstructed from this record.
                state.pop("last_success",None)
            state.pop("candidate",None)
            state.pop("failure_count",None)
            return state, events
        if not failure and store_metadata.unresolved_code(previous.get("baseline")):
            # Older collectors promoted this diagnostic to baseline. It contains
            # no verified app data: reinitialize on the first conclusive result.
            previous = {k:v for k,v in previous.items() if k not in {"baseline","candidate"}}
            state.pop("baseline",None)
            state.pop("candidate",None)
    if failure:
        state.pop("candidate", None)
        count = previous.get("failure_count", 0) + 1
        # The old generic redirect could already have a long failure streak.
        # Start the bounded timeout retry schedule once, without re-opening
        # or resolving the existing incident.
        if (source and source.get("legal_browser_primary") and previous.get("incident")
                and previous.get("failure") == "legal-browser-document-redirect"
                and failure in operations.TRANSIENT_LEGAL_REDIRECTS):
            count = 2
        state.update(failure=failure, failure_count=count)
        if count >= 2 and not previous.get("incident"):
            state["incident"] = failure
            events.append(("availability", failure))
        return state, events
    # Migrate old whole-page fingerprints before confirming a recovery. A
    # legacy baseline must not make one newly extracted document sufficient.
    if source and source["kind"] == "legal" and "text_sha256" in previous.get("baseline",{}):
        previous = {k:v for k,v in previous.items() if k not in {"baseline","candidate"}}
        state.pop("baseline",None)
        state.pop("candidate",None)
    state.pop("retry_at", None)
    state["last_success"] = now
    state.pop("failure", None)
    state.pop("failure_count", None)
    # A successful legal-page retrieval is not yet a confirmed recovery.
    # Reuse the normal document candidate so a failure clears the evidence and
    # a different fingerprint restarts confirmation. No new state fields.
    if source and source["kind"] == "legal" and previous.get("incident"):
        if previous.get("candidate") != snapshot:
            state["candidate"] = snapshot
            return state, events
    if state.pop("incident", None):
        detail = ("Legal document verified in two consecutive matching observations"
                  if source and source["kind"] == "legal" else "Public signal available again")
        events.append(("recovery", detail))
    if source and source["kind"] in {"store", "store_catalog"} and "baseline" in previous:
        baseline, snapshot = store_metadata.comparable(previous["baseline"], snapshot)
        previous = {**previous, "baseline": baseline}
        state["baseline"] = baseline
    if "baseline" not in previous:
        if source and source["kind"] == "legal":
            if previous.get("candidate") == snapshot:
                state["baseline"] = snapshot
                state.pop("candidate",None)
            else:
                state["candidate"] = snapshot
            return state,events
        state["baseline"] = snapshot
        state.pop("candidate", None)
    elif previous["baseline"] == snapshot:
        state.pop("candidate", None)
    elif previous.get("candidate") == snapshot:
        old = previous["baseline"]
        changed = sorted(k for k in old.keys() | snapshot.keys() if old.get(k) != snapshot.get(k))
        detail = "Baseline fingerprint: " + digest(old) + "\nNew fingerprint: " + digest(snapshot)
        if set(old) == {"version"} and set(snapshot) == {"version"}:
            detail = f"Previous version: {old['version']}\nObserved version: {snapshot['version']}"
        elif changed:
            detail += "\nChanged keys (maximum 40): " + ", ".join(changed[:40])
        if source and source["kind"] in {"store", "store_catalog"}:
            detail = store_metadata.describe(old, snapshot)
        elif source and source["kind"] == "legal":
            detail = legal_documents.describe(old,snapshot)
        elif source:
            classification = contracts.classify(source, old, snapshot)
            if classification:
                detail = classification + "\n" + detail
        events.append(("change", detail))
        state["baseline"] = snapshot
        state.pop("candidate", None)
    else:
        state["candidate"] = snapshot
    return state, events


def gh_api(endpoint, method="GET", payload=None, paginate=False):
    cmd = ["gh", "api", "--method", method, endpoint]
    if paginate:
        cmd += ["--paginate", "--slurp"]
    if payload is not None:
        cmd += ["--input", "-"]
    result = subprocess.run(cmd, input=json.dumps(payload) if payload is not None else None,
                            text=True, capture_output=True, check=True, timeout=45)
    return json.loads(result.stdout)


def notify(repo, source, kind, detail, event_id):
    # Stable incident title + exact bot author prevent duplicate issues on reruns.
    topic = "availability" if kind == "recovery" else kind
    title = f"{PREFIX} {source['id']}: {topic}"
    endpoint = f"repos/{repo}/issues"
    pages = gh_api(endpoint + "?state=all&per_page=100", paginate=True)
    matches = [i for page in pages for i in page if "pull_request" not in i
               and i["title"] == title and i["user"]["login"] == "github-actions[bot]"]
    issue = next((i for i in matches if i.get("state", "open") == "open"), None)
    if kind == "recovery" and issue is None:
        return
    run = f"https://github.com/{repo}/actions/runs/{os.environ['GITHUB_RUN_ID']}"
    marker = "<!-- vk-monitor:" + event_id + " -->"
    body = (f"Severity: {source['severity']}\n\nSource: {source['url']}\n\n"
            f"Component: {source['component']}\n\n"
            + (f"Official app link: {source['official_link']}\n\n" if source.get("official_link") else "")
            + f"Requested region: {source.get('region', 'not specified')} ({source.get('scope', 'public signal')})\n\n"
            f"Signal: {kind}\n\n"
            + "\n".join("    " + line for line in detail.splitlines())
            + ("\n\nLegal document verification failed. This does not establish that the document was removed "
               "or that VK Music is unavailable. The incident remains open until two consecutive "
               "observations verify matching document content."
               if source.get("kind") == "legal" and kind == "availability" else "")
            + f"\n\n[Workflow run]({run})\n\n"
            "Public probe only. Not proof of a VK-wide outage, successful login, "
            "or music access. Review manually.\n\n" + marker)
    # Search historical bot issues too: the POST could have succeeded before
    # a transport failure, or a developer could have closed the issue.
    for existing in matches:
        item = endpoint + "/" + str(existing["number"])
        comments = gh_api(item + "/comments?per_page=100", paginate=True)
        seen = marker in (existing.get("body") or "") or any(
            marker in (comment.get("body") or "") for page in comments for comment in page
            if comment["user"]["login"] == "github-actions[bot]"
        )
        if seen:
            if kind == "recovery" and existing.get("state", "open") == "open":
                gh_api(item, "PATCH", {"state": "closed", "state_reason": "completed"})
            return
    if issue is None:
        gh_api(endpoint, "POST", {"title": title, "body": body})
    else:
        item = endpoint + "/" + str(issue["number"])
        gh_api(item + "/comments", "POST", {"body": body})
        if kind == "recovery":
            gh_api(item, "PATCH", {"state": "closed", "state_reason": "completed"})


def load_config():
    sources = json.loads((ROOT / "config.json").read_text())
    ids = set()
    for source in sources:
        name = source["id"]
        if (not state_store.SAFE_ID.fullmatch(name) or name in ids
                or type(source["minutes"]) is not int or source["minutes"] < 30
                or source["kind"] not in {"store", "reachability", "html", "api", "schema", "tags", "api_read", "contract_schema", "sdk_tree", "sdk_releases", "store_catalog", "legal"}
                or not source["url"].startswith("https://")):
            raise ValueError("Invalid monitor configuration")
        if source["kind"] == "legal" and source.get("legal_document") not in legal_documents.IDENTITY:
            raise ValueError("Invalid legal document type")
        ids.add(name)
    return sources


def select_sources(sources, state, force, core_only=False, regional_shard=None, regional_budget=None, world_shard=None, world_budget=None):
    core = [s for s in sources if "regional_shard" not in s and "world_shard" not in s]
    regional = [s for s in sources if "regional_shard" in s]
    world = [s for s in sources if "world_shard" in s]
    if world_shard is not None:
        return [s for s in world if s["world_shard"] == world_shard]
    if core_only:
        return [s for s in core if s["kind"] != "legal"]
    if regional_shard is not None:
        return [s for s in regional if s["regional_shard"] == regional_shard]
    if regional_budget is None:
        return core + regional + world
    now = int(time.time())
    lanes = (operations.choose(core, state["sources"], None, now, force),
             operations.choose(regional, state["sources"], regional_budget, now, force),
             operations.choose(world, state["sources"], world_budget or 0, now, force))
    return [s for row in zip_longest(*lanes) for s in row if s is not None]


def select_mode(sources, mode, target=""):
    if mode == "all":
        return sources
    if mode == "legal":
        return [s for s in sources if s["kind"] == "legal"]
    if mode == "api":
        return [s for s in sources if s["kind"] in {"api","api_read","schema","contract_schema"} or s["id"] == "vk-api-docs"]
    if mode == "sdk":
        return [s for s in sources if s["kind"] in {"tags","sdk_tree","sdk_releases"}]
    if mode == "stores":
        return [s for s in sources if s["kind"] in {"store","store_catalog"}]
    if mode == "google-play":
        return [s for s in sources if s.get("store") == "google-play"]
    if mode == "region":
        if not re.fullmatch(r"[A-Z]{2}",target.upper()):
            raise ValueError("Invalid region")
        result = [s for s in sources if s.get("region", "RU" if s["kind"] == "store" else "") == target.upper()]
    elif mode == "source":
        result = [s for s in sources if s["id"] == target]
    else:
        raise ValueError("Unsupported monitor mode")
    if not result:
        raise ValueError("Unknown target")
    return result


def order_legal_probes(selected, records, now):
    """Give music pages a turn first within ordinary VK document slots.

    Leave other work, confirmation requests and overdue sources in place.
    Keep the order within each service so an older observation stays first.
    """
    slots = []
    for index, source in enumerate(selected):
        if not source.get("legal_browser_primary"):
            continue
        record = records.get(source["id"], {})
        checked = record.get("checked_at")
        if (record.get("candidate") or record.get("failure_count") == 1
                or (checked and now > checked + operations.interval(source, record)*60 + 3600)):
            continue
        slots.append(index)
    ordered = sorted((selected[i] for i in slots),
                     key=lambda s: not s["id"].startswith("vk-music-"))
    for index, source in zip(slots, ordered):
        selected[index] = source


def render_legal(source, browser=None):
    print(f"{source['id']}: rendering public page with installed browser")
    try:
        extract = lambda body: legal_documents.extract(body,source["legal_document"])
        if source.get("legal_browser_async"):
            result = legal_browser.render_with_alternate(
                source["url"], extract, source.get("legal_alternate_urls", []), browser)
        else:
            result = legal_browser.render(source["url"], extract)
        print(f"{source['id']}: rendered document verified")
        return result
    except legal_browser.BrowserUnavailable as browser_error:
        print(f"{source['id']}: {browser_error}")
        raise Unavailable(str(browser_error)) from None


def observe_source(source, browser=None):
    if source["kind"] == "legal" and source.get("legal_browser_primary"):
        return render_legal(source, browser)
    if source["kind"] == "store":
        return store_versions.fetch_version(source)
    if source["kind"] == "store_catalog":
        return store_versions.fetch_catalog(source)
    # A HTTP 200 response may contain a transient interstitial or incomplete
    # page. Retry only this validation error, once, on the same official URL.
    for attempt in range(2):
        try:
            return normalize(source["kind"], read_source(source), source)
        except Unavailable as exc:
            if (source["kind"],str(exc)) not in {("html","page-unverifiable"),("legal","legal-document-unverifiable")}:
                raise
            if getattr(exc, "legal_reason", "") == "challenge":
                raise
            if not attempt:
                print(f"{source['id']}: HTML validation failed; retrying once")
                time.sleep(3)
                continue
            if not source.get("legal_browser") or getattr(exc,"legal_reason","") not in {"short","structure","identity","service-identity","privacy-identity"}:
                raise
            return render_legal(source)


def run(state_path, force, dry_run, stores_only=False, core_only=False, regional_shard=None, regional_budget=None, world_shard=None, world_budget=None, mode="scheduled", target="", ci_probe=False, trigger=None, max_seconds=None, browser=None):
    if max_seconds is not None and (type(max_seconds) is not int or not 1 <= max_seconds <= 1200 or force or dry_run or mode != "scheduled"):
        raise ValueError("Time budget requires a normal automatic collection and 1..1200 seconds")
    deadline = time.monotonic()+max_seconds if max_seconds is not None else None
    sources = load_config()
    state = state_store.load(state_path, sources)
    all_available = True
    started = int(time.time())
    net.REQUESTS = net.RETRIES = 0
    counts = dict.fromkeys(operations.COUNTERS, 0)
    initial_ids = {e["id"] for e in state["pending"]}
    selected = select_sources(sources, state, force, core_only, regional_shard, regional_budget, world_shard, world_budget)
    if mode != "scheduled":
        selected = select_mode(sources, mode, target)
        if mode == "legal" and force and dry_run:
            # Count every registered document. The due check in the loop
            # below still honours server pauses and reports skipped sources.
            selected.sort(key=lambda s: (not s["id"].startswith("vk-music-"), s["id"]))
        else:
            # Bound manual runs without changing scheduled priorities.
            selected = operations.choose(selected, state["sources"], 36, started, force)
    if not dry_run and mode in {"scheduled", "legal"}:
        order_legal_probes(selected, state["sources"], started)
    internal_failure = False
    outcomes = {}
    if stores_only:
        selected = [s for s in selected if s["kind"] in {"store","store_catalog"}]
    checked = 0
    next_vk_document = None
    for source in selected:
        if deadline is not None and time.monotonic() >= deadline:
            print(f"Batch time budget reached; checked={checked}; remaining={len(selected)-checked}; progress will be saved")
            all_available = False
            break
        if not dry_run and len(state["pending"]) >= state_store.MAX_PENDING - 2:
            print("Queue near capacity; stop collection, preserve pending delivery")
            break
        if stores_only and source["kind"] not in {"store", "store_catalog"}:
            continue
        name = source["id"]
        previous = state["sources"].get(name, {})
        now = int(time.time())
        if not operations.due(source, previous, now, force):
            if ci_probe:
                outcomes[name] = probe_report.classify(source, deferred=previous.get("retry_at",0)>now)
            if dry_run and force and not source.get("scope","").startswith("experimental-"):
                all_available = False
            continue
        if source.get("legal_browser_primary"):
            # Space document starts, counting time already spent on other
            # sources. Never start a delayed check outside the run budget.
            if next_vk_document is not None:
                if deadline is not None and next_vk_document >= deadline:
                    print("Document deferred to next collection: insufficient batch time")
                    all_available = False
                    continue
                remaining = next_vk_document - time.monotonic()
                if remaining > 0:
                    time.sleep(remaining)
                if deadline is not None and time.monotonic() >= deadline:
                    all_available = False
                    break
            next_vk_document = time.monotonic() + VK_DOCUMENT_SPACING
            now = int(time.time())
        counts["probes"] += 1
        checked += 1
        net.RETRY_AT = 0
        try:
            if browser is not None and source.get("legal_browser_primary"):
                snapshot = observe_source(source, browser)
            else:
                snapshot = observe_source(source)
            state_store.snapshot(snapshot, source["kind"])
            failure = None
        except (Unavailable, store_versions.StoreUnavailable) as exc:
            snapshot, failure = None, str(exc)
        except Exception as exc:
            # One malformed source must not prevent other probes. Do not print
            # exception messages or response bodies; expose a fixed category.
            snapshot, failure = None, "probe-internal-error"
            internal_failure = True
            print(f"{name}: internal probe exception {type(exc).__name__}")
        if net.RETRY_AT > now:
            # Respect a store-wide cooldown for other requests to the same
            # public storefront, not only the package that received it.
            from urllib.parse import urlsplit
            for peer in sources:
                same = (peer.get("store") == source["store"] if source.get("store") else
                        urlsplit(peer["url"]).netloc == urlsplit(source["url"]).netloc)
                if same and peer["id"] != name:
                    r = state["sources"].setdefault(peer["id"], {})
                    r["retry_at"] = max(r.get("retry_at",0),net.RETRY_AT)
        if ci_probe:
            outcomes[name] = probe_report.classify(source,snapshot,failure)
        if failure:
            counts["failures"] += 1
        if failure and not source.get("scope", "").startswith("experimental-"):
            all_available = False
        if source.get("store") == "galaxy-store" and store_metadata.unresolved_code(snapshot):
            all_available = False
        # Experimental region selection is not verified. Do not generate region
        # availability incidents or claims based on an undocumented selector.
        if source.get("scope", "").startswith("experimental-") and not (source.get("store") == "galaxy-store" and store_metadata.unresolved_code(snapshot)):
            print(f"{name}: experimental {failure or (snapshot.get('listing', 'observed') if snapshot else 'unknown')}; no region assertion")
            # Keep the last genuine card on a transient error. The report
            # exposes current flags only on a successful observation.
            observed_record = {**previous, "checked_at": now}
            for field in ("candidate", "failure_count", "retry_at"):
                observed_record.pop(field, None)
            if failure:
                observed_record["failure"] = failure
            else:
                observed_record.update(last_success=now, baseline=snapshot)
                observed_record.pop("failure", None)
            state["sources"][name] = observed_record
            if net.RETRY_AT > now:
                state["sources"][name]["retry_at"] = net.RETRY_AT
            continue
        updated, events = transition(previous, snapshot, failure, now, source)
        if net.RETRY_AT > now:
            updated["retry_at"] = net.RETRY_AT
        observed = ("version=" + snapshot["version"] if snapshot and "version" in snapshot else "observed")
        if snapshot and "listing" in snapshot:
            observed = snapshot["listing"] + (" " + observed if "version" in snapshot else "")
            if snapshot["listing"] == "unresolved":
                observed += " catalog_error=" + snapshot["catalog_error"]
                print(f"::warning::{name}: public catalog response recognized; app availability unverified")
        if snapshot and source["kind"] == "legal":
            observed = f"document-verified; blocks={len(snapshot['blocks'])}; sha256={snapshot['document_sha256']}"
        if snapshot and source["kind"] in {"store", "store_catalog"}:
            observed += "; metadata=" + ",".join(sorted(snapshot.keys() & store_metadata.FIELDS))
        print(f"{name}: {failure or observed}; events={len(events)}")
        for kind, detail in events:
            counts[{"change":"changes","availability":"incidents","recovery":"recoveries"}[kind]] += 1
            if dry_run:
                print(f"  {kind}: {detail}")
            else:
                sequence = updated.get("sequence", 0) + 1
                updated["sequence"] = sequence
                state["pending"].append({"id": digest([name, sequence, now, kind, detail]),
                                         "source": name, "kind": kind, "detail": detail,
                                         "observed_at": now})
        if not failure and not store_metadata.unresolved_code(snapshot) and updated.get("baseline") is not None:
            updated["stable_since"] = previous.get("stable_since", now) if updated.get("baseline") == previous.get("baseline") else now
        state["sources"][name] = updated
    if not dry_run:
        ended = int(time.time())
        counts.update(requests=net.REQUESTS, retries=net.RETRIES, seconds=max(0, ended-started))
        operations.record_run(state, started, ended, counts, [e for e in state["pending"] if e["id"] not in initial_ids], scheduled=mode == "scheduled", trigger=trigger)
        state_store.save(state_path, state, sources)
    if ci_probe:
        probe_report.publish(selected,outcomes)
    if dry_run and mode == "legal":
        print(f"Legal coverage: {checked-counts['failures']}/{len(selected)} verified; {counts['failures']} failed; {len(selected)-checked} skipped")
        if internal_failure:
            raise SystemExit("Internal legal probe error")
    return all_available


def notify_group(repo, key, events, by_id):
    """Stable grouped thread with per-event markers; retry-safe even if membership changes."""
    title = f"{PREFIX} google-play-{key[0]}: {key[1]}"
    endpoint = f"repos/{repo}/issues"
    pages = gh_api(endpoint + "?state=all&per_page=100", paginate=True)
    matches = [i for page in pages for i in page if "pull_request" not in i
               and i["title"] == title and i["user"]["login"] == "github-actions[bot]"]
    markers = set()
    for issue in matches:
        item = endpoint + "/" + str(issue["number"])
        texts = [issue.get("body") or ""]
        texts += [c.get("body") or "" for page in gh_api(item + "/comments?per_page=100", paginate=True)
                  for c in page if c["user"]["login"] == "github-actions[bot]"]
        for body in texts:
            markers.update(re.findall(r"<!-- vk-monitor:([a-f0-9]{64}) -->", body))
    remaining = [e for e in events if e["id"] not in markers]
    if not remaining:
        return
    lines = ["Public Google Play listing observations; not proof of installation eligibility.",
             "", "Region | Source | Observed (UTC epoch)", "---|---|---"]
    for e in remaining:
        s = by_id[e["source"]]
        lines.append(f"{s['region']} | {s['id']} | {e['observed_at']}")
    lines += ["", f"Workflow: https://github.com/{repo}/actions/runs/{os.environ['GITHUB_RUN_ID']}", ""]
    lines += ["<!-- vk-monitor:" + e["id"] + " -->" for e in remaining]
    body = "\n".join(lines)
    opened = next((i for i in matches if i.get("state") == "open"), None)
    if opened:
        gh_api(endpoint + "/" + str(opened["number"]) + "/comments", "POST", {"body":body})
    else:
        gh_api(endpoint,"POST",{"title":title,"body":body})


def deliver(state_path, sender=None):
    sources = load_config()
    state = state_store.load(state_path, sources)
    by_id = {s["id"]: s for s in sources}
    repo = os.environ["GITHUB_REPOSITORY"]
    blocked = set()
    done = set()
    # Group only the oldest outstanding event per source in each wave.
    # A failed source cannot deliver a later event ahead of its earlier one.
    batches = 0
    while batches < 16:
        heads = {}
        for e in state["pending"]:
            if e["id"] not in done and e["source"] not in blocked:
                heads.setdefault(e["source"],e)
        if not heads:
            break
        groups = {}
        for e in heads.values():
            key = operations.grouping(e,by_id[e["source"]])
            groups.setdefault(key if key else ("single",e["id"]),[]).append(e)
        for key, batch in groups.items():
            for offset in range(0,len(batch),40):
                if batches >= 16:
                    break
                batches += 1
                chunk = batch[offset:offset+40]
                try:
                    if sender is not None:
                        sender(chunk)
                    elif key[0] == "single":
                        e = chunk[0]
                        notify(repo,by_id[e["source"]],e["kind"],e["detail"],e["id"])
                    else:
                        notify_group(repo,key,chunk,by_id)
                    done.update(e["id"] for e in chunk)
                except Exception as exc:
                    print(f"Notification delivery failed ({type(exc).__name__}); retained {len(chunk)} events")
                    blocked.update(e["source"] for e in chunk)
    remaining = [e for e in state["pending"] if e["id"] not in done]
    state["pending"] = remaining
    if "ops" in state:
        state["ops"]["pending"] = len(remaining)
        if not remaining:
            state["ops"]["delivered_at"] = int(time.time())
    state_store.save(state_path, state, sources)
    print(f"Pending events: {len(remaining)}")
    return not remaining


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--state", type=Path, required=True)
    cli.add_argument("--force", action="store_true")
    cli.add_argument("--dry-run", action="store_true")
    cli.add_argument("--stores-only", action="store_true")
    policy = cli.add_mutually_exclusive_group()
    policy.add_argument("--require-all", action="store_true", help="Strict coverage audit; fail if a required source is unverified")
    policy.add_argument("--ci-probe", action="store_true", help="Report upstream coverage; fail on internal or unknown probe errors")
    cli.add_argument("--core-only", action="store_true", help="Exclude extended regional probes")
    cli.add_argument("--regional-shard", type=int, choices=range(4), help="Probe one regional CI shard")
    cli.add_argument("--regional-budget", type=int, choices=range(1, 33), help="Limit extended regional probes in a production run")
    cli.add_argument("--world-shard", type=int, choices=range(16))
    cli.add_argument("--world-budget", type=int, choices=range(1, 65))
    cli.add_argument("--max-seconds", type=int, help="Soft automatic batch time budget (1..1200 seconds), checked between sources")
    cli.add_argument("--mode", choices=("scheduled","all","api","sdk","stores","google-play","region","source","legal"), default="scheduled")
    cli.add_argument("--target", default="")
    cli.add_argument("--trigger", choices=("github", "cloudflare"), help="Origin of a bounded automatic collection")
    cli.add_argument("--deliver", action="store_true", help="Deliver persisted pending events, no probing")
    args = cli.parse_args()
    if args.deliver:
        if args.force or args.dry_run or args.stores_only or args.require_all or args.ci_probe or args.core_only or args.regional_shard is not None or args.regional_budget is not None or args.world_shard is not None or args.world_budget is not None or args.max_seconds is not None or args.mode != "scheduled" or args.target or args.trigger:
            cli.error("--deliver cannot be combined with probe flags")
        if not deliver(args.state):
            raise SystemExit("Some issue events remain queued")
    else:
        if args.max_seconds is not None and (not 1 <= args.max_seconds <= 1200 or args.force or args.dry_run or args.mode != "scheduled"):
            cli.error("--max-seconds requires a normal automatic collection and 1..1200 seconds")
        if args.trigger and (args.mode != "scheduled" or args.force or args.dry_run):
            cli.error("--trigger requires a normal automatic collection")
        if (args.require_all or args.ci_probe) and not (args.dry_run and args.force):
            cli.error("Coverage policies require --dry-run --force")
        if args.stores_only and not args.dry_run:
            cli.error("--stores-only requires --dry-run")
        if args.core_only and args.regional_shard is not None:
            cli.error("Choose core or regional shard")
        if args.regional_shard is not None and not args.dry_run:
            cli.error("--regional-shard requires --dry-run")
        if args.world_shard is not None and (not args.dry_run or args.core_only or args.regional_shard is not None):
            cli.error("--world-shard requires an exclusive dry run")
        with legal_browser.DocumentBatch() as browser:
            available = run(args.state, args.force, args.dry_run, args.stores_only, args.core_only, args.regional_shard, args.regional_budget, args.world_shard, args.world_budget, args.mode, args.target, args.ci_probe, args.trigger, args.max_seconds, browser=browser)
        if args.require_all and not available:
            raise SystemExit("One or more public sources could not be verified")
