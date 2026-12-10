"""GetApps identity, release evidence and existing notification semantics."""
import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import monitor
import operations
import probe_report
import state_store
import store_versions as stores


def listing(package="com.vkontakte.android", listing_id="43251"):
    return {"app": {"appId": listing_id, "packageName": package,
                    "versionName": "10.0", "versionCode": 62291,
                    "apkSize": 209797567, "updateTime": 1796102905750,
                    "developerName": "Example publisher", "changeLog": "Release notes",
                    "downloadCount": 15000000, "ratingScore": 4.9,
                    "introduction": "Unrelated version 99.0"}}


def parse(data, enrich=True):
    return stores.getapps_version(json.dumps(data).encode(), "com.vkontakte.android", "43251", enrich)


class GetAppsTests(unittest.TestCase):
    def setUp(self):
        self.sources = [s for s in monitor.load_config() if s.get("store") == "xiaomi-getapps"]

    def test_exact_primary_cards_for_both_official_packages(self):
        self.assertEqual({(s["package"], s["listing_id"]) for s in self.sources},
                         {("com.vkontakte.android", "43251"), ("com.uma.musicvk", "1644302")})
        for source in self.sources:
            data = listing(source["package"], source["listing_id"])
            result = stores.getapps_version(json.dumps(data), source["package"], source["listing_id"], True)
            self.assertEqual(result["version"], "10.0")
            self.assertEqual(result["version_code"], 62291)
            self.assertEqual(result["size_bytes"], 209797567)
            self.assertEqual(result["updated_date"], "2026-12-01")
            self.assertNotIn("Example publisher", str(result))
            self.assertNotIn("Release notes", str(result))
            state_store.snapshot(result, "store")

    def test_package_mismatch_cannot_use_recommendations(self):
        data = listing("com.other.app")
        data["recommendations"] = [listing()["app"]]
        with self.assertRaisesRegex(stores.StoreUnavailable, "store-package-mismatch"):
            parse(data)

    def test_wrong_or_missing_listing_identity_is_unverified(self):
        for app_id in (None, "999", "", True, 43251.0):
            data = listing(listing_id=app_id)
            with self.subTest(app_id=app_id), self.assertRaisesRegex(stores.StoreUnavailable, "store-listing-unverifiable"):
                parse(data)
        self.assertEqual(parse(listing(listing_id=43251))["version"], "10.0")

    def test_empty_error_and_html_envelopes_never_claim_removal(self):
        for data in ({}, {"app": None}, {"app": []}, [],
                     {"error": "denied", "recommendations": [listing()["app"]]}):
            with self.subTest(data=data), self.assertRaisesRegex(stores.StoreUnavailable, "store-listing-unverifiable"):
                parse(data)
        with self.assertRaisesRegex(stores.StoreUnavailable, "store-invalid-json"):
            stores.getapps_version(b"<html>captcha Version 99.0</html>", "com.vkontakte.android", "43251")

    def test_placeholder_or_invalid_versions_are_not_release_evidence(self):
        for version in (None, "", "0", "unknown", "10.0\n@owner", 10.0):
            data = listing()
            data["app"]["versionName"] = version
            with self.subTest(version=version), self.assertRaises(stores.StoreUnavailable):
                parse(data)

    def test_optional_values_are_sanitized_and_volatile_fields_ignored(self):
        original = listing()
        expected = parse(original)
        changed = copy.deepcopy(original)
        changed["app"].update(downloadCount=999, ratingScore=1, introduction="changed", icon="other")
        self.assertEqual(parse(changed), expected)
        self.assertEqual(original, listing())
        self.assertEqual(parse(original, enrich=False), {"version": "10.0"})

    def test_invalid_optional_values_and_seconds_do_not_create_dates(self):
        for timestamp in (None, True, 1796102905, "not-a-date", 2**53-1):
            data = listing()
            data["app"].update(updateTime=timestamp, versionCode=-1, apkSize=False)
            result = parse(data)
            self.assertEqual(result["version"], "10.0")
            self.assertNotIn("updated_date", result)
            self.assertNotIn("version_code", result)
            self.assertNotIn("size_bytes", result)
            state_store.snapshot(result, "store")

    @patch("store_versions.request")
    def test_read_only_request_uses_fixed_official_endpoint(self, request):
        for source in self.sources:
            request.return_value = json.dumps(listing(source["package"], source["listing_id"])).encode()
            self.assertEqual(stores.fetch_version(source)["version"], "10.0")
            self.assertEqual(request.call_args.args,
                             ("https://global.app.mi.com/intl/web/api/app?packageName=" + source["package"],))
            self.assertEqual(request.call_args.kwargs, {})
        self.assertEqual(request.call_count, 2)

    @patch("store_versions.request", side_effect=stores.StoreUnavailable("http-429"))
    def test_rate_limit_failure_is_not_a_version_or_removal(self, request):
        with self.assertRaisesRegex(stores.StoreUnavailable, "http-429"):
            stores.fetch_version(self.sources[0])
        self.assertEqual(request.call_count, 1)
        self.assertEqual(probe_report.classify(self.sources[0], failure="http-429"), ("unverified", "http-429"))

    def test_first_observation_silent_and_changes_require_confirmation(self):
        source = self.sources[0]
        first = parse(listing())
        state, events = monitor.transition({}, first, None, 100, source)
        self.assertEqual(events, [])
        changed = {**first, "version": "10.1", "version_code": 62292}
        state, events = monitor.transition(state, changed, None, 200, source)
        self.assertEqual(events, [])
        self.assertEqual(state["baseline"], first)
        self.assertEqual(operations.interval(source, state), 30)
        state, events = monitor.transition(state, changed, None, 300, source)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0][0], "change")
        self.assertIn("APP_UPDATE", events[0][1])
        self.assertEqual(monitor.transition(state, changed, None, 400, source)[1], [])

    def test_same_version_build_and_rollback_are_distinguished(self):
        source = self.sources[0]
        first = parse(listing())
        state, _ = monitor.transition({}, first, None, 100, source)
        for build, category in ((62292, "APP_BUILD_CHANGED"), (62290, "APP_ROLLBACK")):
            changed = {**first, "version_code": build}
            state, events = monitor.transition(state, changed, None, 200, source)
            self.assertEqual(events, [])
            state, events = monitor.transition(state, changed, None, 300, source)
            self.assertIn(category, events[0][1])

    def test_real_probe_failures_keep_baseline_and_recover_existing_incident(self):
        source = self.sources[0]
        first = parse(listing())
        state, _ = monitor.transition({}, first, None, 100, source)
        state, events = monitor.transition(state, None, "store-listing-unverifiable", 200, source)
        self.assertEqual(events, [])
        state, events = monitor.transition(state, None, "store-listing-unverifiable", 300, source)
        self.assertEqual(events, [("availability", "store-listing-unverifiable")])
        self.assertEqual(state["baseline"], first)
        state, events = monitor.transition(state, first, None, 400, source)
        self.assertEqual(events[0][0], "recovery")
        self.assertEqual(state["baseline"], first)

    def test_dry_run_has_no_state_or_issue_side_effects(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.json"
            def response(url):
                source = next(s for s in self.sources if url.endswith(s["package"]))
                return json.dumps(listing(source["package"], source["listing_id"])).encode()
            with patch("monitor.load_config", return_value=self.sources), patch("store_versions.request", side_effect=response), patch("monitor.notify") as notify:
                self.assertTrue(monitor.run(path, True, True))
                notify.assert_not_called()
            self.assertFalse(path.exists())


if __name__ == "__main__":
    unittest.main()
