import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, Mock
from urllib.error import HTTPError, URLError
from urllib.request import Request

import monitor
import state_store
import net


class ReliabilityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "state.json"
        self.sources = [
            {"id": "test-a", "kind": "store", "store": "rustore", "minutes": 60,
             "url": "https://example.com/a", "severity": "medium", "component": "A"},
            {"id": "test-b", "kind": "store", "store": "rustore", "minutes": 60,
             "url": "https://example.com/b", "severity": "medium", "component": "B"},
        ]
        config = patch("monitor.load_config", return_value=self.sources)
        config.start()
        self.addCleanup(config.stop)

    def test_legacy_migration_and_invalid_state(self):
        old = {"test-a": {"baseline": {"version": "8.54"}, "checked_at": 1}}
        self.path.write_text(json.dumps(old))
        state = state_store.load(self.path, self.sources)
        self.assertEqual(state["sources"], old)
        state_store.save(self.path, state, self.sources)
        self.assertEqual(state_store.load(self.path, self.sources), state)
        for invalid in ({"version": 99, "sources": {}, "pending": []},
                        {"test-a": {"baseline": {"version": "<script>"}}},
                        {"test-a": {"failure_count": -1}}, {"test-a": []}):
            self.path.write_text(json.dumps(invalid))
            original = self.path.read_bytes()
            with self.assertRaises(ValueError):
                state_store.load(self.path, self.sources)
            self.assertEqual(self.path.read_bytes(), original)

    def test_repeat_transition_has_distinct_event_ids(self):
        with patch("monitor.store_versions.fetch_version") as fetch, patch("monitor.notify") as notify:
            for ver in ("8.54", "8.55", "8.55", "8.54", "8.54", "8.55", "8.55"):
                fetch.return_value = {"version": ver}
                monitor.run(self.path, True, False)
            notify.assert_not_called()
        state = state_store.load(self.path, self.sources)
        events = [e for e in state["pending"] if e["source"] == "test-a"]
        self.assertEqual(len(events), 3)
        self.assertEqual(events[0]["detail"], events[2]["detail"])
        self.assertNotEqual(events[0]["id"], events[2]["id"])

    def test_unexpected_probe_exception_isolated(self):
        with patch("monitor.store_versions.fetch_version", side_effect=[TypeError("untrusted response"), {"version": "8.54"}]):
            self.assertFalse(monitor.run(self.path, True, False))
        state = state_store.load(self.path, self.sources)
        self.assertEqual(state["sources"]["test-a"]["failure"], "probe-internal-error")
        self.assertEqual(state["sources"]["test-b"]["baseline"], {"version": "8.54"})

    @patch.dict("os.environ", {"GITHUB_REPOSITORY": "owner/repo"})
    def test_delivery_retry_and_order(self):
        with patch("monitor.store_versions.fetch_version") as fetch:
            for ver in ("1", "2", "2", "3", "3"):
                fetch.return_value = {"version": ver}
                monitor.run(self.path, True, False)
        initial = state_store.load(self.path, self.sources)["pending"]
        self.assertEqual(len(initial), 4)
        def fail_a(repo, source, kind, detail, ident):
            if source["id"] == "test-a":
                raise OSError("delivery unavailable")
        with patch("monitor.notify", side_effect=fail_a) as notify:
            self.assertFalse(monitor.deliver(self.path))
            self.assertEqual(notify.call_count, 3)
        remaining = state_store.load(self.path, self.sources)["pending"]
        self.assertEqual(remaining, [e for e in initial if e["source"] == "test-a"])
        with patch("monitor.notify") as notify:
            self.assertTrue(monitor.deliver(self.path))
            self.assertEqual([c.args[-1] for c in notify.call_args_list], [e["id"] for e in remaining])
        self.assertEqual(state_store.load(self.path, self.sources)["pending"], [])

    @patch.dict("os.environ", {"GITHUB_RUN_ID": "123"})
    def test_existing_closed_issue_is_idempotent(self):
        source = self.sources[0]
        ident = "a" * 64
        issue = {"title": "[VK Monitor] test-a: change", "number": 7, "state": "closed",
                 "user": {"login": "github-actions[bot]"}, "body": "<!-- vk-monitor:" + ident + " -->"}
        with patch("monitor.gh_api", side_effect=[[[issue]], [[]]]) as gh:
            monitor.notify("owner/repo", source, "change", "changed", ident)
            self.assertEqual(gh.call_count, 2)
            self.assertTrue(all(c.args[1] == "GET" if len(c.args) > 1 else True for c in gh.call_args_list))

    @patch.dict("os.environ", {"GITHUB_RUN_ID": "123"})
    def test_recovery_retries_failed_close(self):
        ident = "b" * 64
        issue = {"title": "[VK Monitor] test-a: availability", "number": 7, "state": "open",
                 "user": {"login": "github-actions[bot]"}, "body": ""}
        comment = {"body": "<!-- vk-monitor:" + ident + " -->", "user": {"login": "github-actions[bot]"}}
        with patch("monitor.gh_api", side_effect=[[[issue]], [[comment]], {}]) as gh:
            monitor.notify("owner/repo", self.sources[0], "recovery", "restored", ident)
            self.assertEqual(gh.call_count, 3)
            self.assertEqual(gh.call_args.args[1], "PATCH")

    @patch("net.time.sleep")
    def test_retry_after_and_get_only(self, sleep):
        req = Request("https://example.com")
        error = HTTPError(req.full_url, 429, "rate", {"Retry-After": "3"}, None)
        response = Mock()
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        response.url = req.full_url
        response.read.return_value = b"ok"
        opener = Mock()
        opener.open.side_effect = [error, response]
        self.assertEqual(net.read(opener, req, 100), (req.full_url, b"ok"))
        sleep.assert_called_once_with(3)
        sleep.reset_mock()
        opener.reset_mock()
        opener.open.side_effect = HTTPError(req.full_url, 429, "rate", {"Retry-After": "120"}, None)
        with self.assertRaises(HTTPError):
            net.read(opener, req, 100)
        self.assertEqual(opener.open.call_count, 1)
        sleep.assert_not_called()
        opener.reset_mock()
        opener.open.side_effect = URLError("network")
        with self.assertRaises(URLError):
            net.read(opener, Request(req.full_url, method="POST"), 100)
        self.assertEqual(opener.open.call_count, 1)


if __name__ == "__main__":
    unittest.main()
