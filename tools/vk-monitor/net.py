"""Bounded retries for public GET requests. No credentials or response logging."""
import random
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.error import HTTPError, URLError
from http.client import HTTPException

TRANSIENT = {408, 425, 429, 500, 502, 503, 504}
MAX_WAIT = 10
REQUESTS = 0
RETRIES = 0
RETRY_AT = 0


def github_rate_limit(exc):
    if not isinstance(exc, HTTPError) or exc.code not in {403, 429} or not exc.headers:
        return False
    from urllib.parse import urlsplit
    if urlsplit(exc.url).netloc != "api.github.com":
        return False
    return exc.headers.get("X-RateLimit-Remaining") == "0" or bool(exc.headers.get("Retry-After")) or exc.code == 429


def github_cooldown(exc):
    if not github_rate_limit(exc):
        return 0
    now = int(time.time())
    until = now + 60
    if exc.headers.get("X-RateLimit-Remaining") == "0":
        try:
            until = max(until, int(exc.headers.get("X-RateLimit-Reset", "0")) + 1)
        except (ValueError, TypeError):
            pass
    raw = exc.headers.get("Retry-After")
    if raw:
        try:
            until = max(until, now + int(raw))
        except (ValueError, TypeError):
            try:
                until = max(until, int(parsedate_to_datetime(raw).timestamp()))
            except (ValueError, TypeError, OverflowError, AttributeError):
                pass
    return min(until, 2**53-1)


def cooldown(exc):
    if github_rate_limit(exc):
        return github_cooldown(exc)
    if not isinstance(exc, HTTPError) or exc.code not in {429, 503}:
        return 0
    raw = exc.headers.get("Retry-After") if exc.headers else None
    if not raw:
        return 0
    try:
        until = time.time() + max(0, int(raw))
    except ValueError:
        try:
            until = parsedate_to_datetime(raw).timestamp()
        except (ValueError, TypeError, OverflowError, AttributeError):
            return 0
    return max(0, min(int(until), 2**53-1))


def retry_delay(exc, attempt):
    if isinstance(exc, HTTPError):
        if github_rate_limit(exc):
            return None  # Respect GitHub rate-limit reset without spinning.
        if exc.code not in TRANSIENT:
            return None
        raw = exc.headers.get("Retry-After") if exc.headers else None
        if raw:
            try:
                delay = float(int(raw))
            except ValueError:
                try:
                    delay = (parsedate_to_datetime(raw) - datetime.now(timezone.utc)).total_seconds()
                except (ValueError, TypeError, OverflowError):
                    delay = 0
            if delay > MAX_WAIT:
                return None  # Do not retry sooner than the server permits.
            return max(0, delay)
    elif not isinstance(exc, (URLError, OSError, HTTPException, TimeoutError)):
        return None
    return min(MAX_WAIT, 2 ** attempt + random.random())


def read(opener, request, limit, reachability=False):
    global REQUESTS, RETRIES, RETRY_AT
    for attempt in range(2):
        REQUESTS += 1
        try:
            with opener.open(request, timeout=15) as response:
                if reachability:
                    return response.url, None
                return response.url, response.read(limit + 1)
        except (HTTPError, URLError, OSError, HTTPException, TimeoutError) as exc:
            delay = retry_delay(exc, attempt) if request.get_method() == "GET" and attempt == 0 else None
            if delay is None:
                RETRY_AT = max(RETRY_AT, cooldown(exc))
                raise
            RETRIES += 1
            time.sleep(delay)
