import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
import zipfile

import private_monitor as p
from test_operations import source, event


class PrivateMonitorTests(unittest.TestCase):
    def test_binding_only_unique_recent_private_sender(self):
        code = "123456789012"
        def update(sender=5, chat=5, kind="private", date=100000):
            return {"message": {"chat": {"id": chat, "type": kind}, "date": date,
                                "from": {"id": sender}, "text": "/bind " + code}}
        self.assertEqual(p.match_chat([update()], code, 100000), 5)
        for group in [[update(kind="group")], [update(sender=1)], [update(date=0)],
                      [update(), update(6, 6)], []]:
            with self.assertRaises(ValueError):
                p.match_chat(group, code, 100000)
        with self.assertRaises(ValueError):
            p.match_chat([update()], "012345678901", 100000)

    def test_existing_binding_cannot_be_replaced(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(p, "s3", return_value="tag"), \
                patch.object(p, "telegram", return_value={"username":"vkme_monitor_bot"}) as api:
            root = Path(tmp)
            (root / "telegram.json").write_text('{"chat":42,"confirmed":true}')
            self.assertEqual(p.recipient(root), 42)
            api.assert_called_once_with("getMe")

    def test_no_public_fallback_on_error_or_lost_archive(self):
        for result in [[RuntimeError()], [None, "marker"]]:
            with patch.object(p, "s3", side_effect=result), patch.object(p.ops, "git") as git:
                with self.assertRaises((RuntimeError, ValueError)):
                    p.load(Path("."), Path("unused"))
                git.assert_not_called()

    def test_conditional_writes(self):
        with patch.object(p, "s3") as api:
            p.put("live.zip", "data", "")
            self.assertEqual(api.call_args.args[-2:], ("--if-none-match", "*"))
            p.put("live.zip", "data", '"etag"')
            self.assertEqual(api.call_args.args[-2:], ("--if-match", '"etag"'))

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

    def test_watchdog_only_reports_transitions(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(p, "s3", side_effect=[None,"a","a"]), \
                patch.object(p, "put"), patch.object(p, "send") as send:
            p.alert(Path(tmp), 1, "critical", "stale")
            p.alert(Path(tmp), 1, "critical", "stale")
            p.alert(Path(tmp), 1, "healthy", "ok")
            self.assertEqual(send.call_count, 2)
