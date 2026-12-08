"""Public upstream signals. No VK account, media, cookies or token required."""
import argparse
import hashlib
import json
import os
import re
import subprocess
import time
from html.parser import HTMLParser
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, build_opener, HTTPRedirectHandler

import store_versions

ROOT = Path(__file__).parent
LIMIT = 8 * 1024 * 1024
PREFIX = "[VK Monitor]"
SCHEMA_DIRS = {"audio", "catalog", "auth", "users", "friends"}
SHA = re.compile(r"[a-f0-9]{40}\Z")


class Unavailable(Exception):
    """Sanitized failure category (never an upstream response body)."""


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class PageText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.hidden = 0
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style", "noscript", "template", "svg"}:
            self.hidden += 1

    def handle_endtag(self, tag):
        if tag in {"script", "style", "noscript", "template", "svg"}:
            self.hidden = max(0, self.hidden - 1)

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                     separators=(",", ":")).encode()).hexdigest()


def read_source(source):
    request = Request(source["url"], headers={
        "User-Agent": "VK-Music-Export-Upstream-Monitor/1.0",
        "Accept": "application/json" if source["kind"] in {"api", "schema", "tags"} else "text/html",
    })
    try:
        # Reachability treats redirects as an edge response, not a successful login.
        # Other sources can follow ordinary HTTPS redirects without credentials.
        opener = build_opener(NoRedirect()) if source["kind"] == "reachability" else build_opener()
        with opener.open(request, timeout=15) as response:
            if source["kind"] == "reachability":
                return None
            if not response.url.startswith("https://"):
                raise Unavailable("insecure-redirect")
            body = response.read(LIMIT + 1)
            if len(body) > LIMIT:
                raise Unavailable("response-too-large")
            return body
    except HTTPError as exc:
        if source["kind"] == "reachability" and 300 <= exc.code < 400:
            return None
        raise Unavailable("http-" + str(exc.code)) from None
    except (URLError, TimeoutError, OSError):
        raise Unavailable("network") from None


def normalize(kind, body):
    if kind == "reachability":
        return {"edge": "reachable"}
    if kind == "html":
        parser = PageText()
        parser.feed(body.decode("utf-8", errors="replace"))
        value = " ".join(" ".join(parser.parts).split())
        if len(value) < 150 or re.search(
            r"captcha|checking your browser|access denied|just a moment|проверка браузера",
            value, re.I
        ):
            raise Unavailable("page-unverifiable")
        return {"text_sha256": digest(value)}
    try:
        data = json.loads(body)
        if kind == "api":
            # Expected public signal is an API error without credentials.
            # Do not mistake this for an authorized music/login test.
            code = data["error"]["error_code"]
            if type(code) is not int:
                raise ValueError()
            if code != 5:
                raise Unavailable("unexpected-api-error-" + str(code))
            return {"error_code": code, "error_fields": sorted(data["error"])}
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
    except (ValueError, KeyError, TypeError, AttributeError):
        raise Unavailable("unexpected-response") from None
    raise ValueError("Unknown source type")


def transition(previous, snapshot, failure, now):
    """Two matching observations confirm changes/failures; keep last good baseline."""
    state = dict(previous)
    state["checked_at"] = now
    events = []
    if failure:
        state.pop("candidate", None)
        count = previous.get("failure_count", 0) + 1 if previous.get("failure") == failure else 1
        state.update(failure=failure, failure_count=count)
        if count >= 2 and previous.get("incident") != failure:
            state["incident"] = failure
            events.append(("availability", failure))
        return state, events
    state.pop("failure", None)
    state.pop("failure_count", None)
    if state.pop("incident", None):
        events.append(("recovery", "Public signal available again"))
    if "baseline" not in previous:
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


def notify(repo, source, kind, detail):
    # Stable incident title + exact bot author prevent duplicate issues on reruns.
    topic = "availability" if kind == "recovery" else kind
    title = f"{PREFIX} {source['id']}: {topic}"
    endpoint = f"repos/{repo}/issues"
    pages = gh_api(endpoint + "?state=open&per_page=100", paginate=True)
    matches = [i for page in pages for i in page if "pull_request" not in i
               and i["title"] == title and i["user"]["login"] == "github-actions[bot]"]
    issue = matches[0] if matches else None
    if kind == "recovery" and issue is None:
        return
    run = f"https://github.com/{repo}/actions/runs/{os.environ['GITHUB_RUN_ID']}"
    marker = "<!-- vk-monitor:" + digest([kind, detail]) + " -->"
    body = (f"Severity: {source['severity']}\n\nSource: {source['url']}\n\n"
            f"Component: {source['component']}\n\n"
            f"Signal: {kind}\n\n"
            + "\n".join("    " + line for line in detail.splitlines())
            + f"\n\n[Workflow run]({run})\n\n"
            "Public probe only. Not proof of a VK-wide outage, successful login, "
            "or music access. Review manually.\n\n" + marker)
    if issue is None:
        gh_api(endpoint, "POST", {"title": title, "body": body})
    else:
        item = endpoint + "/" + str(issue["number"])
        comments = gh_api(item + "/comments?per_page=100", paginate=True)
        seen = marker in (issue.get("body") or "") or any(
            marker in (comment.get("body") or "") for page in comments for comment in page
            if comment["user"]["login"] == "github-actions[bot]"
        )
        if not seen:
            gh_api(item + "/comments", "POST", {"body": body})
        if kind == "recovery":
            gh_api(item, "PATCH", {"state": "closed", "state_reason": "completed"})


def run(state_path, force, dry_run, stores_only=False):
    sources = json.loads((ROOT / "config.json").read_text())
    old = json.loads(state_path.read_text()) if state_path.exists() else {}
    if not isinstance(old, dict):
        raise ValueError("Invalid state")
    state = dict(old)
    now = int(time.time())
    repo = os.environ.get("GITHUB_REPOSITORY")
    all_available = True
    for source in sources:
        if stores_only and source["kind"] != "store":
            continue
        name = source["id"]
        previous = old.get(name, {})
        # Poll cadence tolerates minor schedule jitter; candidates are checked
        # on the next scheduled run rather than waiting a full source interval.
        pending = "candidate" in previous or previous.get("failure_count") == 1
        interval = 30 if pending else source["minutes"]
        if not force and now - previous.get("checked_at", 0) < (interval - 5) * 60:
            continue
        try:
            snapshot = (store_versions.fetch_version(source) if source["kind"] == "store"
                        else normalize(source["kind"], read_source(source)))
            failure = None
        except (Unavailable, store_versions.StoreUnavailable) as exc:
            snapshot, failure = None, str(exc)
            all_available = False
        updated, events = transition(previous, snapshot, failure, now)
        observed = ("version=" + snapshot["version"] if snapshot and "version" in snapshot else "observed")
        print(f"{name}: {failure or observed}; events={len(events)}")
        for kind, detail in events:
            if dry_run:
                print(f"  {kind}: {detail}")
            else:
                notify(repo, source, kind, detail)
        state[name] = updated
    if not dry_run:
        state_path.write_text(json.dumps(state, sort_keys=True, indent=2) + "\n")
    return all_available


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--state", type=Path, required=True)
    cli.add_argument("--force", action="store_true")
    cli.add_argument("--dry-run", action="store_true")
    cli.add_argument("--stores-only", action="store_true")
    cli.add_argument("--require-all", action="store_true", help="Fail a read-only probe if any source fails")
    args = cli.parse_args()
    if args.require_all and not (args.stores_only and args.dry_run and args.force):
        cli.error("--require-all requires --stores-only --dry-run --force")
    if args.stores_only and not args.dry_run:
        cli.error("--stores-only requires --dry-run")
    available = run(args.state, args.force, args.dry_run, args.stores_only)
    if args.require_all and not available:
        raise SystemExit("One or more storefront versions could not be verified")
