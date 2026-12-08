"""Verified, self-contained Git snapshots; prune only after confirmed Drive upload."""
import base64
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import zipfile

REPOSITORY = "alcovaibe/vk-music-export"
KEEP = 5
TRIGGER_REFS = ("refs/heads/main", "refs/heads/download-count")
STATE = "backup-state.json"
NAME = re.compile(r"vk-music-export_(\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2})_MSK(?:_[0-9]+_[0-9]+)?\.zip\Z")


class BackupError(Exception):
    pass


def command(args, *, cwd=None, env=None, missing=False):
    result = subprocess.run(args, cwd=cwd, env=env, capture_output=True, text=True)
    if missing and result.returncode in (3, 4):
        return None
    if result.returncode:
        # Git/rclone may include remote credentials or provider replies in stderr.
        raise BackupError(f"{Path(args[0]).name} operation failed (exit {result.returncode})")
    return result.stdout


def digest(path, algorithm="sha256"):
    value = hashlib.new(algorithm)
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            value.update(block)
    return value.hexdigest()


def git(repo, *args, env=None):
    return command(["git", *args], cwd=repo, env=env)


def refs(repo):
    return git(repo, "for-each-ref", "--format=%(objectname) %(refname)")


def fingerprint(repo):
    # PR merge refs are transient GitHub implementation details, not source changes.
    text = git(repo, "for-each-ref", "--format=%(objectname) %(refname)", "refs/heads", "refs/tags")
    if not text.strip():
        raise BackupError("Source has no branches or tags; refusing an empty backup")
    return hashlib.sha256(text.encode()).hexdigest()


def trigger_fingerprint(repo):
    """Deduplicate by the two monitored branch heads, not transient feature refs."""
    heads = []
    for ref in TRIGGER_REFS:
        sha = git(repo, "rev-parse", "--verify", ref).strip()
        if not re.fullmatch(r"[0-9a-f]{40}", sha):
            raise BackupError("Invalid monitored branch head")
        heads.append(f"{sha} {ref}\n")
    return hashlib.sha256("".join(heads).encode()).hexdigest()


def package_repository(repo, output, name, now=None, *, trigger_stamp=None):
    if not NAME.fullmatch(name):
        raise BackupError("Invalid backup name")
    now = now or datetime.now(timezone.utc)
    git(repo, "fsck", "--full")
    if git(repo, "lfs", "ls-files", "--all").strip():
        raise BackupError("Git LFS objects require a separate payload; existing backups were preserved")
    package = output / "package"
    package.mkdir()
    bundle = package / "repository.bundle"
    git(repo, "bundle", "create", str(bundle), "--all")
    git(repo, "bundle", "verify", str(bundle))
    saved_refs = refs(repo)
    restored = output / "restore-check.git"
    command(["git", "clone", "--mirror", str(bundle), str(restored)])
    git(restored, "fsck", "--full")
    if saved_refs != refs(restored):
        raise BackupError("Restored Git refs differ from the source")
    stamp = fingerprint(repo)
    manifest = {
        "schema": 1, "repository": REPOSITORY, "captured_at_utc": now.isoformat(),
        "source_refs_sha256": stamp,
        "default_head": git(repo, "symbolic-ref", "HEAD").strip(),
        "refs": len(saved_refs.splitlines()),
        "branches": len(git(repo, "for-each-ref", "--format=%(refname)", "refs/heads").splitlines()),
        "tags": len(git(repo, "for-each-ref", "--format=%(refname)", "refs/tags").splitlines()),
        "commits": int(git(repo, "rev-list", "--all", "--count")),
        "verification": {"source_fsck": True, "bundle_verify": True, "restore_fsck": True, "refs_match": True},
        "excludes": ["GitHub release binaries", "Issues and PR discussions", "Actions artifacts and logs",
                     "Repository settings and secrets", "Separate wiki and submodule repositories"],
    }
    if trigger_stamp is not None:
        if trigger_stamp != trigger_fingerprint(repo):
            raise BackupError("Monitored branch heads changed during packaging")
        manifest["trigger_refs_sha256"] = trigger_stamp
        manifest["trigger_refs"] = list(TRIGGER_REFS)
    (package / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (package / "refs.txt").write_text(saved_refs, encoding="utf-8")
    (package / "RESTORE.txt").write_text(
        "Extract the archive. Git is required.\n"
        "git clone --mirror repository.bundle restored.git\n"
        "git -C restored.git fsck --full\n"
        "git clone restored.git working-copy\n\n"
        "The bundle is self-contained. See manifest.json for scope and validation.\n",
        encoding="utf-8",
    )
    checksums = "".join(digest(p) + "  " + p.name + "\n" for p in sorted(package.iterdir()))
    (package / "SHA256SUMS.txt").write_text(checksums, encoding="utf-8")
    archive = output / name
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as target:
        for path in sorted(package.iterdir()):
            target.write(path, path.name)
    with zipfile.ZipFile(archive) as check:
        if check.testzip() is not None:
            raise BackupError("Archive integrity check failed")
    return archive, stamp


def managed_files(rows):
    result = []
    names = set()
    for row in rows:
        name = row.get("Name", "")
        if not isinstance(name, str) or not NAME.fullmatch(name) or row.get("IsDir"):
            continue
        if row.get("Path") != name or name in names:
            raise BackupError("Ambiguous backup path; no files were removed")
        try:
            created = datetime.strptime(NAME.fullmatch(name)[1], "%Y-%m-%d_%H-%M-%S")
        except ValueError as exc:
            raise BackupError("Invalid backup timestamp; no files were removed") from exc
        names.add(name)
        result.append((created, name, row))
    return sorted(result, key=lambda item: (item[0], item[1]), reverse=True)


def matches(row, expected):
    hashes = {key.lower(): value for key, value in row.get("Hashes", {}).items()}
    return row.get("Size") == expected["size"] and hashes.get("md5") == expected["md5"]


def prune(remote, verified_name):
    rows = managed_files(remote.list())
    if verified_name not in {row[1] for row in rows}:
        raise BackupError("Verified backup disappeared; no files were removed")
    # The just-verified upload is protected even if a runner clock was skewed.
    retained = {verified_name}
    for _, name, _ in rows:
        if len(retained) < KEEP:
            retained.add(name)
    for _, name, _ in rows:
        if name not in retained:
            remote.remove(name)
    remaining = managed_files(remote.list())
    if len(remaining) > KEEP or verified_name not in {row[1] for row in remaining}:
        raise BackupError("Retention could not be verified; inspect the backup folder")


def publish(remote, archive, stamp, *, trigger_stamp=None):
    expected = {"size": archive.stat().st_size, "md5": digest(archive, "md5")}
    remote.upload(archive)
    rows = managed_files(remote.list())
    uploaded = next((row for _, name, row in rows if name == archive.name), None)
    if uploaded is None or not matches(uploaded, expected):
        raise BackupError("Drive upload size/hash verification failed; old backups were preserved")
    state = {"schema": 1, "repository": REPOSITORY, "source_refs_sha256": stamp,
             "name": archive.name, **expected, "sha256": digest(archive)}
    if trigger_stamp is not None:
        state["trigger_refs_sha256"] = trigger_stamp
    remote.write_state(state)
    prune(remote, archive.name)
    return state


def already_saved(remote, stamp, *, trigger_stamp=None):
    state = remote.read_state()
    if not isinstance(state, dict) or state.get("schema") != 1 or state.get("repository") != REPOSITORY:
        return False
    # Existing state without the new trigger digest causes a single fresh
    # verified backup, then only main/download-count head changes matter.
    if trigger_stamp is None:
        same = state.get("source_refs_sha256") == stamp
    else:
        same = state.get("trigger_refs_sha256") == trigger_stamp
    if not same or not NAME.fullmatch(str(state.get("name", ""))):
        return False
    if not isinstance(state.get("size"), int) or state["size"] <= 0 or not re.fullmatch(r"[0-9a-f]{32}", str(state.get("md5", ""))):
        return False
    found = next((row for _, name, row in managed_files(remote.list()) if name == state["name"]), None)
    if found is None or not matches(found, state):
        return False
    prune(remote, state["name"])
    return True


class Drive:
    def __init__(self, config, folder):
        if not re.fullmatch(r"[A-Za-z0-9_-]{10,200}", folder):
            raise BackupError("Invalid Drive folder ID")
        self.base = ["rclone", "--config", str(config), "--drive-root-folder-id", folder,
                     "--drive-use-trash=true", "--log-level", "ERROR", "--retries", "3"]

    def list(self):
        return json.loads(command(self.base + ["lsjson", "backup:", "--files-only", "--hash"]))

    def upload(self, archive):
        command(self.base + ["copyto", str(archive), "backup:" + archive.name, "--checksum", "--immutable"])

    def read_state(self):
        value = command(self.base + ["cat", "backup:" + STATE], missing=True)
        if value is None:
            return None
        try:
            return json.loads(value)
        except ValueError:
            return None

    def write_state(self, value):
        state = Path(self.base[2]).parent / STATE
        state.write_text(json.dumps(value) + "\n", encoding="utf-8")
        command(self.base + ["copyto", str(state), "backup:" + STATE, "--checksum"])
        if self.read_state() != value:
            raise BackupError("Drive state verification failed; old backups were preserved")

    def remove(self, name):
        if not NAME.fullmatch(name):
            raise BackupError("Refusing to remove a non-backup file")
        command(self.base + ["deletefile", "backup:" + name])


def main():
    env = os.environ
    if env.get("GITHUB_REPOSITORY") != REPOSITORY:
        raise BackupError("This workflow is restricted to its configured source repository")
    try:
        token = json.loads(env["GDRIVE_BACKUP_TOKEN"])
        folder = env["GDRIVE_BACKUP_FOLDER_ID"]
        if not isinstance(token, dict) or not isinstance(token.get("refresh_token"), str) or not token["refresh_token"]:
            raise ValueError()
        if any("\n" in str(v) or "\r" in str(v) for v in token.values()):
            raise ValueError()
    except (KeyError, ValueError, TypeError) as exc:
        raise BackupError("Configure the Google Drive OAuth token and folder before enabling backups") from exc
    # Mask individual fields too; the GitHub secret contains the whole JSON object.
    for key in ("access_token", "refresh_token"):
        if isinstance(token.get(key), str) and token[key]:
            print("::add-mask::" + token[key])
    run = env.get("GITHUB_RUN_ID", "0")
    attempt = env.get("GITHUB_RUN_ATTEMPT", "1")
    if not run.isdigit() or not attempt.isdigit():
        raise BackupError("Invalid run identity")
    with tempfile.TemporaryDirectory(prefix="vk-drive-backup-", dir=env.get("RUNNER_TEMP")) as directory:
        temp = Path(directory)
        config = temp / "rclone.conf"
        with os.fdopen(os.open(config, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w", encoding="utf-8") as secret:
            secret.write("[backup]\ntype = drive\nscope = drive\ntoken = " + json.dumps(token) + "\n")
        remote = Drive(config, folder)
        git_env = {k: v for k, v in env.items() if not k.startswith("GIT_CONFIG_")}
        access = env.get("GH_TOKEN", "")
        if not access:
            raise BackupError("GitHub read token is missing")
        auth = base64.b64encode(("x-access-token:" + access).encode()).decode()
        git_env.update(GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="http.https://github.com/.extraheader",
                       GIT_CONFIG_VALUE_0="AUTHORIZATION: basic " + auth, GIT_TERMINAL_PROMPT="0")
        repo = temp / "source.git"
        command(["git", "clone", "--mirror", "https://github.com/" + REPOSITORY + ".git", str(repo)], env=git_env)
        stamp = fingerprint(repo)
        trigger_stamp = trigger_fingerprint(repo)
        if already_saved(remote, stamp, trigger_stamp=trigger_stamp):
            print("The main and download-count heads already have a verified backup; retained at most five archives.")
            return
        from zoneinfo import ZoneInfo
        now = datetime.now(timezone.utc)
        time = now.astimezone(ZoneInfo("Europe/Moscow")).strftime("%Y-%m-%d_%H-%M-%S")
        name = f"vk-music-export_{time}_MSK_{run}_{attempt}.zip"
        archive, stamp = package_repository(repo, temp, name, now, trigger_stamp=trigger_stamp)
        state = publish(remote, archive, stamp, trigger_stamp=trigger_stamp)
        print(f"Verified Drive backup: {state['name']} ({state['size']} bytes). Retained at most five archives.")


if __name__ == "__main__":
    try:
        main()
    except (BackupError, OSError, ValueError, TypeError) as error:
        # Do not print arbitrary exception text, request bodies, tokens, or provider replies.
        if isinstance(error, BackupError):
            print("::error::" + str(error))
        else:
            print("::error::Backup failed; existing copies were preserved until upload verification succeeded.")
        raise SystemExit(1)
