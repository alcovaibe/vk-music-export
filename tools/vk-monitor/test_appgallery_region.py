"""Public AppGallery detail cards are independent of device eligibility."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import monitor
import operations
import ops_cli
import probe_report
import state_store
import store_versions as stores


class AppGalleryRegionTests(unittest.TestCase):
    def setUp(self):
        self.src = next(s for s in monitor.load_config() if s["id"] == "vk-appgallery-ee")
        self.card = {"package":self.src["package"], "appid":self.src["listing_id"],
                     "versionName":"10.1","btnDisable":6,"nonAdaptType":1}

    def observe(self, cards, extra=None, source=None):
        data = {"rtnCode":0, "layoutData":[
            {"layoutName":"detailhiddencard", "dataList":cards},
            {"layoutName":"suggestions", "dataList":[{"list":[extra or {}]}]}]}
        with patch("store_versions.request",side_effect=[b'"code"',json.dumps(data).encode()]):
            return stores.fetch_catalog(source or self.src)

    def test_ignore_unrelated_zone_and_recommended_versions(self):
        other = dict(self.card, ZONE="1041", countryCode="LT",versionName="11")
        with patch("builtins.print") as log:
            snap = self.observe([dict(self.card,downurl="private",btnDisable="private")],other)
        self.assertIn("country-echo=missing",str(log.call_args))
        self.assertNotIn("private",str(log.call_args)+str(snap))
        self.assertEqual(snap,{"listing":"listed","version":"10.1",
                               "appgallery":{"country_echo":"","nonAdaptType":1}})
        self.assertEqual(probe_report.classify(self.src,snap),("experimental","card-observed-region-unverified"))

    def test_recommendation_cannot_replace_missing_or_wrong_detail_card(self):
        for cards in ([],[dict(self.card,package="other")],[dict(self.card,appid="other")],
                      [self.card,self.card],[self.card,dict(self.card,versionName=None)]):
            with self.assertRaises(stores.StoreUnavailable):
                self.observe(cards,self.card)

    def test_conflicting_regions_rejected_before_baselining(self):
        mismatched = {"listing":"listed","version":"10.1","appgallery":{"country_echo":"LT"}}
        self.assertEqual(probe_report.classify(self.src,mismatched),("unverified","store-region-unverified"))
        self.assertEqual(probe_report.classify(self.src,{"listing":"not-listed"})[0],"unverified")
        with self.assertRaisesRegex(stores.StoreUnavailable,"store-region-unverified"):
            self.observe([dict(self.card,regionCode="LT",countryCode="EE")])
        with patch("store_versions.request") as request:
            with self.assertRaisesRegex(stores.StoreUnavailable,"store-region-unverified"):
                stores.fetch_catalog(dict(self.src,zone="LT"))
            request.assert_not_called()

    def test_country_echo_does_not_establish_installability(self):
        snap = self.observe([dict(self.card,countryCode="EE")])
        state = {"sources":{self.src["id"]:{"baseline":snap,"checked_at":100,"last_success":100}},"pending":[]}
        r = operations.report(state,[self.src],100)
        row = r["sources"][0]
        self.assertTrue(row["card_observed"])
        self.assertEqual(row["appgallery"],{"country_echo":"EE","btnDisable":6,"nonAdaptType":1})
        self.assertEqual(probe_report.classify(self.src,snap),("experimental","card-observed-country-match"))
        self.assertFalse(row["region_verified"])
        self.assertEqual(row["listing"],"")
        self.assertEqual(r["coverage"]["verified"],0)
        rendered = ops_cli.markdown(r,{},0).decode()
        self.assertIn("1 из 1",rendered)
        self.assertNotIn("Есть в каталоге",rendered)
        self.assertIn("| EE | EE | 10.1 | 6 | 1 |",rendered)
        state["sources"][self.src["id"]]["failure"]="network"
        r = operations.report(state,[self.src],101)
        self.assertFalse(r["sources"][0]["card_observed"])
        self.assertNotIn("appgallery",r["sources"][0])

    def test_strict_boundaries_on_regional_evidence(self):
        for value in (True, -1, 100, "6", 1.5, None):
            with self.subTest(value=value):
                snap = self.observe([dict(self.card,btnDisable=value,nonAdaptType=0)])
                self.assertEqual(snap["appgallery"],{"country_echo":"","nonAdaptType":0})
                with self.assertRaises(ValueError):
                    state_store.snapshot(dict(snap,appgallery={"country_echo":"","btnDisable":value}),"store_catalog")
        for info in (None, {}, {"country_echo":"invalid"}, {"country_echo":"","download":"private"}):
            with self.assertRaises(ValueError):
                state_store.snapshot(dict(snap,appgallery=info),"store_catalog")
        with self.assertRaises(ValueError):
            state_store.snapshot({"version":"1","appgallery":{"country_echo":""}},"store")

    def test_state_upgrade_and_region_isolation(self):
        old = {"listing":"listed","version":"10.1"}
        state = {"version":1,"sources":{self.src["id"]:{"baseline":old,"checked_at":100,"last_success":100}},"pending":[]}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"state.json"
            state_store.save(path,state,[self.src])
            self.assertNotIn("appgallery",operations.report(state,[self.src],100)["sources"][0])
            response = self.observe([dict(self.card,regionCode="EE",btnDisable=0,nonAdaptType=0)])
            with patch("monitor.load_config",return_value=[self.src]), patch("monitor.observe_source",return_value=response):
                monitor.run(path,True,False)
            saved = state_store.load(path,[self.src])
            self.assertEqual(saved["pending"],[])
            self.assertEqual(saved["sources"][self.src["id"]]["baseline"],response)
            for other in (dict(self.src,region="LT"),dict(self.src,store="apple"),dict(self.src,scope="requested-country")):
                with self.assertRaises(ValueError):
                    state_store.load(path,[other])
            # The regional detail is diagnostic-only. Removing it for rollback
            # must leave the pre-upgrade release snapshot intact.
            baseline = saved["sources"][self.src["id"]]["baseline"]
            baseline.pop("appgallery")
            self.assertEqual(baseline,old)

    def test_region_differences_visible_without_installability_claim(self):
        second = dict(self.src, id="vk-appgallery-by", zone="BY", region="BY")
        source_rows = [self.src, second]
        snapshots = [self.observe([self.card]), self.observe([dict(self.card,btnDisable=0,nonAdaptType=0)],source=second)]
        state = {"sources": {s["id"]:{"baseline":b,"last_success":100,"checked_at":100}
                             for s,b in zip(source_rows,snapshots)}, "pending":[]}
        report = operations.report(state,source_rows,100)
        rendered = ops_cli.markdown(report,{},0).decode()
        self.assertIn("| EE | — | 10.1 | 6 | 1 |", rendered)
        self.assertIn("| BY | — | 10.1 | 0 | 0 |", rendered)
        self.assertEqual(report["coverage"]["verified"],0)
        with patch("builtins.print") as log, patch.dict("os.environ",{"GITHUB_STEP_SUMMARY":""}):
            probe_report.publish(source_rows, {self.src["id"]:probe_report.classify(self.src,snapshots[0]),
                                              second["id"]:probe_report.classify(second,failure="network")})
        self.assertIn("::notice::vk-appgallery-ee: experimental",str(log.call_args_list))
        self.assertIn("::warning::vk-appgallery-by: unverified",str(log.call_args_list))

    def test_transient_store_failure_retains_history_without_current_flags(self):
        with tempfile.TemporaryDirectory() as tmp, patch("monitor.load_config",return_value=[self.src]):
            path = Path(tmp)/"state.json"
            snap = self.observe([self.card])
            with patch("monitor.observe_source", side_effect=[snap, stores.StoreUnavailable("network")]):
                monitor.run(path, True, False)
                good = state_store.load(path, [self.src])["sources"][self.src["id"]]
                monitor.run(path, True, False)
            state = state_store.load(path, [self.src])
            record = state["sources"][self.src["id"]]
            self.assertEqual(record["last_success"], good["last_success"])
            self.assertEqual(record["baseline"], snap)
            self.assertEqual(state["pending"], [])
            row = operations.report(state, [self.src], record["checked_at"])["sources"][0]
            self.assertEqual(row["status"], "error")
            self.assertFalse(row["card_observed"])
            self.assertNotIn("appgallery", row)
