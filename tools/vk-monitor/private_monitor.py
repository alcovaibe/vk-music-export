"""Private production adapter. Only the initial import reads a public ref."""
import hashlib
import hmac
import http.client
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import zipfile

import monitor
import ops_cli as ops
import state_store

BUCKET = "vkme-monitor-private"
LIVE = "live.zip"
FILES = {"state.json", "README.md", "scheduler.json", "status.json", "backups/index.json"}


def s3(command, key, *args, optional=False):
    account = os.environ["VKME_R2_ACCOUNT_ID"]
    if not re.fullmatch("[0-9a-f]{32}", account):
        raise ValueError("account")
    env = dict(os.environ, AWS_DEFAULT_REGION="auto", AWS_PAGER="",
               AWS_REQUEST_CHECKSUM_CALCULATION="when_required",
               AWS_RESPONSE_CHECKSUM_VALIDATION="when_required")
    for name in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"):
        if not env.get(name):
            raise ValueError("credentials")
    result = subprocess.run(
        ["aws", "--endpoint-url", f"https://{account}.r2.cloudflarestorage.com",
         "s3api", command, "--bucket", BUCKET, "--key", key, *args, "--output", "json"],
        capture_output=True, timeout=100, env=env)
    if result.returncode:
        if optional and b"(NoSuchKey)" in result.stderr:
            return None
        raise RuntimeError("R2 request failed")
    return json.loads(result.stdout)["ETag"]


def put(key, path, etag=None):
    condition = [] if etag is None else (["--if-match", etag] if etag else ["--if-none-match", "*"])
    return s3("put-object", key, "--body", str(path), *condition)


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
    etag = s3("get-object", LIVE, str(path), optional=True)
    if etag is None:
        # Never roll back to the public branch after a completed cutover.
        if s3("get-object", "scheduler.json", str(root / "marker"), optional=True) is not None:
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
    if s3("get-object", LIVE, str(copy)) != version or tree_from_zip(copy) != tree:
        raise ValueError("R2 verification failed")
    scheduler = root / "scheduler.json"
    scheduler.write_bytes(ops.git("show", tree + ":scheduler.json"))
    put("scheduler.json", scheduler)


def telegram(method, **params):
    token = os.environ["VKME_TELEGRAM_TOKEN"]
    if not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", token):
        raise ValueError("invalid bot token")
    connection = http.client.HTTPSConnection("api.telegram.org", timeout=15)
    try:
        connection.request("POST", f"/bot{token}/{method}", json.dumps(params),
                           {"Content-Type": "application/json"})
        response = connection.getresponse()
        if response.status != 200:
            raise RuntimeError("Telegram request failed")
        body = json.load(response)
        if body.get("ok") is not True:
            raise RuntimeError("Telegram rejected request")
        return body["result"]
    finally:
        connection.close()


def match_chat(updates, code, now):
    if not re.fullmatch(r"[0-9]{10,32}", code):
        raise ValueError("binding code required")
    matches = set()
    for update in updates:
        msg = update.get("message", {})
        chat = msg.get("chat", {})
        if (chat.get("type") == "private" and chat.get("id", 0) > 0
                and chat["id"] == msg.get("from", {}).get("id")
                and 0 <= now - msg.get("date", 0) <= 86400
                and hmac.compare_digest(msg.get("text", "").strip().encode(), b"/bind " + code.encode())):
            matches.add(chat["id"])
    if len(matches) != 1:
        raise ValueError("send the private /bind command again")
    return matches.pop()


def send(chat, text):
    telegram("sendMessage", chat_id=chat, text=text,
             link_preview_options={"is_disabled": True})


def recipient(root):
    if telegram("getMe")["username"].lower() != "vkme_monitor_bot":
        raise ValueError("unexpected bot")
    path = root / "telegram.json"
    tag = s3("get-object", path.name, str(path), optional=True)
    if tag is None:
        chat = match_chat(telegram("getUpdates", limit=100, timeout=0),
                          os.environ.get("VKME_TELEGRAM_BIND", ""), int(time.time()))
        path.write_text(json.dumps({"chat": chat, "confirmed": False}))
        tag = put(path.name, path, "")
    data = json.loads(path.read_text())
    chat = data["chat"]
    if type(chat) is not int or chat <= 0:
        raise ValueError("invalid recipient")
    if not data["confirmed"]:
        send(chat, "VK Music Export · Этот чат привязан к мониторингу.")
        path.write_text(json.dumps({"chat": chat, "confirmed": True}))
        put(path.name, path, tag)
    return chat


def notify(chat, events):
    rows = [f'{e["source"]} · {e["kind"]}\n{e["detail"][:1200]}' for e in events]
    # One acknowledgement per batch. Bound even non-BMP characters.
    text = "VK Music Export\n" + "\n\n".join(rows)
    if len(text.encode("utf-16-le")) > 8000:
        text = f"VK Music Export · {len(events)} событий\n" + "\n".join(
            f'{e["source"][:32]} · {e["kind"][:14]}' for e in events)
    send(chat, text)


def alert(root, chat, level, reason):
    path = root / "watchdog.json"
    tag = s3("get-object", path.name, str(path), optional=True)
    previous = json.loads(path.read_text()) if tag else {"level": "healthy"}
    current = {"level": level, "digest": hashlib.sha256(reason.encode()).hexdigest()}
    if previous == current or previous["level"] == level == "healthy":
        return
    send(chat, f"VK Monitor · {level}\n{reason[:1900]}")
    path.write_text(json.dumps(current))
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
        chat = recipient(root)
        if not monitor.deliver(state, lambda events: notify(chat, events)):
            raise SystemExit(1)
    elif action == "watchdog":
        chat = recipient(root)
        failed = os.environ["LOAD_OUTCOME"] != "success"
        parent = "" if failed else (root / "vk-monitor-parent").read_text()
        level = ops.watchdog(state, "", parent=parent, load_failed=failed,
                             sender=lambda level, reason: alert(root, chat, level, reason))
        if level == "critical":
            raise SystemExit(1)
    else:
        raise ValueError("unknown action")


if __name__ == "__main__":
    try:
        run(sys.argv[1])
    except Exception as error:
        # Never print remote payloads, private URLs or request exceptions.
        sys.exit(f"Private monitor {sys.argv[1]} failed ({type(error).__name__})")
