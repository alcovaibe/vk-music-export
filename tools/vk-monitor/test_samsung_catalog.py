"""Samsung ambiguous responses must never become app release baselines."""
import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import monitor
import operations
import probe_report
import state_store
import store_versions

NOW = 1800000000


def source(kind="store_catalog"):
    return {"id":"vk-galaxy-test","kind":kind,"store":"galaxy-store",
            "package":"com.vkontakte.android","country_code":"EST","region":"EE",
            "scope":"requested-country","minutes":720,"severity":"medium","component":"VK",
            "url":"https://galaxystore.samsung.com/detail/com.vkontakte.android?cntyCd=EST"}


def unknown(code="9901", text="unverified public response"):
    import store_metadata
    return {"listing":"unresolved","catalog_error":code,"catalog_message_sha256":store_metadata.text_hash(text)}


class SamsungCatalogTests(unittest.TestCase):
    def test_repeated_unknown_never_initializes_release_baseline_or_event(self):
        record={}
        for i in range(1,5):
            record,events=monitor.transition(record,unknown("9901" if i%2 else "9904"),None,NOW+i,source())
            self.assertEqual(events,[])
            self.assertNotIn("baseline",record)
            self.assertNotIn("candidate",record)
            self.assertNotIn("last_success",record)
            self.assertNotIn("failure_count",record)
            self.assertIn("unresolved",record["failure"])

    def test_trusted_baseline_is_preserved_and_change_confirmation_restarts(self):
        baseline={"listing":"listed","version":"10.1","version_code":100}
        record={"baseline":baseline,"last_success":NOW-50,"stable_since":NOW-100,
                "sequence":7,"candidate":{"listing":"listed","version":"10.2"}}
        saved=copy.deepcopy(record)
        degraded,events=monitor.transition(record,unknown(),None,NOW,source())
        self.assertEqual(record,saved)
        self.assertEqual(events,[])
        self.assertEqual(degraded["baseline"],baseline)
        self.assertEqual(degraded["last_success"],NOW-50)
        self.assertEqual(degraded["stable_since"],NOW-100)
        self.assertEqual(degraded["sequence"],7)
        self.assertNotIn("candidate",degraded)
        changed={"listing":"listed","version":"10.2","version_code":101}
        candidate,events=monitor.transition(degraded,changed,None,NOW+1,source())
        self.assertEqual(events,[])
        confirmed,events=monitor.transition(candidate,changed,None,NOW+2,source())
        self.assertEqual(confirmed["baseline"],changed)
        self.assertEqual(len(events),1)
        self.assertIn("APP_UPDATE",events[0][1])

    def test_unknown_does_not_close_an_existing_availability_incident(self):
        record={"baseline":{"listing":"not-listed"},"incident":"network","failure":"network","failure_count":2,"last_success":NOW-50}
        degraded,events=monitor.transition(record,unknown(),None,NOW,source())
        self.assertEqual(events,[])
        self.assertEqual(degraded["incident"],"network")
        self.assertEqual(operations.interval(source(),degraded),360)
        restored,events=monitor.transition(degraded,{"listing":"not-listed"},None,NOW+1,source())
        self.assertEqual([kind for kind,_ in events],["recovery"])
        self.assertNotIn("incident",restored)

    def test_legacy_unknown_baseline_reinitializes_without_app_change(self):
        record={"baseline":unknown(),"last_success":NOW-10,"sequence":4}
        restored,events=monitor.transition(record,{"listing":"listed","version":"10.1"},None,NOW,source())
        self.assertEqual(events,[])
        self.assertEqual(restored["baseline"],{"listing":"listed","version":"10.1"})
        self.assertEqual(restored["sequence"],4)

    def test_legacy_unknown_candidates_do_not_get_confirmation_priority(self):
        record={"checked_at":NOW,"candidate":unknown()}
        self.assertEqual(operations.interval(source(),record),720)
        record["baseline"]={"listing":"listed","version":"10.1"}
        report=operations.report({"version":1,"sources":{"vk-galaxy-test":record},"pending":[]},[source()],NOW)
        self.assertEqual(report["sources"][0]["status"],"unresolved")
        self.assertEqual(report["coverage"]["verified"],0)

    def test_unknown_is_visible_without_updating_success_or_losing_pending_events(self):
        s=source()
        baseline={"listing":"listed","version":"10.1"}
        state={"version":1,"sources":{s["id"]:{"baseline":baseline,"checked_at":NOW-100,"last_success":NOW-100,"sequence":1}},
               "pending":[{"id":"a"*64,"source":s["id"],"kind":"change","detail":"Earlier app change","observed_at":NOW-100}]}
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/"state.json"
            state_store.save(path,state,[s])
            with patch("monitor.load_config",return_value=[s]),patch("monitor.time.time",return_value=NOW),patch("monitor.observe_source",return_value=unknown()):
                self.assertFalse(monitor.run(path,True,False))
            result=state_store.load(path,[s])
            self.assertEqual(result["pending"],state["pending"])
            self.assertEqual(result["sources"][s["id"]]["baseline"],baseline)
            self.assertEqual(result["sources"][s["id"]]["last_success"],NOW-100)
            report=operations.report(result,[s],NOW)
            self.assertEqual(report["sources"][0]["status"],"unresolved")
            self.assertEqual(report["sources"][0]["catalog_error"],"9901")
            self.assertEqual(report["coverage"]["verified"],0)
            self.assertEqual(result["ops"]["runs"][-1]["counts"]["changes"],0)

    def test_main_version_source_recognizes_unknown_code_and_country(self):
        s=source("store")
        for code in ("9901","9904"):
            body=json.dumps({"errCode":code,"errMsg":"unverified public response","countryCode":"EST"}).encode()
            with patch("store_versions.request",return_value=body):
                with self.assertRaisesRegex(store_versions.StoreUnavailable,"store-catalog-unresolved-"+code):
                    store_versions.fetch_version(s)
            reason="store-catalog-unresolved-"+code
            result,events=monitor.transition({"baseline":{"version":"10.1"},"last_success":NOW-20},None,reason,NOW,s)
            self.assertEqual(events,[])
            self.assertNotIn("failure_count",result)
            self.assertEqual(result["last_success"],NOW-20)
            self.assertEqual(probe_report.classify(s,failure=reason),("unresolved","catalog-not-verified"))

    def test_conclusive_listing_with_wrong_country_is_rejected(self):
        body=b'{"countryCode":"RUS","DetailMain":{"guid":"com.vkontakte.android","contentBinaryVersion":"10.1"}}'
        with patch("store_versions.request",return_value=body),self.assertRaisesRegex(store_versions.StoreUnavailable,"store-region-unverified"):
            store_versions.fetch_catalog(source())

    def test_experimental_unknown_preserves_last_verified_record(self):
        s={**source(),"scope":"experimental-country"}
        state={"version":1,"sources":{s["id"]:{"baseline":{"listing":"listed","version":"10.1"},"last_success":NOW-100,"checked_at":NOW-100}},"pending":[]}
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/"state.json"
            state_store.save(path,state,[s])
            with patch("monitor.load_config",return_value=[s]),patch("monitor.time.time",return_value=NOW),patch("monitor.observe_source",return_value=unknown()):
                monitor.run(path,True,False)
            record=state_store.load(path,[s])["sources"][s["id"]]
            self.assertEqual(record["baseline"],state["sources"][s["id"]]["baseline"])
            self.assertEqual(record["last_success"],NOW-100)
            self.assertIn("unresolved",record["failure"])
            self.assertEqual(probe_report.classify(s,unknown()),("unresolved","catalog-not-verified"))

    def test_main_russian_country_alias_and_version_metadata_are_preserved(self):
        body=b'{"countryCode":"RU","DetailMain":{"guid":"com.vkontakte.android","contentBinaryVersion":"10.1","contentBinaryVersionCode":101}}'
        s={k:v for k,v in source("store").items() if k not in {"country_code","region"}}
        with patch("store_versions.request",return_value=body):
            self.assertEqual(store_versions.fetch_version(s),{"version":"10.1"})
            self.assertEqual(store_versions.fetch_version({**s,"metadata":True}),{"version":"10.1","version_code":101})

    def test_unknown_codes_bad_envelopes_and_real_failures_remain_errors(self):
        for data in ({"countryCode":"EST","errCode":"9901","errMsg":""},
                     {"countryCode":"RUS","errCode":"9901","errMsg":"unverified"},
                     {"countryCode":["EST"],"errCode":"9901","errMsg":"unverified"},
                     {"countryCode":"EST","errCode":"9910","errMsg":"unverified"}):
            with self.subTest(data=data),patch("store_versions.request",return_value=json.dumps(data)):
                with self.assertRaises(store_versions.StoreUnavailable):
                    store_versions.fetch_catalog(source())
        record={}
        for i in (1,2):
            record,events=monitor.transition(record,None,"network",NOW+i,source())
        self.assertEqual(events,[("availability","network")])
        self.assertEqual(probe_report.classify(source(),failure="probe-internal-error"),("internal-error","probe-internal-error"))

    def test_legacy_unverified_timestamps_do_not_count_as_success(self):
        for field in ("baseline","candidate"):
            record={field:unknown(),"last_success":NOW-10,"checked_at":NOW-10}
            report=operations.report({"version":1,"sources":{"vk-galaxy-test":record},"pending":[]},[source()],NOW)
            self.assertEqual(report["sources"][0]["last_success"],0)
            migrated,events=monitor.transition(record,unknown(),None,NOW,source())
            self.assertEqual(events,[])
            self.assertNotIn("last_success",migrated)

    def test_diagnostics_do_not_print_free_form_samsung_messages(self):
        import contextlib
        import io
        import store_metadata
        body=json.dumps({"countryCode":"EST","errCode":"9901","errMsg":"untrusted @mention PRIVATE_TEXT"})
        log=io.StringIO()
        with patch("store_versions.request",return_value=body),contextlib.redirect_stdout(log):
            observed=store_versions.fetch_catalog(source())
            record,events=monitor.transition({},observed,None,NOW,source())
        self.assertNotIn("PRIVATE_TEXT",log.getvalue())
        self.assertNotIn("@mention",str(record))
        self.assertEqual(events,[])
        with self.assertRaises(ValueError):
            store_metadata.describe({},observed)

    def test_experimental_network_failure_preserves_baseline_without_issues(self):
        s={**source(),"scope":"experimental-country"}
        record={"baseline":{"listing":"listed","version":"10.1"},"checked_at":NOW-100,"last_success":NOW-100,"sequence":3}
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/"state.json"
            state_store.save(path,{"version":1,"sources":{s["id"]:record},"pending":[]},[s])
            with patch("monitor.load_config",return_value=[s]),patch("monitor.time.time",return_value=NOW),patch("monitor.observe_source",side_effect=store_versions.StoreUnavailable("network")):
                monitor.run(path,True,False)
                monitor.run(path,True,False)
            updated=state_store.load(path,[s])
            self.assertEqual(updated["pending"],[])
            self.assertEqual(updated["sources"][s["id"]]["baseline"],record["baseline"])
            self.assertEqual(updated["sources"][s["id"]]["last_success"],record["last_success"])
            self.assertEqual(updated["sources"][s["id"]]["sequence"],3)
