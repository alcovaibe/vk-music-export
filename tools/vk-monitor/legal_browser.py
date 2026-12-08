"""Render an ordinary public legal page with the runner's installed browser."""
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
from urllib.parse import urlsplit

LIMIT = 8 * 1024 * 1024
HOST_GROUPS = (
    {"vk.com", "vk.ru", "m.vk.com", "m.vk.ru"},
    {"id.vk.com", "id.vk.ru"},
    {"dev.vk.com", "dev.vk.ru"},
)


class BrowserUnavailable(Exception):
    pass


def same_document(expected, actual):
    try:
        a, b = urlsplit(expected), urlsplit(actual)
        return (a.scheme == b.scheme == "https"
                and a.username is None and b.username is None
                and a.password is None and b.password is None
                and any(a.netloc in g and b.netloc in g for g in HOST_GROUPS)
                and a.path.rstrip("/") == b.path.rstrip("/")
                and a.query == b.query)
    except (ValueError, TypeError, AttributeError):
        return False


def command(port, method, path, data=None, timeout=8):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        conn.request(method, path, body=None if data is None else json.dumps(data).encode(),
                     headers={"Content-Type": "application/json; charset=utf-8"})
        response = conn.getresponse()
        raw = response.read(LIMIT + 1)
        if len(raw) > LIMIT:
            raise BrowserUnavailable("legal-browser-response-too-large")
        if response.status >= 400:
            raise BrowserUnavailable("legal-browser-command-failed")
        result = json.loads(raw)
        if not isinstance(result, dict) or "value" not in result:
            raise BrowserUnavailable("legal-browser-invalid-response")
        return result["value"]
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


def render(url, extract):
    if not same_document(url, url):
        raise BrowserUnavailable("legal-browser-invalid-url")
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
            result = command(port, "POST", "/session", {"capabilities": {"alwaysMatch": {
                "browserName": "chrome", "pageLoadStrategy": "eager",
                "acceptInsecureCerts": False,
                "goog:chromeOptions": {"args": ["--headless=new", "--disable-dev-shm-usage",
                    "--no-first-run", "--no-default-browser-check",
                    "--lang=ru-RU", "--user-data-dir=" + str(Path(temp) / "profile")]}
            }}}, timeout=20)
            sid = result.get("sessionId") if isinstance(result, dict) else None
            if not isinstance(sid, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", sid):
                raise BrowserUnavailable("legal-browser-invalid-session")
            session = "/session/" + sid
            command(port, "POST", session + "/timeouts", {"pageLoad": 20000, "script": 5000})
            command(port, "POST", session + "/url", {"url": url}, timeout=25)
            for attempt in range(4):
                final = command(port, "GET", session + "/url")
                if not same_document(url, final):
                    raise BrowserUnavailable("legal-browser-document-redirect")
                html = command(port, "GET", session + "/source")
                if not isinstance(html, str):
                    raise BrowserUnavailable("legal-browser-invalid-response")
                try:
                    return extract(html.encode("utf-8"))
                except ValueError as exc:
                    if getattr(exc, "reason", "") == "challenge":
                        raise BrowserUnavailable("legal-browser-challenge") from None
                    if attempt == 3:
                        raise BrowserUnavailable("legal-browser-document-unverifiable") from None
                    time.sleep(2)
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
