import copy
import importlib.util
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
import zipfile

SPEC = importlib.util.spec_from_file_location("drive_backup", Path(__file__).parent / "backup" / "drive_backup.py")
backup = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(backup)


def name(day):
    return f"vk-music-export_2026-11-{day:02d}_20-00-00_MSK.zip"


def row(day):
    return {"Name": name(day), "Path": name(day), "IsDir": False, "Size": 123, "Hashes": {"MD5": "a" * 32}}


class Remote:
    def __init__(self, rows=None, corrupt=False, upload_failure=False):
        self.rows = copy.deepcopy(rows or [])
        self.state = None
        self.removed = []
        self.uploaded = []
        self.corrupt = corrupt
        self.upload_failure = upload_failure

    def list(self):
        return copy.deepcopy(self.rows)

    def upload(self, archive):
        if self.upload_failure:
            raise backup.BackupError("Upload failed")
        self.uploaded.append(archive.name)
        self.rows.append({"Name": archive.name, "Path": archive.name, "IsDir": False,
                          "Size": archive.stat().st_size, "Hashes": {"MD5": "0" * 32 if self.corrupt else backup.digest(archive, "md5")}})

    def write_state(self, value):
        self.state = value

    def read_state(self):
        return self.state

    def remove(self, value):
        self.removed.append(value)
        self.rows = [item for item in self.rows if item["Name"] != value]


class DriveBackupTest(unittest.TestCase):
    def archive(self, root):
        result = Path(root) / name(30)
        result.write_bytes(b"synthetic validated archive")
        return result

    def test_sixth_verified_upload_removes_only_the_oldest_and_counts_legacy_backup(self):
        remote = Remote([row(i) for i in range(25, 30)] + [{"Name": "personal.zip", "Path": "personal.zip", "Size": 1}])
        with tempfile.TemporaryDirectory() as root:
            backup.publish(remote, self.archive(root), "fingerprint")
        self.assertEqual([name(25)], remote.removed)
        self.assertEqual(5, len(backup.managed_files(remote.rows)))
        self.assertTrue(any(item["Name"] == "personal.zip" for item in remote.rows))

    def test_first_five_snapshots_do_not_delete_anything(self):
        with tempfile.TemporaryDirectory() as root:
            remote = Remote([row(i) for i in range(26, 30)])
            backup.publish(remote, self.archive(root), "fingerprint")
        self.assertEqual([], remote.removed)

    def test_failed_upload_or_corrupt_remote_checksum_preserves_every_previous_copy(self):
        for kwargs in ({"upload_failure": True}, {"corrupt": True}):
            remote = Remote([row(i) for i in range(25, 30)], **kwargs)
            with tempfile.TemporaryDirectory() as root, self.assertRaises(backup.BackupError):
                backup.publish(remote, self.archive(root), "fingerprint")
            self.assertEqual([], remote.removed)
            self.assertIsNone(remote.state)

    def test_failed_state_confirmation_does_not_prune_old_backups(self):
        remote = Remote([row(i) for i in range(25, 30)])
        def fail(value):
            raise backup.BackupError("State confirmation failed")
        remote.write_state = fail
        with tempfile.TemporaryDirectory() as root, self.assertRaises(backup.BackupError):
            backup.publish(remote, self.archive(root), "fingerprint")
        self.assertEqual([], remote.removed)

    def test_duplicate_event_checks_latest_verified_copy_and_does_not_upload_again(self):
        remote = Remote()
        with tempfile.TemporaryDirectory() as root:
            backup.publish(remote, self.archive(root), "fingerprint")
        self.assertTrue(backup.already_saved(remote, "fingerprint"))
        self.assertEqual(1, len(remote.uploaded))
        self.assertFalse(backup.already_saved(remote, "new-fingerprint"))
        remote.rows[0]["Hashes"]["MD5"] = "0" * 32
        self.assertFalse(backup.already_saved(remote, "fingerprint"))

    def test_ambiguous_paths_and_duplicate_names_abort_deletion(self):
        for bad in ([row(25), row(25)], [{**row(25), "Path": "nested/" + name(25)}]):
            with self.assertRaises(backup.BackupError):
                backup.managed_files(bad)

    def test_deleted_verified_copy_never_authorizes_cleanup(self):
        remote = Remote([row(i) for i in range(23, 30)])
        with self.assertRaises(backup.BackupError):
            backup.prune(remote, name(30))
        self.assertEqual([], remote.removed)

    def test_bundle_restores_all_branches_tags_and_history_and_does_not_package_secrets(self):
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            source = root / "source"
            source.mkdir()
            def git(*args):
                return subprocess.check_output(["git", *args], cwd=source, stderr=subprocess.DEVNULL, text=True)
            git("init", "-b", "main")
            git("config", "user.name", "Synthetic Test")
            git("config", "user.email", "test@example.invalid")
            (source / "source.txt").write_text("first version\n")
            git("add", "source.txt")
            git("commit", "-m", "first")
            git("tag", "v1")
            git("branch", "another")
            (source / "source.txt").write_text("second version\n")
            git("commit", "-am", "second")
            mirror = root / "source.git"
            subprocess.run(["git", "clone", "--mirror", str(source), str(mirror)], check=True, capture_output=True)
            stage = root / "stage"
            stage.mkdir()
            (stage / "rclone.conf").write_text("SYNTHETIC_PRIVATE_TOKEN")
            archive, stamp = backup.package_repository(mirror, stage, name(30))
            with zipfile.ZipFile(archive) as result:
                self.assertNotIn("rclone.conf", result.namelist())
                manifest = json.loads(result.read("manifest.json"))
                self.assertEqual(2, manifest["branches"])
                self.assertEqual(1, manifest["tags"])
                self.assertEqual(2, manifest["commits"])
                self.assertEqual(stamp, manifest["source_refs_sha256"])
                self.assertTrue(all(manifest["verification"].values()))
                self.assertEqual(backup.digest(stage / "package" / "repository.bundle"),
                                 result.read("SHA256SUMS.txt").decode().split("repository.bundle")[0].splitlines()[-1].strip())


    def test_only_monitored_heads_change_trigger_fingerprint(self):
        with tempfile.TemporaryDirectory() as root:
            repo = Path(root)
            def git(*args):
                return subprocess.check_output(["git", *args], cwd=repo, stderr=subprocess.DEVNULL, text=True).strip()
            git("init", "-b", "main")
            git("config", "user.name", "Synthetic Test")
            git("config", "user.email", "test@example.invalid")
            git("commit", "--allow-empty", "-m", "initial")
            git("branch", "download-count")
            first = backup.trigger_fingerprint(repo)
            full = backup.fingerprint(repo)
            git("checkout", "-b", "feature")
            git("commit", "--allow-empty", "-m", "feature update")
            git("tag", "test-tag")
            self.assertEqual(first, backup.trigger_fingerprint(repo))
            self.assertNotEqual(full, backup.fingerprint(repo))
            git("checkout", "main")
            git("commit", "--allow-empty", "-m", "main update")
            second = backup.trigger_fingerprint(repo)
            self.assertNotEqual(first, second)
            git("checkout", "download-count")
            git("commit", "--allow-empty", "-m", "badge update")
            self.assertNotEqual(second, backup.trigger_fingerprint(repo))

    def test_duplicate_event_ignores_unrelated_refs_and_migrates_old_state(self):
        remote = Remote()
        with tempfile.TemporaryDirectory() as root:
            archive = self.archive(root)
            backup.publish(remote, archive, "old-full")
            self.assertFalse(backup.already_saved(remote, "old-full", trigger_stamp="first-heads"))
            remote.state["trigger_refs_sha256"] = "first-heads"
            self.assertTrue(backup.already_saved(remote, "different-full", trigger_stamp="first-heads"))
            self.assertFalse(backup.already_saved(remote, "different-full", trigger_stamp="new-heads"))
            self.assertEqual(1, len(remote.uploaded))

    def test_backup_workflow_uses_only_main_and_counter_update_event(self):
        root = Path(__file__).resolve().parents[1]
        flow = (root / ".github/workflows/drive-backup.yml").read_text()
        trigger = flow.split("\non:\n",1)[1].split("\npermissions:",1)[0]
        self.assertIn("branches: [main]", trigger)
        self.assertIn("types: [download-count-updated]", trigger)
        for event in ("workflow_run:", "workflow_dispatch:", "pull_request:", "create:", "delete:", "schedule:"):
            self.assertNotIn(event, trigger)
        counter = (root / ".github/workflows/downloads-counter.yml").read_text()
        publish = counter.index("git push origin HEAD:download-count")
        dispatch = counter.index('event_type:"download-count-updated"')
        self.assertLess(counter.index("if git diff --quiet -- downloads.svg"), publish)
        self.assertLess(publish, dispatch)
        self.assertIn("repos/$GITHUB_REPOSITORY/dispatches", counter)


if __name__ == "__main__":
    unittest.main()
