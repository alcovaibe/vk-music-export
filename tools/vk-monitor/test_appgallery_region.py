"""Public AppGallery detail cards are independent of device eligibility."""
import json
import unittest
from unittest.mock import patch

import monitor
import operations
import ops_cli
import probe_report
import store_versions as stores


class AppGalleryRegionTests(unittest.TestCase):
    def setUp(self):
        self.src = next(s for s in monitor.load_config() if s["id"] == "vk-appgallery-ee")
        self.card = {"package":self.src["package"], "appid":self.src["listing_id"],
                     "versionName":"10.1","btnDisable":6,"nonAdaptType":1}

    def observe(self, cards, extra=None):
        data = {"rtnCode":0, "layoutData":[
            {"layoutName":"detailhiddencard", "dataList":cards},
            {"layoutName":"suggestions", "dataList":[{"list":[extra or {}]}]}]}
        with patch("store_versions.request",side_effect=[b'"code"',json.dumps(data).encode()]):
            return stores.fetch_catalog(self.src)

    def test_ignore_unrelated_zone_and_recommended_versions(self):
        other = dict(self.card, ZONE="1041", countryCode="LT",versionName="11")
        with patch("builtins.print") as log:
            snap = self.observe([dict(self.card,downurl="private",btnDisable="private")],other)
        self.assertIn("country-echo=missing",str(log.call_args))
        self.assertNotIn("private",str(log.call_args)+str(snap))
        self.assertEqual(snap,{"listing":"listed","version":"10.1"})
        self.assertEqual(probe_report.classify(self.src,snap),("experimental","card-observed-region-unverified"))

    def test_recommendation_cannot_replace_missing_or_wrong_detail_card(self):
        for cards in ([],[dict(self.card,package="other")],[dict(self.card,appid="other")],
                      [self.card,self.card]):
            with self.assertRaises(stores.StoreUnavailable):
                self.observe(cards,self.card)

    def test_conflicting_regions_rejected_before_baselining(self):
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
        self.assertFalse(row["region_verified"])
        self.assertEqual(row["listing"],"")
        self.assertEqual(r["coverage"]["verified"],0)
        rendered = ops_cli.markdown(r,{},0).decode()
        self.assertIn("1 из 1",rendered)
        self.assertNotIn("Есть в каталоге",rendered)
        self.assertIn("10.1",rendered)
        state["sources"][self.src["id"]]["failure"]="network"
        r = operations.report(state,[self.src],101)
        self.assertFalse(r["sources"][0]["card_observed"])
