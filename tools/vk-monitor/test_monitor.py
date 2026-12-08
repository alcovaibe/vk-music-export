import json
import unittest
from unittest.mock import patch

import monitor


class MonitorTests(unittest.TestCase):
    def test_baseline_and_confirmed_change(self):
        state, events = monitor.transition({}, {"a": 1}, None, 1)
        self.assertEqual(events, [])
        state, events = monitor.transition(state, {"a": 2}, None, 2)
        self.assertEqual(events, [])
        self.assertEqual(state["baseline"], {"a": 1})
        state, events = monitor.transition(state, {"a": 2}, None, 3)
        self.assertEqual(events[0][0], "change")
        self.assertEqual(state["baseline"], {"a": 2})
        self.assertEqual(monitor.transition(state, {"a": 2}, None, 4)[1], [])

    def test_transient_change(self):
        state, _ = monitor.transition({}, {"a": 1}, None, 1)
        state, _ = monitor.transition(state, {"a": 2}, None, 2)
        state, events = monitor.transition(state, {"a": 1}, None, 3)
        self.assertEqual(events, [])
        self.assertNotIn("candidate", state)

    def test_failure_and_recovery(self):
        state, _ = monitor.transition({}, {"a": 1}, None, 1)
        state, events = monitor.transition(state, None, "network", 2)
        self.assertEqual(events, [])
        state, events = monitor.transition(state, None, "network", 3)
        self.assertEqual(events, [("availability", "network")])
        state, events = monitor.transition(state, None, "network", 4)
        self.assertEqual(events, [])
        state, events = monitor.transition(state, {"a": 1}, None, 5)
        self.assertEqual(events[0][0], "recovery")
        self.assertEqual(state["baseline"], {"a": 1})

    def test_distinct_failure_classes(self):
        state, _ = monitor.transition({}, None, "network", 1)
        state, events = monitor.transition(state, None, "http-403", 2)
        self.assertEqual(events, [("availability", "http-403")])

    def test_schema_filters(self):
        sha = "a" * 40
        body = json.dumps({"tree": [
            {"type": "blob", "path": "audio/objects.json", "sha": sha},
            {"type": "blob", "path": "README.md", "sha": sha}
        ]}).encode()
        self.assertEqual(monitor.normalize("schema", body), {"audio/objects.json": sha})
        with self.assertRaises(monitor.Unavailable):
            monitor.normalize("schema", b'{"truncated":true,"tree":[]}')

    def test_public_api_is_not_login(self):
        value = monitor.normalize("api", b'{"error":{"error_code":5,"error_msg":"private"}}')
        self.assertEqual(value["error_code"], 5)
        self.assertNotIn("private", str(value))
        with self.assertRaises(monitor.Unavailable):
            monitor.normalize("api", b'{"response":[1]}')
        with self.assertRaises(monitor.Unavailable):
            monitor.normalize("api", b'{"error":{"error_code":14}}')

    def test_access_denied_is_observed_not_authorized(self):
        old = monitor.normalize("api", b'{"error":{"error_code":5,"error_msg":"private"}}')
        new = monitor.normalize("api", b'{"error":{"error_code":15,"error_msg":"denied"}}')
        self.assertEqual(new["error_code"], 15)
        import state_store
        state_store.snapshot(new, "api")
        state, _ = monitor.transition({}, old, None, 1)
        state, events = monitor.transition(state, new, None, 2)
        self.assertEqual(events, [])
        state, events = monitor.transition(state, new, None, 3)
        self.assertEqual(events[0][0], "change")
        self.assertEqual(state["baseline"], new)

    def test_documentation_redirect_allowlist(self):
        from urllib.request import Request
        handler = monitor.HTTPSRedirect(("dev.vk.com", "dev.vk.ru"))
        request = Request("https://dev.vk.com/ru/reference")
        result = handler.redirect_request(request, None, 302, "Found", {}, "https://dev.vk.ru/ru/reference")
        self.assertEqual(result.full_url, "https://dev.vk.ru/ru/reference")
        for url in ("http://dev.vk.ru/ru/reference", "https://dev.vk.ru.evil.example/",
                    "https://user@dev.vk.ru/", "https://dev.vk.ru:8443/", "https://vk.ru/"):
            with self.subTest(url=url), self.assertRaisesRegex(monitor.Unavailable, "unsafe-redirect"):
                handler.redirect_request(request, None, 302, "Found", {}, url)
        with self.assertRaises(monitor.Unavailable):
            monitor.HTTPSRedirect().redirect_request(request, None, 302, "Found", {}, "https://dev.vk.ru/")

    def test_html_ignores_scripts(self):
        text = b"<p>" + b"documentation " * 20 + b"</p>"
        self.assertEqual(monitor.normalize("html", text + b"<script>one</script>"),
                         monitor.normalize("html", text + b"<script>two</script>"))
        with self.assertRaises(monitor.Unavailable):
            monitor.normalize("html", b"captcha")

    def test_api_docs_can_mention_error_codes(self):
        body = (b"<title>VK API reference</title><p>" + b"API methods and captcha access denied documentation " * 20
                + b"</p><a href=\"/ru/method/users.get\">Users</a><a href=\"/ru/method/friends.get\">Friends</a>"
                + b"<a href=\"/ru/api/overview\">Overview</a>")
        source = {"id":"vk-api-docs","kind":"html"}
        self.assertIn("text_sha256", monitor.normalize("html", body, source))
        with self.assertRaises(monitor.Unavailable):
            monitor.normalize("html", body.replace(b"VK API reference", b"Access denied"), source)
        with self.assertRaises(monitor.Unavailable):
            monitor.normalize("html", body + b"<form action=\"/captcha\"></form>", source)

    @patch("monitor.time.sleep")
    @patch("monitor.read_source")
    def test_html_retry_only_on_invalid_content(self, read, sleep):
        source = {"id":"vk-api-docs","kind":"html"}
        good = b"<p>" + b"documentation " * 20 + b"</p>"
        read.side_effect = [b"captcha", good]
        self.assertEqual(monitor.observe_source(source), monitor.normalize("html", good))
        self.assertEqual(read.call_count, 2)
        sleep.assert_called_once_with(3)
        read.reset_mock()
        read.side_effect = [b"captcha", b"captcha"]
        with self.assertRaisesRegex(monitor.Unavailable, "page-unverifiable"):
            monitor.observe_source(source)
        self.assertEqual(read.call_count, 2)
        read.reset_mock()
        read.side_effect = monitor.Unavailable("unsafe-redirect")
        with self.assertRaisesRegex(monitor.Unavailable, "unsafe-redirect"):
            monitor.observe_source(source)
        self.assertEqual(read.call_count, 1)

    @patch("monitor.gh_api")
    @patch.dict("os.environ", {"GITHUB_RUN_ID": "123"})
    def test_notification_creation(self, gh):
        gh.side_effect = [[[]], {}]
        source = {"id": "test", "severity": "high", "url": "https://example.com",
                  "component": "Test"}
        monitor.notify("owner/repo", source, "change", "changed", "a" * 64)
        self.assertEqual(gh.call_args.args[1], "POST")
        self.assertEqual(gh.call_args.args[2]["title"], "[VK Monitor] test: change")


if __name__ == "__main__":
    unittest.main()
