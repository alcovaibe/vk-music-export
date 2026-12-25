"""Public VK redirects must finish on the requested document."""
from contextlib import contextmanager
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import legal_browser as browser
import monitor
import operations
import ops_cli
import probe_report
from test_legal_documents import fixture


class NavigationTests(unittest.TestCase):
    def setUp(self):
        self.docs = [s for s in monitor.load_config() if s.get("legal_browser_primary")]

    def test_language_aliases_do_not_merge_documents(self):
        for doc in self.docs:
            url = doc["url"]
            mobile = doc["legal_alternate_urls"][0]
            for lang in ("0", "ru", "ru_RU"):
                self.assertTrue(browser.same_document(url, mobile + "/?lang=" + lang + "#section-2"))
            for suffix in ("?lang=en", "?lang=ru&lang=ru", "?lang=ru&redirect=/login",
                           "?token=value", "#/login", "?act=privacy"):
                self.assertFalse(browser.same_document(url, mobile + suffix))
            for other in self.docs:
                if doc != other:
                    self.assertFalse(browser.same_document(url, other["url"] + "?lang=ru"))

    def test_redirect_is_never_an_instruction_to_visit_its_target(self):
        expected = "https://vk.ru/terms/music"
        for query, category in [
            ("redirect=%2Fterms%2Fmusic", "return-timeout"),
            ("redirect=https%3A%2F%2Fvk.com%2Fterms%2Fmusic", "return-timeout"),
            ("redirect=//example.org/terms/music", "timeout"),
            ("redirect=/terms/music&redirect=/terms", "timeout"),
            ("redirect=/privacy", "timeout"),
            ("redirect=https://example.org/terms/music", "timeout"),
        ]:
            current = "https://vk.ru/transit?key=private&" + query
            reason = "legal-browser-document-redirect-" + category
            with patch.object(browser, "command", return_value=current) as cmd, patch("builtins.print") as log, \
                    patch("legal_browser.time.sleep"), self.assertRaises(browser.IntermediateRouteTimeout) as err:
                browser.wait_document(1, "/s", expected, self.fail, True)
            self.assertEqual(str(err.exception), reason)
            self.assertTrue(all(c.args == (1, "GET", "/s/url") for c in cmd.call_args_list))
            self.assertNotIn("private", str(log.call_args_list))
            self.assertNotIn("example.org", str(log.call_args_list))
            self.assertEqual(probe_report.classify(self.docs[0], failure=reason), ("unverified", reason))
            self.assertIn("VK", ops_cli.legal_problem({"failure":reason}))

    def test_retry_budget_and_server_cooldown(self):
        source = self.docs[0]
        record = {"failure": "legal-browser-document-redirect-return-timeout"}
        for n, minutes in enumerate((30, 60, 120, 240, 360, 360), 1):
            record["failure_count"] = n
            self.assertEqual(operations.interval(source, record), minutes)
        record.update(failure_count=2, retry_at=10000)
        self.assertFalse(operations.due(source, record, 9999, True))
        for failure in ("legal-browser-challenge", "legal-browser-document-redirect", "network"):
            self.assertEqual(operations.interval(source, dict(record, failure=failure)), 360)

    @staticmethod
    @contextmanager
    def driver(log):
        log.append("start")
        try:
            yield 1, "/s"
        finally:
            log.append("end")

    def test_batch_is_lazy_and_isolated_between_collections(self):
        log = []
        docs = [s for s in self.docs if s["legal_document"] in ("terms", "music-terms")]
        body = fixture("Условия использования VK Музыка").decode()
        replies = []
        for doc in docs:
            target = doc["legal_alternate_urls"][0] + "?lang=ru"
            replies += [None] + [target, body, target] * 2 + [None, "about:blank"]
        with patch.object(browser, "driver_session", side_effect=lambda _:self.driver(log)), \
                patch.object(browser, "command", side_effect=replies) as cmd, \
                patch("monitor.load_config", return_value=docs), patch("monitor.time.sleep"), \
                tempfile.TemporaryDirectory() as tmp:
            with browser.DocumentBatch() as batch:
                self.assertFalse(log)
                self.assertTrue(monitor.run(Path(tmp)/"s", True, True, browser=batch))
                self.assertEqual(log, ["start"])
            self.assertEqual(log, ["start", "end"])
            urls = [c.args[3]["url"] for c in cmd.call_args_list if c.args[1] == "POST"]
            self.assertEqual(urls, [docs[0]["url"], "about:blank", docs[1]["url"], "about:blank"])

    def test_stalled_session_is_destroyed_before_fallback(self):
        log = []
        doc = self.docs[0]
        timeout = browser.IntermediateRouteTimeout("legal-browser-document-redirect-timeout")
        with patch.object(browser, "driver_session", side_effect=lambda _:self.driver(log)), \
                patch.object(browser, "navigate", side_effect=[timeout, "verified"]) as navigate, \
                patch.object(browser, "command", side_effect=browser.BrowserUnavailable("reset-failed")), \
                browser.DocumentBatch() as batch:
            result = browser.render_with_alternate(doc["url"], self.fail, doc["legal_alternate_urls"], batch)
            self.assertEqual(result, "verified")
            self.assertEqual(log, ["start", "end", "start", "end"])
            self.assertEqual([c.args[2] for c in navigate.call_args_list], [doc["url"], *doc["legal_alternate_urls"]])
            with self.assertRaises(browser.BrowserUnavailable):
                batch.render("https://id.vk.com/terms", self.fail)
            self.assertEqual(log.count("start"), 2)

    def test_persistent_browser_check_does_not_trigger_another_host(self):
        doc = self.docs[0]
        address = "https://vk.ru/challenge.html?redirect=/privacy&key=private"
        with patch.object(browser, "command", return_value=address) as cmd, patch("builtins.print") as log, \
                patch("legal_browser.time.sleep"), patch.object(browser, "render", side_effect=lambda url, extract, asynchronous:
                    browser.wait_document(1, "/s", url, extract, asynchronous)) as render:
            with self.assertRaisesRegex(browser.BrowserUnavailable, "legal-browser-challenge"):
                browser.render_with_alternate(doc["url"], self.fail, doc["legal_alternate_urls"])
            render.assert_called_once()
            self.assertTrue(all(c.args == (1, "GET", "/s/url") for c in cmd.call_args_list))
            self.assertIn("path=/challenge.html", str(log.call_args_list))
            self.assertNotIn("private", str(log.call_args_list))

    def test_old_redirect_retries_without_duplicate_incident(self):
        source = self.docs[0]
        old = "legal-browser-document-redirect"
        record = {"failure":old, "failure_count":10, "incident":old, "sequence":4}
        for n, reason in enumerate(sorted(operations.TRANSIENT_LEGAL_REDIRECTS)*2, 2):
            record, events = monitor.transition(record, None, reason, n, source)
            self.assertEqual(events, [])
            self.assertEqual(record["sequence"], 4)
            self.assertEqual(record["incident"], old)
            self.assertEqual(record["failure_count"], n)
            self.assertEqual(operations.interval(source, record), min(360, 60 * 2**(n-2)))

    def test_music_privacy_requires_both_service_and_privacy(self):
        doc = next(d for d in self.docs if d["id"] == "vk-music-legal-privacy")
        for title in ("Политика конфиденциальности VK Музыки", "VK Music Privacy Policy"):
            body = fixture(title, "Обработка персональных данных пользователей")
            self.assertTrue(monitor.normalize("legal", body, doc))
        for title, clause in (
            ("Политика конфиденциальности VK", "Обработка персональных данных"),
            ("Политика конфиденциальности VK Музыки", "Описание функций"),
            ("Условия использования VK Музыки", "Обработка персональных данных"),
        ):
            with self.assertRaises(monitor.Unavailable):
                monitor.normalize("legal", fixture(title, clause), doc)

    def test_audit_cannot_hide_a_deferred_document(self):
        sources = monitor.load_config()
        skip = self.docs[0]["id"]
        snapshot = monitor.normalize("legal", fixture(), {"legal_document": "api-rules"})
        state = {"version":1, "sources":{skip: {"retry_at":2**40}}, "pending":[]}
        with tempfile.TemporaryDirectory() as tmp, patch("monitor.time.sleep"), \
                patch("monitor.observe_source",return_value=snapshot) as observe, \
                patch("probe_report.publish") as report, patch("builtins.print") as log:
            path = Path(tmp)/"s"
            monitor.state_store.save(path, state, sources)
            original = path.read_bytes()
            for probe in (False, True):
                observe.reset_mock()
                self.assertFalse(monitor.run(path, True, True, mode="legal", ci_probe=probe))
                self.assertEqual(observe.call_count,7)
                self.assertNotIn(skip, [c.args[0]["id"] for c in observe.call_args_list])
                log.assert_any_call("Legal coverage: 7/8 verified; 0 failed; 1 skipped")
            self.assertEqual(report.call_args.args[1][skip], ("deferred", "server-cooldown"))
            self.assertEqual(path.read_bytes(), original)

    def test_retained_fingerprint_is_not_current_coverage(self):
        doc = self.docs[0]
        record = {"checked_at":100, "last_success":100, "baseline":{
            "document_sha256":"a"*64, "blocks":[]}}
        for now, changes, expected in (
                (101, {}, 1), (101, {"last_success":99}, 0),
                (101, {"incident":"network"}, 0), (101, {"retry_at":150}, 0),
                (100 + 7 * 3600 + 1, {}, 0)):
            state = {"sources": {doc["id"]: dict(record, **changes)}, "pending":[]}
            report = operations.report(state,[doc],now)
            self.assertEqual(report["legal_coverage"]["confirmed"],1)
            self.assertEqual(report["legal_coverage"]["currently_verified"], expected)
        self.assertIn("Проверка просрочена", ops_cli.markdown(report,{},0).decode())

    def test_scheduled_music_priority_only_reorders_ordinary_vk_slots(self):
        normal = [d for d in self.docs if not d["id"].startswith("vk-music-")]
        music = [d for d in self.docs if d["id"].startswith("vk-music-")]
        other = {"id":"test-api","kind":"api"}
        now = 1800000000
        for pinned in ({"checked_at":now-8*3600}, {"failure_count":1}, {"candidate":{"version":1}}):
            selected = [normal[0],other,normal[1],*music]
            monitor.order_legal_probes(selected, {normal[0]["id"]:pinned}, now)
            self.assertEqual(selected, [normal[0],other,*music,normal[1]])
        selected = [*normal,other,*music]
        monitor.order_legal_probes(selected, {}, now)
        self.assertEqual(selected, [*music[:2],other,*music[2:],*normal])
