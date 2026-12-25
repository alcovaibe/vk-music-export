"""Versioned, bounded public monitor state; never discard an invalid state silently."""
import json
import os
import re
import tempfile
import store_metadata
import operations
import legal_documents

VERSION = 1
MAX_BYTES = 8 * 1024 * 1024
MAX_PENDING = 1000
SAFE_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,79}\Z")
SAFE_HASH = re.compile(r"[a-f0-9]{64}\Z")
SAFE_REASON = re.compile(r"[a-z0-9-]{1,100}\Z")
SAFE_KEY = re.compile(r"[a-zA-Z0-9_./-]{1,250}\Z")
SAFE_VERSION = re.compile(r"[0-9][0-9A-Za-z._+-]{0,63}\Z")


def invalid():
    raise ValueError("Invalid or unsupported monitor state; restore a trusted state commit")


def integer(v):
    return type(v) is int and 0 <= v < 2**53


def snapshot(v, kind):
    if not isinstance(v, dict) or not v or len(v) > 20000:
        invalid()
    if kind in {"store", "store_catalog"}:
        if not store_metadata.valid_snapshot(v, catalog=kind == "store_catalog"):
            invalid()
    elif kind == "reachability":
        if v != {"edge": "reachable"}:
            invalid()
    elif kind == "legal":
        # Allow legacy API-rules page fingerprints for migration; never treat them as verified legal text.
        if set(v) == {"text_sha256"} and isinstance(v["text_sha256"],str) and SAFE_HASH.fullmatch(v["text_sha256"]):
            return
        if not legal_documents.valid(v):
            invalid()
    elif kind == "html":
        if set(v) != {"text_sha256"} or not isinstance(v["text_sha256"], str) or not SAFE_HASH.fullmatch(v["text_sha256"]):
            invalid()
    elif kind in {"api", "api_read"}:
        if (set(v) != {"error_code", "error_fields"} or type(v["error_code"]) is not int
                or v["error_code"] not in ({5, 15} if kind == "api" else {3, 5, 7, 8, 15, 27, 28, 100}) or not isinstance(v["error_fields"], list)
                or len(v["error_fields"]) > 64 or not all(isinstance(k, str) and SAFE_KEY.fullmatch(k) for k in v["error_fields"])):
            invalid()
    elif kind in {"contract_schema", "sdk_releases"}:
        if not all(isinstance(k, str) and SAFE_KEY.fullmatch(k) and isinstance(x, str)
                   and SAFE_HASH.fullmatch(x) for k, x in v.items()):
            invalid()
    elif kind in {"schema", "tags", "sdk_tree"}:
        if not all(isinstance(k, str) and SAFE_KEY.fullmatch(k) and isinstance(x, str)
                   and re.fullmatch(r"[a-f0-9]{40}", x) for k, x in v.items()):
            invalid()
    else:
        invalid()


def validate(state, sources):
    config = {s["id"]: s for s in sources}
    kinds = {name: s["kind"] for name, s in config.items()}
    if not isinstance(state, dict) or not {"version", "sources", "pending"} <= set(state) <= {"version", "sources", "pending", "ops"} or type(state["version"]) is not int or state["version"] != VERSION:
        invalid()
    records, pending = state["sources"], state["pending"]
    if not isinstance(records, dict) or not isinstance(pending, list) or len(pending) > MAX_PENDING:
        invalid()
    for name, record in records.items():
        if name not in kinds or not isinstance(record, dict):
            invalid()
        if set(record) - {"checked_at", "last_success", "baseline", "candidate", "failure", "failure_count", "incident", "sequence", "retry_at", "stable_since"}:
            invalid()
        for key in ("checked_at", "last_success", "failure_count", "sequence", "retry_at", "stable_since"):
            if key in record and not integer(record[key]):
                invalid()
        for key in ("failure", "incident"):
            if key in record and (not isinstance(record[key], str) or not SAFE_REASON.fullmatch(record[key])):
                invalid()
        for key in ("baseline", "candidate"):
            if key in record:
                snapshot(record[key], kinds[name])
                if kinds[name] == "store_catalog" and "appgallery" in record[key]:
                    source = config[name]
                    if (source.get("store") != "appgallery" or source.get("scope") != "experimental-zone"
                            or record[key]["appgallery"]["country_echo"] not in ("", source.get("region"))):
                        invalid()
    if "ops" in state and not operations.valid(state["ops"], kinds):
        invalid()
    seen = set()
    for event in pending:
        if not isinstance(event, dict) or set(event) != {"id", "source", "kind", "detail", "observed_at"}:
            invalid()
        name, ident = event["source"], event["id"]
        if (not isinstance(name, str) or name not in records or not isinstance(ident, str)
                or not SAFE_HASH.fullmatch(ident) or ident in seen
                or event["kind"] not in ("change", "availability", "recovery")
                or not isinstance(event["detail"], str) or len(event["detail"]) > 12000
                or not integer(event["observed_at"])):
            invalid()
        seen.add(ident)
    return state


def load(path, sources):
    if not path.exists():
        return {"version": VERSION, "sources": {}, "pending": []}
    if path.stat().st_size > MAX_BYTES:
        invalid()
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, UnicodeError, RecursionError):
        invalid()
    # Legacy flat source records are migrated without discarding baselines.
    if isinstance(state, dict) and "version" not in state:
        state = {"version": VERSION, "sources": state, "pending": []}
    return validate(state, sources)


def save(path, state, sources):
    validate(state, sources)
    body = json.dumps(state, sort_keys=True, indent=2, ensure_ascii=True) + "\n"
    if len(body.encode()) > MAX_BYTES:
        invalid()
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as handle:
        temp = handle.name
        try:
            handle.write(body)
            handle.flush()
            os.fsync(handle.fileno())
        except BaseException:
            os.unlink(temp)
            raise
    try:
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)
