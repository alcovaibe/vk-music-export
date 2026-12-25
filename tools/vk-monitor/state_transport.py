"""Private production adapter. Only the initial import reads a public ref."""
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import sys
import tempfile
from urllib.parse import urlsplit, quote
import zipfile

import monitor
import ops_cli as ops
import state_store

HOST = "vkme-monitor-gateway.ivanzavalov391.workers.dev"
LIVE = "live.zip"
FILES = {"state.json", "README.md", "scheduler.json", "status.json", "backups/index.json"}


def identity():
    url = urlsplit(os.environ["ACTIONS_ID_TOKEN_REQUEST_URL"])
    if url.scheme != "https" or not url.hostname.endswith(".actions.githubusercontent.com"):
        raise ValueError("unexpected identity issuer")
    conn = http.client.HTTPSConnection(url.hostname, timeout=15)
    try:
        path = url.path + "?" + url.query + "&audience=" + quote("https://" + HOST, safe="")
        conn.request("GET", path, headers={"Authorization": "Bearer " + os.environ["ACTIONS_ID_TOKEN_REQUEST_TOKEN"]})
        res = conn.getresponse()
        if res.status != 200:
            raise RuntimeError("identity unavailable")
        return json.load(res)["value"]
    finally:
        conn.close()


def exchange(method, key, body=None, etag=None, optional=False):
    headers = {"Authorization": "Bearer " + identity(), "Content-Type": "application/octet-stream"}
    if etag is not None:
        if etag:
            headers["If-Match"] = etag
        else:
            headers["If-None-Match"] = "*"
    conn = http.client.HTTPSConnection(HOST, timeout=60)
    try:
        conn.request(method, "/" + key, body, headers)
        res = conn.getresponse()
        if optional and res.status == 404:
            return None, None
        if key == "events" and res.status == 204:
            return None, None
        tag = res.getheader("ETag")
        if res.status != 200 or not tag:
            raise RuntimeError(f"Storage request failed: HTTP {res.status}")
        data = res.read(96*1024*1024+1)
        if len(data) > 96*1024*1024:
            raise ValueError("oversized response")
        return tag, data
    finally:
        conn.close()


def get(key, path, optional=False):
    tag, data = exchange("GET", key, optional=optional)
    if tag:
        path.write_bytes(data)
    return tag


def put(key, path, etag=None):
    return exchange("PUT", key, path.read_bytes(), etag)[0]


def tree_from_zip(path):
    # Rebuild an isolated temporary index without extracting paths to disk.
    with zipfile.ZipFile(path) as archive, tempfile.TemporaryDirectory() as tmp:
        names = archive.namelist()
        if not FILES.issubset(names) or len(names) != len(set(names)) or len(names) > 59:
            raise ValueError("invalid archive")
        rows = []
        for info in archive.infolist():
            name = info.filename
            if name not in FILES and not re.fullmatch(r"backups/\d{4}-\d{2}-\d{2}\.json\.gz", name):
                raise ValueError("unexpected path")
            if info.file_size > 32 * 1024 * 1024:
                raise ValueError("oversized member")
            oid = ops.git("hash-object", "-w", "--stdin", data=archive.read(info)).decode().strip()
            rows.append(f"100644 {oid}\t{name}\n")
        env = dict(os.environ, GIT_INDEX_FILE=tmp + "/index")
        ops.git("update-index", "--index-info", data="".join(rows).encode(), env=env)
        return ops.git("write-tree", env=env).decode().strip()


def pack(tree, path):
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for name in ops.git("ls-tree", "-r", "--name-only", tree).decode().splitlines():
            archive.writestr(name, ops.git("show", tree + ":" + name))
    if tree_from_zip(path) != tree:
        raise ValueError("archive verification failed")


def load(root, state):
    path = root / LIVE
    etag = get(LIVE, path, optional=True)
    if etag is None:
        # Never roll back to the public branch after a completed cutover.
        if get("scheduler.json", root / "marker", optional=True) is not None:
            raise ValueError("missing private state")
        ops.git("fetch", "--depth=1", "--no-tags", "origin", "refs/heads/vk-monitor-state")
        parent = ops.git("rev-parse", "FETCH_HEAD^{tree}").decode().strip()
        pack(parent, path)
    else:
        parent = tree_from_zip(path)
    state.write_bytes(ops.git("show", parent + ":state.json"))
    state_store.load(state, monitor.load_config())
    for day, meta in ops.read_manifest(parent).items():
        ops.backup_bytes(parent, day, meta["sha256"])
    (root / "vk-monitor-parent").write_text(parent)
    (root / "etag").write_text(etag or "")


def save(root, state, final):
    parent = root / "vk-monitor-parent"
    etag = root / "etag"
    tree = ops.build_tree(state, parent.read_text(), final)
    path = root / LIVE
    pack(tree, path)
    version = put(LIVE, path, etag.read_text())
    etag.write_text(version)
    parent.write_text(tree)
    # Verify the durable queue before any notification.
    copy = root / "verify.zip"
    if get(LIVE, copy) != version or tree_from_zip(copy) != tree:
        raise ValueError("R2 verification failed")
    scheduler = root / "scheduler.json"
    scheduler.write_bytes(ops.git("show", tree + ":scheduler.json"))
    publish_report(root, tree)
    put("scheduler.json", scheduler)


def publish_report(root, tree):
    report = json.loads(ops.git("show", tree + ":status.json"))
    view = {k: report[k] for k in ("heartbeat", "last_scheduled", "total", "summary",
                                  "pending", "periods", "queues")}
    # The incident stores its opening reason. Surface the latest observation
    # to the bot, including a recovery still awaiting a second matching read.
    view["issues"] = [{"id": row["id"], "reason": (row["failure"] or row["status"])[:80]}
                      for row in report["sources"] if row["incident"]]
    path = root / "report.json"
    path.write_text(json.dumps(view, ensure_ascii=False))
    put(path.name, path)


def emit(identifier, text):
    payload = {"id": hashlib.sha256(identifier.encode()).hexdigest(), "text": text}
    exchange("PUT", "events", json.dumps(payload, ensure_ascii=False).encode())


def notify(events):
    # One durable handoff per batch. A retry of the same batch uses the same ID.
    title = f"VK Music Export · {len(events)}"
    rows = [f'{e["source"]} · {e["kind"]}\n{e["detail"][:1200]}' for e in events]
    text = title + "\n" + "\n\n".join(rows)
    if len(text.encode("utf-16-le")) > 7800:
        text = title + "\n" + "\n".join(f'{e["source"][:68]} · {e["kind"][:14]}' for e in events)
    emit(",".join(e["id"] for e in events), text)


def alert(root, level, reason):
    path = root / "watchdog.json"
    tag = get(path.name, path, optional=True)
    previous = json.loads(path.read_text()) if tag else {"level": "healthy"}
    digest = hashlib.sha256(reason.encode()).hexdigest()
    if previous["level"] == level and (level == "healthy" or previous.get("digest") == digest):
        return
    seq = previous.get("sequence", 0) + 1
    emit(f"watchdog-{seq}-{level}-{digest}", f"VK Monitor · {level}\n{reason[:1800]}")
    path.write_text(json.dumps({"level":level, "digest":digest, "sequence":seq}))
    put(path.name, path, tag or "")


def run(action):
    root = Path(os.environ["RUNNER_TEMP"])
    state = root / "vk-monitor-state.json"
    if action == "load":
        load(root, state)
    elif action == "diagnostics":
        put("diagnostics.json", root / "diagnostics.json")
    elif action == "save":
        save(root, state, sys.argv[2:] == ["final"])
    elif action == "deliver":
        if not monitor.deliver(state, notify):
            raise SystemExit(1)
    elif action == "watchdog":
        failed = os.environ["LOAD_OUTCOME"] != "success"
        parent = "" if failed else (root / "vk-monitor-parent").read_text()
        level = ops.watchdog(state, "", parent=parent, load_failed=failed,
                             sender=lambda level, reason: alert(root, level, reason))
        if level == "critical":
            raise SystemExit(1)
    else:
        raise ValueError("unknown action")


if __name__ == "__main__":
    try:
        run(sys.argv[1])
    except Exception as error:
        # Never print remote payloads, private URLs or request exceptions.
        if isinstance(error, RuntimeError) and re.fullmatch(r"Storage request failed: HTTP [0-9]{3}", str(error)):
            sys.exit(str(error))
        sys.exit(f"Private monitor {sys.argv[1]} failed ({type(error).__name__})")
