"""Render an ordinary public legal page with the runner's installed browser."""
from contextlib import ExitStack, contextmanager
import http.client
import json
import os
from pathlib import Path
import re
import shutil
import signal
import socket
import subprocess
import tempfile
import time
from urllib.parse import parse_qs, urlsplit

LIMIT = 8 * 1024 * 1024
HOST_GROUPS = (
    {"vk.com", "vk.ru", "m.vk.com", "m.vk.ru"},
    {"id.vk.com", "id.vk.ru"},
    {"dev.vk.com", "dev.vk.ru"},
)


class BrowserUnavailable(Exception):
    pass


class IntermediateRouteTimeout(BrowserUnavailable):
    """Navigation stayed on an unknown VK route until the polling deadline."""


MUSIC_DOCUMENTS = {"music_license", "vkmusic_privacy"}
VK_HOSTS = HOST_GROUPS[0]
# A public browser check may finish by itself. Do not interact with it,
# read its content, follow query parameters, or retry a persistent challenge.
CHECK_PATHS = {"/challenge.html", "/challenge.php", "/captcha.php", "/captcha.html"}


def document_route(url):
    """Recognize only explicit document identifiers, not a generic legal page."""
    if url.netloc not in VK_HOSTS:
        return None
    path = url.path.rstrip("/")
    query = parse_qs(url.query, keep_blank_values=True, max_num_fields=12)
    # A language selector can change the language, not the document.
    # Accept only Russian equivalents for this Russian-language monitor.
    if "lang" in query:
        if query.pop("lang") not in (["0"], ["ru"], ["ru_RU"]):
            return None
    if path in {"/terms", "/privacy", "/terms/music"} and not query:
        return path
    if path.startswith("/legal/") and path.removeprefix("/legal/") in MUSIC_DOCUMENTS and not query:
        return path.removeprefix("/legal/")
    if path == "/legal" and set(query) == {"act"} and len(query["act"]) == 1 and query["act"][0] in MUSIC_DOCUMENTS:
        return query["act"][0]
    return None


def same_document(expected, actual):
    try:
        a, b = urlsplit(expected), urlsplit(actual)
        if not (a.scheme == b.scheme == "https"
                and a.username is None and b.username is None
                and a.password is None and b.password is None
                and any(a.netloc in g and b.netloc in g for g in HOST_GROUPS)):
            return False
        if a.netloc in VK_HOSTS:
            # Fragments can contain client-side routes. Only ordinary anchors
            # belong to the same legal page.
            if not all(re.fullmatch(r"[a-zA-Z0-9._-]{0,80}", u.fragment) for u in (a, b)):
                return False
            first, second = document_route(a), document_route(b)
            return first is not None and first == second
        return a.path.rstrip("/") == b.path.rstrip("/") and a.query == b.query
    except (ValueError, TypeError, AttributeError):
        return False


PUBLIC_ROUTE = re.compile(r"/(?:legal(?:/[a-z_]{1,48})?|terms(?:/[a-z_]{1,48})?|privacy|login(?:\.php)?|auth(?:\.php)?|join|captcha|challenge|away\.php|blank\.php|blocked|not_available|ru/rules)")


def redirect_diagnostic(actual):
    """Expose official route structure without arbitrary query values or credentials."""
    try:
        url = urlsplit(actual)
        host = url.netloc if any(url.netloc in g for g in HOST_GROUPS) else "other-host"
        path = url.path.rstrip("/") or "/"
        # Only public legal/entry routes, never arbitrary account paths.
        allowed_path = PUBLIC_ROUTE.fullmatch(path) or path == "/" or path in CHECK_PATHS
        if not allowed_path:
            path = "other-path"
        query = parse_qs(url.query,keep_blank_values=True,max_num_fields=12)
        known = sorted(k for k in query if k in {"act","id","doc","page","section","lang","to","redirect","redirect_uri","w"})
        selectors = []
        for key in ("act","id","doc","page","section","w"):
            if key in query and len(query[key]) == 1 and query[key][0] in MUSIC_DOCUMENTS | {"legal","show","music","music_privacy","terms","privacy","legal/music_license","legal/vkmusic_privacy"}:
                selectors.append(key+"="+query[key][0])
        return f"host={host}; path={path}; query-keys={','.join(known) or 'none'}; selectors={','.join(selectors) or 'none'}; other-query-keys={len(query)-len(known)}"
    except (ValueError, TypeError, AttributeError):
        return "invalid-url"


def command(port, method, path, data=None, timeout=8):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        conn.request(method, path, body=None if data is None else json.dumps(data).encode(),
                     headers={"Content-Type": "application/json; charset=utf-8"})
        response = conn.getresponse()
        raw = response.read(LIMIT + 1)
        if len(raw) > LIMIT:
            raise BrowserUnavailable("legal-browser-response-too-large")
        result = json.loads(raw)
        if response.status >= 400:
            # Only fixed diagnostic labels, never remote exception messages.
            value = result.get("value", {}) if isinstance(result, dict) else {}
            code = value.get("error", "") if isinstance(value, dict) else ""
            message = value.get("message", "") if isinstance(value, dict) else ""
            if not isinstance(message, str):
                message = ""
            phase = ("navigate" if method == "POST" and path.endswith("/url") else
                     "session" if path == "/session" else
                     "source" if path.endswith("/source") else "control")
            if code in {"timeout", "script timeout"}:
                reason = "legal-browser-navigation-timeout" if phase == "navigate" else "legal-browser-command-timeout"
            elif code == "insecure certificate" or re.search(r"net::ERR_(?:CERT|SSL|BLOCKED|ACCESS_DENIED)", message):
                reason = "legal-browser-access-denied"
            elif code == "unknown error" and re.search(r"net::ERR_(?:CONNECTION_RESET|CONNECTION_CLOSED|CONNECTION_TIMED_OUT|TIMED_OUT|NAME_NOT_RESOLVED|NETWORK_CHANGED|CONNECTION_REFUSED|ADDRESS_UNREACHABLE)\b", message):
                reason = "legal-browser-network"
            elif code == "session not created":
                reason = "legal-browser-session-failed"
            else:
                reason = "legal-browser-command-failed"
            print(f"Legal browser diagnostic: phase={phase}; category={reason}; status={response.status}")
            raise BrowserUnavailable(reason)
        if not isinstance(result, dict) or "value" not in result:
            raise BrowserUnavailable("legal-browser-invalid-response")
        return result["value"]
    except TimeoutError:
        raise BrowserUnavailable("legal-browser-command-timeout") from None
    except (OSError, ValueError, http.client.HTTPException):
        raise BrowserUnavailable("legal-browser-command-failed") from None
    finally:
        conn.close()


def executable():
    driver = shutil.which("chromedriver")
    if driver:
        return driver
    directory = os.environ.get("CHROMEWEBDRIVER")
    if directory:
        candidate = Path(directory) / "chromedriver"
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    raise BrowserUnavailable("legal-browser-unavailable")


@contextmanager
def driver_session(asynchronous):
    driver = executable()
    with tempfile.TemporaryDirectory(prefix="vk-legal-browser-") as temp:
        env = {k: v for k, v in os.environ.items()
               if k in {"PATH", "LANG", "LC_ALL", "DISPLAY", "LD_LIBRARY_PATH",
                        "SSL_CERT_FILE", "SSL_CERT_DIR", "XDG_RUNTIME_DIR"}}
        env.update(HOME=temp, XDG_CONFIG_HOME=temp, XDG_CACHE_HOME=temp)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        try:
            proc = subprocess.Popen([driver, f"--port={port}", "--allowed-ips=127.0.0.1"],
                                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL, env=env, start_new_session=True)
        except OSError:
            raise BrowserUnavailable("legal-browser-unavailable") from None
        session = None
        try:
            for _ in range(20):
                if proc.poll() is not None:
                    raise BrowserUnavailable("legal-browser-unavailable")
                try:
                    status = command(port, "GET", "/status", timeout=1)
                    if isinstance(status, dict) and status.get("ready"):
                        break
                except BrowserUnavailable:
                    pass
                time.sleep(0.25)
            else:
                raise BrowserUnavailable("legal-browser-start-timeout")
            # Match the configured Russian document language on the five
            # VK pages. Do not change the default VK ID browser profile.
            prefs = {"intl.accept_languages": "ru-RU,ru"} if asynchronous else {}
            result = command(port, "POST", "/session", {"capabilities": {"alwaysMatch": {
                "browserName": "chrome", "pageLoadStrategy": "none" if asynchronous else "eager",
                "acceptInsecureCerts": False,
                "goog:chromeOptions": {"prefs": prefs, "args": ["--headless=new", "--disable-dev-shm-usage",
                    "--no-first-run", "--no-default-browser-check",
                    "--lang=ru-RU", "--user-data-dir=" + str(Path(temp) / "profile")]}
            }}}, timeout=20)
            sid = result.get("sessionId") if isinstance(result, dict) else None
            if not isinstance(sid, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", sid):
                raise BrowserUnavailable("legal-browser-invalid-session")
            session = "/session/" + sid
            command(port, "POST", session + "/timeouts", {"pageLoad": 20000, "script": 5000})
            yield port, session
        finally:
            if session:
                try:
                    command(port, "DELETE", session, timeout=3)
                except BrowserUnavailable:
                    pass
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                proc.wait(timeout=3)


def render(url, extract, asynchronous=False):
    if not same_document(url, url):
        raise BrowserUnavailable("legal-browser-invalid-url")
    with driver_session(asynchronous) as (port, session):
        return navigate(port, session, url, extract, asynchronous)


class DocumentBatch(ExitStack):
    """Reuse an anonymous VK session only within this collection, after success."""

    def __init__(self):
        super().__init__()
        self.driver = None

    def render(self, url, extract, asynchronous=True):
        if not same_document(url, url) or urlsplit(url).netloc not in VK_HOSTS or not asynchronous:
            raise BrowserUnavailable("legal-browser-invalid-url")
        if self.driver is None:
            self.driver = self.enter_context(driver_session(True))
        port, session = self.driver
        try:
            result = navigate(port, session, url, extract, True)
        except BaseException:
            self.close()
            raise
        # The next async navigation must never see the previous document.
        # A failed reset discards the session, not a result already verified.
        try:
            command(port, "POST", session + "/url", {"url": "about:blank"}, timeout=3)
            for _ in range(5):
                if command(port, "GET", session + "/url", timeout=2) == "about:blank":
                    return result
                time.sleep(0.2)
        except BrowserUnavailable:
            pass
        self.close()
        return result

    def __exit__(self, *exc):
        self.driver = None
        return super().__exit__(*exc)


def navigate(port, session, url, extract, asynchronous):
    command(port, "POST", session + "/url", {"url": url}, timeout=25)
    # Give the public page time for its own client-side navigation. Never
    # request intermediate URLs, click buttons or read an off-route page.
    if asynchronous:
        time.sleep(3)
    return wait_document(port, session, url, extract, asynchronous)


def intermediate_vk_url(expected, actual):
    """Only permit passive waiting. Never accept this URL as a document."""
    try:
        target = urlsplit(actual)
        if (urlsplit(expected).netloc not in VK_HOSTS or target.scheme != "https"
                or target.netloc not in VK_HOSTS):
            return False
        # Match complete routes only. A shared prefix is insufficient evidence
        # of a login form or a different legal document during navigation.
        return not PUBLIC_ROUTE.fullmatch(target.path.rstrip("/").lower())
    except (ValueError, TypeError, AttributeError):
        return False


def intermediate_reason(expected, current):
    """Classify a stalled return without navigating to or storing query values."""
    try:
        target = urlsplit(current)
        if target.path.rstrip("/").lower() in CHECK_PATHS:
            return "legal-browser-challenge"
        params = parse_qs(target.query, keep_blank_values=True, max_num_fields=12)
        values = params.get("redirect", [])
        if len(values) == 1:
            value = values[0]
            if value.startswith("/") and not value.startswith("//"):
                value = "https://" + target.netloc + value
            if same_document(expected, value):
                return "legal-browser-document-redirect-return-timeout"
    except (ValueError, TypeError, AttributeError):
        pass
    return "legal-browser-document-redirect-timeout"


def wait_document(port, session, url, extract, asynchronous=False):
    """Wait for legal content, not for incidental assets. No challenge handling."""
    deadline = time.monotonic() + (45 if asynchronous else 20)
    last = None
    waiting = False
    last_diagnostic = None
    timeout_reason = "legal-browser-document-redirect-timeout"

    def on_document():
        nonlocal waiting, timeout_reason
        current = command(port, "GET", session + "/url", timeout=5)
        if same_document(url, current):
            if waiting:
                print("Legal browser: returned to expected document route")
            waiting = False
            return True
        if asynchronous and current == "about:blank":
            return False
        if asynchronous and intermediate_vk_url(url, current):
            if not waiting:
                print("Legal browser: waiting for document route; " + redirect_diagnostic(current))
            waiting = True
            timeout_reason = intermediate_reason(url, current)
            return False
        print("Legal browser redirect: " + redirect_diagnostic(current))
        raise BrowserUnavailable("legal-browser-document-redirect")

    for attempt in range(22 if asynchronous else 4):
        if time.monotonic() >= deadline:
            break
        try:
            if not on_document():
                last = None
                time.sleep(2 if waiting else 1)
                continue
            html = command(port, "GET", session + "/source", timeout=5)
        except BrowserUnavailable as exc:
            if asynchronous and str(exc) == "legal-browser-command-timeout":
                last = None
                time.sleep(1)
                continue
            raise
        if not isinstance(html, str):
            raise BrowserUnavailable("legal-browser-invalid-response")
        try:
            result = extract(html.encode("utf-8"))
        except ValueError as exc:
            reason = getattr(exc, "reason", "invalid")
            if reason not in {"short","structure","identity","service-identity","privacy-identity","oversized","challenge"}:
                reason = "invalid"
            diagnostic = (reason, getattr(exc, "characters", 0), getattr(exc, "block_count", 0))
            if diagnostic != last_diagnostic:
                print(f"Legal browser content: reason={reason}; chars={diagnostic[1]}; blocks={diagnostic[2]}")
                if reason == "short" and not diagnostic[1]:
                    # Structural counts only, never raw page text, attributes or URLs.
                    print(f"Legal browser empty document: size={len(html)}; "
                          f"bodies={html.count('<body')}; frames={html.count('<iframe')}; "
                          f"scripts={html.count('<script')}; main={html.count('<main')}")
                last_diagnostic = diagnostic
            if reason == "challenge":
                raise BrowserUnavailable("legal-browser-challenge") from None
            last = None
        else:
            if not on_document():
                last = None
                time.sleep(2)
                continue
            if not asynchronous or last == result:
                return result
            last = result
        time.sleep(2)
    if waiting:
        print("Legal browser: document route did not return within the polling window")
        if timeout_reason == "legal-browser-challenge":
            raise BrowserUnavailable(timeout_reason)
        raise IntermediateRouteTimeout(timeout_reason)
    raise BrowserUnavailable("legal-browser-document-unverifiable")


def render_with_alternate(url, extract, alternatives, browser=None):
    render_page = browser.render if browser is not None else render
    # Reject an invalid configuration before starting a browser.
    if len(alternatives) > 1 or any(not same_document(url, u) or u == url for u in alternatives):
        raise BrowserUnavailable("legal-browser-invalid-alternate")
    for index, candidate in enumerate([url, *alternatives]):
        try:
            if index:
                print("Legal browser: trying configured same-document official host")
            return render_page(candidate, extract, asynchronous=True)
        except BrowserUnavailable as exc:
            retryable = isinstance(exc, IntermediateRouteTimeout) or str(exc) in {
                "legal-browser-document-unverifiable", "legal-browser-navigation-timeout",
                "legal-browser-command-timeout", "legal-browser-network",
            }
            if index == len(alternatives) or not retryable:
                raise
    raise BrowserUnavailable("legal-browser-document-unverifiable")
