import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import snapshot_gradle_cache as cache


class CacheSnapshotTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.caches = self.root / "caches"
        modules = self.caches / "modules-2"
        for name in ("files-2.1/artifact.jar", "metadata-1/data.bin",
                     "metadata-1/cache.lock", "gc.properties"):
            path = modules / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"fixture")
        self.output = self.root / "cache.tar"

    def test_real_archive_excludes_mutable_files(self):
        cache.snapshot(self.caches, self.output)
        cache.validate_archive(self.output)

    def test_retry_mutation_then_success(self):
        original = subprocess.run
        failure = subprocess.CompletedProcess([], 1, "", "tar: modules-2: file changed as we read it\n")
        calls = []
        def run(*args, **kwargs):
            calls.append(1)
            if len(calls) == 1:
                return failure
            return original(*args, **kwargs)
        with patch("snapshot_gradle_cache.subprocess.run", side_effect=run), patch("snapshot_gradle_cache.time.sleep") as sleep:
            cache.snapshot(self.caches, self.output)
        self.assertEqual(len(calls), 2)
        sleep.assert_called_once_with(2)
        cache.validate_archive(self.output)

    def test_fatal_error_not_retried(self):
        failure = subprocess.CompletedProcess([], 2, "", "tar: Permission denied")
        with patch("snapshot_gradle_cache.subprocess.run", return_value=failure) as run:
            with self.assertRaises(RuntimeError):
                cache.snapshot(self.caches, self.output)
            run.assert_called_once()
        self.assertFalse(self.output.exists())

    def test_repeated_mutation_never_published(self):
        failure = subprocess.CompletedProcess([], 1, "", "tar: modules-2: file changed as we read it")
        with patch("snapshot_gradle_cache.subprocess.run", return_value=failure) as run, patch("snapshot_gradle_cache.time.sleep"):
            with self.assertRaises(RuntimeError):
                cache.snapshot(self.caches, self.output)
            self.assertEqual(run.call_count, cache.ATTEMPTS)
        self.assertFalse(self.output.exists())

    def test_incomplete_cache_rejected(self):
        (self.caches / "modules-2/metadata-1/data.bin").unlink()
        with self.assertRaises(ValueError):
            cache.snapshot(self.caches, self.output)
        self.assertFalse(self.output.exists())


if __name__ == "__main__":
    unittest.main()
