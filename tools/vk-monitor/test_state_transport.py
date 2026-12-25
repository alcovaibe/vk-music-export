import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
import zipfile

import state_transport as p
from test_operations import source, event


class PrivateMonitorTests(unittest.TestCase):
    def test_no_public_fallback_on_error_or_lost_archive(self):
        for result in [[RuntimeError()], [None, "marker"]]:
            with patch.object(p, "get", side_effect=result), patch.object(p.ops, "git") as git:
                with self.assertRaises((RuntimeError, ValueError)):
                    p.load(Path("."), Path("unused"))
                git.assert_not_called()

    def test_conditional_writes(self):
        with patch.object(p, "exchange", return_value=("new", b"")) as api, tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"data"
            path.write_bytes(b"content")
            for tag in ("", '"etag"'):
                p.put("live.zip", path, tag)
                api.assert_called_with("PUT", "live.zip", b"content", tag)

    def test_archive_roundtrip_and_unexpected_member(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"GIT_DIR":tmp+"/repo"}):
            p.ops.git("init", "--bare")
            path = Path(tmp) / "data.zip"
            with zipfile.ZipFile(path, "w") as archive:
                for name in p.FILES:
                    archive.writestr(name, "{}")
            tree = p.tree_from_zip(path)
            p.pack(tree, path)
            self.assertEqual(p.tree_from_zip(path), tree)
            with zipfile.ZipFile(path, "a") as archive:
                archive.writestr("../bad", "x")
            with self.assertRaises(ValueError):
                p.tree_from_zip(path)

    def test_failed_delivery_retained_then_retried_without_issue(self):
        sources = [source("a")]
        state = {"version":1,"sources":{"a":{}},"pending":[event("a","a")]}
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"GITHUB_REPOSITORY":"a/b"}), \
                patch.object(p.monitor, "load_config", return_value=sources), patch.object(p.monitor,"gh_api") as gh:
            path = Path(tmp) / "state.json"
            p.state_store.save(path, state, sources)
            self.assertFalse(p.monitor.deliver(path, Mock(side_effect=RuntimeError())))
            self.assertEqual(p.state_store.load(path, sources)["pending"], state["pending"])
            self.assertTrue(p.monitor.deliver(path, Mock()))
            self.assertEqual(p.state_store.load(path, sources)["pending"], [])
            gh.assert_not_called()

    def test_report_uses_current_evidence_for_open_incidents(self):
        report = dict.fromkeys(("heartbeat", "last_scheduled", "total", "summary",
                                "pending", "periods", "queues"), 0)
        report["sources"] = [
            {"id":"a","incident":"legal-browser-document-redirect","failure":"legal-browser-document-redirect-timeout","status":"error"},
            {"id":"b","incident":"network","failure":"","status":"pending-confirmation"},
            {"id":"c","incident":"","failure":"","status":"observed"}]
        with tempfile.TemporaryDirectory() as tmp, patch.object(p.ops,"git",return_value=json.dumps(report)), \
                patch.object(p,"put") as put:
            p.publish_report(Path(tmp), "tree")
            view = json.loads((Path(tmp)/"report.json").read_text())
            self.assertEqual(view["issues"], [
                {"id":"a","reason":"legal-browser-document-redirect-timeout"},
                {"id":"b","reason":"pending-confirmation"}])
            put.assert_called_once()

    def test_watchdog_only_reports_transitions(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(p, "get", side_effect=[None,"a","a"]), \
                patch.object(p, "put"), patch.object(p, "emit") as send:
            p.alert(Path(tmp), "critical", "stale")
            p.alert(Path(tmp), "critical", "stale")
            p.alert(Path(tmp), "healthy", "ok")
            self.assertEqual(send.call_count, 2)
