import json
import unittest
from unittest.mock import patch
import monitor
import state_store
import store_metadata as meta
import store_versions as stores


class MetadataTests(unittest.TestCase):
    def test_rustore_optional_fields(self):
        item = {"packageName":"com.uma.musicvk","versionName":"8.54","versionCode":123,
                "fileSize":1000,"minSdkVersion":29,"targetSdkVersion":35,
                "appVerUpdatedAt":"2026-12-02T10:20:30Z","companyName":"VK","whatsNew":"Fixes"}
        result = stores.rustore_metadata_version(json.dumps({"code":"OK","body":item}),item["packageName"],True)
        self.assertEqual(result["version_code"],123)
        self.assertEqual(result["min_sdk"],29)
        self.assertEqual(result["updated_date"],"2026-12-02")
        self.assertNotIn("Fixes",str(result))
        state_store.snapshot(result,"store")

    def test_same_version_build_and_missing_fields(self):
        source = {"kind":"store"}
        a = {"version":"8.54","version_code":123}
        b = {"version":"8.54","version_code":124}
        state,_ = monitor.transition({},a,None,1,source)
        state,events = monitor.transition(state,{"version":"8.54"},None,2,source)
        self.assertEqual(events,[])
        self.assertEqual(state["baseline"],a)
        state,events = monitor.transition(state,b,None,3,source)
        self.assertEqual(events,[])
        state,events = monitor.transition(state,b,None,4,source)
        self.assertIn("APP_BUILD_CHANGED",events[0][1])
        self.assertIn("APP_ROLLBACK",meta.describe(b,a))

    def test_optional_coverage_not_change(self):
        state,_ = monitor.transition({},{"version":"1"},None,1,{"kind":"store"})
        state,events = monitor.transition(state,{"version":"1","min_sdk":29},None,2,{"kind":"store"})
        self.assertEqual(events,[])
        self.assertEqual(state["baseline"]["min_sdk"],29)

    def test_apple_lookup_and_wrong_id(self):
        self.assertEqual(meta.apple_lookup(b'{"resultCount":0,"results":[]}',1),{"listing":"not-listed"})
        item = {"trackId":1,"wrapperType":"software","version":"2.1","fileSizeBytes":"123",
                "minimumOsVersion":"16.0","releaseNotes":"private test"}
        data = json.dumps({"resultCount":1,"results":[item]})
        result = meta.apple_lookup(data,1)
        self.assertEqual(result["size_bytes"],123)
        self.assertEqual(result["min_os"],"16.0")
        state_store.snapshot(result,"store_catalog")
        with self.assertRaises(ValueError):
            meta.apple_lookup(data,2)

    def test_play_identity_and_date(self):
        html = b'<title>VK Music - Apps on Google Play</title><link rel="canonical" href="https://play.google.com/store/apps/details?id=com.uma.musicvk"><div>Updated on</div><div>Oct 22, 2026</div>'
        self.assertEqual(meta.play_listing(html,"com.uma.musicvk"),{"listing":"listed","updated_date":"2026-10-22"})
        with self.assertRaises(ValueError):
            meta.play_listing(html,"com.vkontakte.android")
        with self.assertRaises(ValueError):
            meta.play_listing(b"<html>captcha</html>","com.uma.musicvk")

    def test_catalog_absence_and_network(self):
        source = {"store":"google-play","url":"https://play.google.com/store/apps/details?id=com.uma.musicvk","package":"com.uma.musicvk"}
        with patch("store_versions.request",side_effect=stores.StoreUnavailable("http-404")):
            self.assertEqual(stores.fetch_catalog(source),{"listing":"not-listed"})
        with patch("store_versions.request",side_effect=stores.StoreUnavailable("http-403")):
            with self.assertRaises(stores.StoreUnavailable):
                stores.fetch_catalog(source)
        self.assertIn("APP_LISTING_RETURNED",meta.describe({"listing":"not-listed"},{"listing":"listed"}))

    def test_invalid_metadata(self):
        for value in ({"version":"1","version_code":True},{"version":"1","updated_date":"2026-02-31"},
                      {"version":"1","release_notes_sha256":"@owner"},{"listing":"not-listed","version":"1"}):
            with self.assertRaises(ValueError):
                state_store.snapshot(value,"store_catalog" if "listing" in value else "store")

    def test_regional_sources(self):
        sources = [s for s in monitor.load_config() if s["kind"] == "store_catalog" and "world_shard" not in s]
        self.assertEqual(len(sources),120)
        self.assertEqual(len({(s["store"],s["package"],s["region"]) for s in sources}),120)



    def test_regional_coverage_and_shards(self):
        sources = monitor.load_config()
        regions = {"AM","AZ","BY","EE","GE","KZ","KG","LV","LT","MD","TJ","TM","UA","UZ"}
        extended = [s for s in sources if "regional_shard" in s]
        self.assertEqual(len(extended),112)
        for store in ("apple","google-play","galaxy-store","appgallery"):
            subset = [s for s in extended if s["store"] == store]
            self.assertEqual({s["region"] for s in subset},regions)
            self.assertEqual(len(subset),28)
        self.assertEqual(sum(len(monitor.select_sources(sources,{},True,regional_shard=i)) for i in range(4)),112)
        self.assertTrue(all(len(monitor.select_sources(sources,{},True,regional_shard=i))==28 for i in range(4)))
        self.assertEqual(len(monitor.select_sources(sources,{"sources":{}},True,regional_budget=12,world_budget=0)),65)
        self.assertEqual(len(monitor.select_sources(sources,{},True,core_only=True)),45)

    def test_galaxy_country_parameter(self):
        source = {"store":"galaxy-store","package":"com.uma.musicvk","country_code":"KAZ","metadata":True}
        with patch("store_versions.request",return_value=b'{"DetailMain":{"contentBinaryVersion":"8.54","guid":"com.uma.musicvk"}}') as request:
            self.assertEqual(stores.fetch_catalog(source),{"listing":"listed","version":"8.54"})
            self.assertTrue(request.call_args.args[0].endswith("cntyCd=KAZ"))

    def test_huawei_zone_parameter(self):
        source = {"store":"appgallery","package":"com.uma.musicvk","listing_id":"C101133225","zone":"BY"}
        with patch("store_versions.request",side_effect=[b'"code"',b'{"rtnCode":0,"data":[{"appid":"C101133225","package":"com.uma.musicvk","versionName":"8.54"}]}']) as request:
            self.assertEqual(stores.fetch_catalog(source),{"listing":"listed","version":"8.54"})
            self.assertIn("zone=BY",request.call_args.args[0])


    def test_galaxy_error_negative_control(self):
        source = {"store":"galaxy-store","package":"com.uma.musicvk","country_code":"EST","region":"EE"}
        err = b'{"countryCode":"EST","errCode":"100","errMsg":"unavailable","errTime":"now"}'
        positive = b'{"countryCode":"EST","DetailMain":{"contentBinaryVersion":"25.0","guid":"com.sec.android.app.sbrowser"}}'
        neg = b'{"countryCode":"EST","errCode":"100","errMsg":"unavailable","errTime":"later"}'
        with patch.dict(stores._galaxy_controls,{},clear=True), patch("store_versions.request",side_effect=[err,positive,neg,err]) as request:
            self.assertEqual(stores.fetch_catalog(source),{"listing":"not-listed"})
            self.assertEqual(stores.fetch_catalog(source),{"listing":"not-listed"})
            self.assertEqual(request.call_count,4)

    def test_galaxy_error_not_masked(self):
        source = {"store":"galaxy-store","package":"com.uma.musicvk","country_code":"EST","region":"EE"}
        err = b'{"countryCode":"EST","errCode":"500","errMsg":"server error"}'
        positive = b'{"countryCode":"EST","DetailMain":{"contentBinaryVersion":"25.0","guid":"com.sec.android.app.sbrowser"}}'
        neg = b'{"countryCode":"EST","errCode":"100","errMsg":"unavailable"}'
        with patch.dict(stores._galaxy_controls,{},clear=True), patch("store_versions.request",side_effect=[err,positive,neg]):
            with self.assertRaises(stores.StoreUnavailable):
                stores.fetch_catalog(source)
        with patch.dict(stores._galaxy_controls,{},clear=True), patch("store_versions.request",side_effect=[err,err]):
            with self.assertRaises(stores.StoreUnavailable):
                stores.fetch_catalog(source)
        with patch("store_versions.request",return_value=b'{"countryCode":"RUS","errCode":"100","errMsg":"unavailable"}'):
            with self.assertRaisesRegex(stores.StoreUnavailable,"store-region-unverified"):
                stores.fetch_catalog(source)


    def test_observed_galaxy_denial_not_absence(self):
        source = {"kind":"store_catalog","store":"galaxy-store","package":"com.uma.musicvk",
                  "country_code":"EST","region":"EE"}
        for code in ("9901", "9904"):
            body = json.dumps({"countryCode":"EST","errCode":code,"errMsg":"unverified response"})
            with patch("store_versions.request",return_value=body) as request:
                result = stores.fetch_catalog(source)
                self.assertEqual(result["listing"],"unresolved")
                self.assertEqual(result["catalog_error"],code)
                request.assert_called_once()
            state_store.snapshot(result,"store_catalog")
            self.assertNotIn("unverified response",str(result))
            state, events = monitor.transition({},result,None,1,source)
            self.assertEqual(events,[])
            self.assertNotIn("baseline",state)
            state, events = monitor.transition(state,result,None,2,source)
            self.assertEqual(events,[])
            self.assertNotIn("baseline",state)
            self.assertNotIn("last_success",state)
            state, events = monitor.transition(state,{"listing":"listed","version":"8.54"},None,3,source)
            self.assertEqual(events,[])
            self.assertEqual(state["baseline"],{"listing":"listed","version":"8.54"})
            state, events = monitor.transition(state,{"listing":"listed","version":"8.54"},None,4,source)
            self.assertEqual(events,[])

    def test_unresolved_catalog_validation(self):
        result = {"listing":"unresolved","catalog_error":"9904","catalog_message_sha256":"a"*64}
        state_store.snapshot(result,"store_catalog")
        for invalid in ({**result,"catalog_error":"500"}, {**result,"version":"9"},
                        {**result,"catalog_message_sha256":"untrusted"},
                        {"listing":"unresolved"}):
            with self.assertRaises(ValueError):
                state_store.snapshot(invalid,"store_catalog")
        with self.assertRaises(ValueError):
            state_store.snapshot(result,"store")

    def test_known_denial_requires_requested_region(self):
        source = {"store":"galaxy-store","package":"com.uma.musicvk","country_code":"EST","region":"EE"}
        with patch("store_versions.request",return_value=b'{"countryCode":"RUS","errCode":"9904","errMsg":"denial"}'):
            with self.assertRaisesRegex(stores.StoreUnavailable,"store-region-unverified"):
                stores.fetch_catalog(source)

    def test_world_google_play_coverage(self):
        sources = monitor.load_config()
        play = [s for s in sources if s.get("store") == "google-play"]
        self.assertEqual(len(play), 498)
        self.assertEqual(len({(s["region"], s["package"]) for s in play}), len(play))
        self.assertEqual({s["region"] for s in play}, set("AD AE AF AG AI AL AM AO AQ AR AS AT AU AW AX AZ BA BB BD BE BF BG BH BI BJ BL BM BN BO BQ BR BS BT BV BW BY BZ CA CC CD CF CG CH CI CK CL CM CN CO CR CU CV CW CX CY CZ DE DJ DK DM DO DZ EC EE EG EH ER ES ET FI FJ FK FM FO FR GA GB GD GE GF GG GH GI GL GM GN GP GQ GR GS GT GU GW GY HK HM HN HR HT HU ID IE IL IM IN IO IQ IR IS IT JE JM JO JP KE KG KH KI KM KN KP KR KW KY KZ LA LB LC LI LK LR LS LT LU LV LY MA MC MD ME MF MG MH MK ML MM MN MO MP MQ MR MS MT MU MV MW MX MY MZ NA NC NE NF NG NI NL NO NP NR NU NZ OM PA PE PF PG PH PK PL PM PN PR PS PT PW PY QA RE RO RS RU RW SA SB SC SD SE SG SH SI SJ SK SL SM SN SO SR SS ST SV SX SY SZ TC TD TF TG TH TJ TK TL TM TN TO TR TT TV TW TZ UA UG UM US UY UZ VA VC VE VG VI VN VU WF WS YE YT ZA ZM ZW".split()))
        self.assertEqual(sum(len(monitor.select_sources(sources, {}, True, world_shard=i)) for i in range(16)), 466)
        self.assertEqual(len(monitor.select_sources(sources, {"sources":{}}, True, regional_budget=12, world_budget=12)), 77)
