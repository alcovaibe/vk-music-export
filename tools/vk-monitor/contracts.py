"""Public observations, never a successful authenticated contract test."""
import hashlib
import json
import re
from pathlib import Path

ROOT = Path(__file__).parent
KEY = re.compile(r"[a-zA-Z0-9_./-]{1,250}\Z")
METHOD = re.compile(r"(?:audio|catalog|auth|users|friends|execute)\.[A-Za-z][A-Za-z0-9]*\Z")
DENIAL_CODES = {3, 5, 7, 8, 15, 27, 28, 100}


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=True,
                                     separators=(",", ":")).encode()).hexdigest()


def registry():
    return json.loads((ROOT / "api_methods.json").read_text())


def strip_prose(value):
    if isinstance(value, dict):
        return {k: strip_prose(v) for k, v in value.items()
                if k not in {"description", "title", "examples", "example", "comment", "$comment"}}
    if isinstance(value, list):
        return [strip_prose(v) for v in value]
    return value


def normalize(kind, data, source):
    if kind == "api_read":
        error = data["error"]
        code = error["error_code"]
        if type(code) is not int or code not in DENIAL_CODES:
            raise ValueError("unrecognized public denial")
        fields = sorted(error)
        if len(fields) > 64 or not all(KEY.fullmatch(k) for k in fields):
            raise ValueError("invalid error fields")
        return {"error_code": code, "error_fields": fields}
    if kind == "contract_schema":
        methods = data["methods"]
        if not isinstance(methods, list) or not methods:
            raise ValueError("invalid schema")
        namespace = source["namespace"]
        tracked = {r["method"] for r in registry() if r["method"].startswith(namespace + ".")}
        result = {"coverage": fingerprint(sorted(tracked))}
        seen = set()
        for item in methods:
            name = item["name"]
            if not isinstance(name, str) or not name.startswith(namespace + ".") or name in seen:
                raise ValueError("invalid method identity")
            seen.add(name)
            if name not in tracked:
                continue
            result["method/" + name] = fingerprint(strip_prose({
                k: v for k, v in item.items() if k not in {"parameters", "responses", "errors"}
            }))
            params = item.get("parameters", [])
            for param in params:
                key = param["name"]
                if not KEY.fullmatch(key) or "param/" + name + "/" + key in result:
                    raise ValueError("invalid parameter")
                result["param/" + name + "/" + key] = fingerprint(strip_prose(param))
            for field in ("responses", "errors"):
                result[field + "/" + name] = fingerprint(strip_prose(item.get(field)))
        return result
    if kind == "sdk_tree":
        if data.get("truncated") or not isinstance(data["tree"], list):
            raise ValueError("incomplete SDK tree")
        result = {}
        for entry in data["tree"]:
            path = entry["path"]
            if entry["type"] != "blob" or not KEY.fullmatch(path):
                continue
            low = path.lower()
            root_doc = "/" not in path and low in {"readme.md", "changelog.md", "package.json", "build.gradle.kts", "gradle.properties"}
            relevant = ("/src/main/" in "/" + low or low.startswith("src/")) and bool(
                re.search(r"auth|oauth|token|qr|config|session|network|api", low))
            if root_doc or relevant:
                sha = entry["sha"]
                if not re.fullmatch(r"[a-f0-9]{40}", sha):
                    raise ValueError("invalid blob hash")
                result[path] = sha
        if not result:
            raise ValueError("empty SDK tree")
        return result
    if kind == "sdk_releases":
        if not isinstance(data, list):
            raise ValueError("invalid releases")
        result = {"window": fingerprint("latest-20")}
        for item in data:
            ident = item["id"]
            if type(ident) is not int or ident <= 0 or "release/" + str(ident) in result:
                raise ValueError("invalid release id")
            result["release/" + str(ident)] = fingerprint({
                k: item.get(k) for k in ("tag_name", "name", "body", "prerelease", "draft", "published_at")
            })
        return result
    raise ValueError("unknown contract source")


def classify(source, old, new):
    kind = source["kind"]
    if kind == "api_read" or kind == "api":
        return ("PUBLIC_API_SIGNAL_CHANGED\n"
                f"Denial code: {old.get('error_code')} -> {new.get('error_code')}\n"
                "Unauthenticated only; not proof of authenticated functionality.")
    if kind == "contract_schema":
        added, removed = new.keys() - old.keys(), old.keys() - new.keys()
        changed = {k for k in old.keys() & new.keys() if old[k] != new[k]}
        categories = []
        if any(k.startswith("method/") for k in added):
            categories.append("API_ADDED")
        if any(k.startswith("method/") for k in removed):
            categories.append("API_REMOVED")
        if any(k != "coverage" for k in added | removed | changed):
            categories.append("API_CONTRACT_CHANGED")
        if not categories:
            categories.append("SCHEMA_COVERAGE_CHANGED")
        lines = categories + [
            "Added: " + ", ".join(sorted(added)[:20]),
            "Removed: " + ", ".join(sorted(removed)[:20]),
            "Changed: " + ", ".join(sorted(changed)[:20]),
        ]
        methods = {k.split("/")[1] for k in added | removed | changed if "/" in k}
        for entry in registry():
            if entry["method"] in methods:
                lines.append(entry["method"] + ": " + entry["feature"] + " (" + ", ".join(entry["files"]) + ")")
        return "\n".join(lines)
    if kind in {"sdk_tree", "sdk_releases", "tags"}:
        return ("SDK_SOURCE_CHANGED" if kind == "sdk_tree" else "SDK_RELEASE_SIGNAL_CHANGED") + "\nIndirect upstream signal; review compatibility manually."
    return ""
