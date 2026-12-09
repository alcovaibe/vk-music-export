"""Create a complete read-only dependency cache archive, retrying cache mutation."""
import argparse
import os
from pathlib import Path, PurePosixPath
import subprocess
import tarfile
import tempfile
from time import sleep

ATTEMPTS = 4


def validate_archive(path):
    artifacts = metadata = False
    with tarfile.open(path, "r:") as archive:
        for member in archive:
            parts = PurePosixPath(member.name).parts
            if (not parts or parts[0] != "modules-2" or ".." in parts
                    or any(p.endswith(".lock") or p == "gc.properties" for p in parts)
                    or not (member.isdir() or member.isfile())):
                raise ValueError("Unexpected entry in Gradle cache snapshot")
            if member.isfile() and member.size > 0 and len(parts) > 2:
                artifacts |= parts[1] == "files-2.1"
                metadata |= parts[1].startswith("metadata-")
    if not artifacts or not metadata:
        raise ValueError("Snapshot lacks artifacts or resolution metadata")


def snapshot(caches, destination):
    modules = caches / "modules-2"
    if not (modules / "files-2.1").is_dir() or not any(p.is_dir() for p in modules.glob("metadata-*")):
        raise ValueError("Missing Gradle dependency cache")
    # Keep an incomplete archive away from the artifact upload path.
    with tempfile.TemporaryDirectory(dir=destination.parent) as temp:
        candidate = Path(temp) / "snapshot.tar"
        for attempt in range(ATTEMPTS):
            result = subprocess.run(
                ["tar", "--exclude=*.lock", "--exclude=gc.properties",
                 "-C", str(caches), "-cf", str(candidate), "modules-2"],
                text=True, capture_output=True, timeout=180,
                env={**os.environ, "LC_ALL": "C"},
            )
            if result.returncode == 0:
                validate_archive(candidate)
                os.replace(candidate, destination)
                print("Verified dependency cache snapshot created")
                return
            # GNU tar reports concurrent modification with status 1. Never
            # publish that archive, and never retry unrelated fatal errors.
            messages = [line for line in result.stderr.splitlines() if line.strip()]
            changed = (result.returncode == 1 and bool(messages)
                       and all("file changed as we read it" in line for line in messages))
            if not changed or attempt == ATTEMPTS - 1:
                raise RuntimeError("Gradle cache archive failed: " + result.stderr.strip())
            print(f"Gradle cache changed during snapshot; retry {attempt+2}/{ATTEMPTS}")
            candidate.unlink(missing_ok=True)
            sleep(2 ** (attempt + 1))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("caches", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    snapshot(args.caches, args.destination)
