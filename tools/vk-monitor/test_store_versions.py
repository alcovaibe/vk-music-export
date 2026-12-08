import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import monitor
import store_versions as stores


class StoreVersionTests(unittest.TestCase):
    def test_rustore_jsonld(self):
        value = {"@type": "SoftwareApplication", "name": "ВКонтакте: чаты",
                 "softwareVersion": "10.1",
                 "url": "https://www.rustore.ru/catalog/app/com.vkontakte.android"}
        body = ('<script type="application/ld+json">' + json.dumps(value)
                + '</script><p>999 ratings</p>').encode()
        self.assertEqual(stores.rustore_version(body, "com.vkontakte.android"), {"version": "10.1"})
        with self.assertRaises(stores.StoreUnavailable):
            stores.rustore_version(body, "com.uma.musicvk")
        with self.assertRaises(stores.StoreUnavailable):
            stores.rustore_version(b"<html>captcha</html>", "com.vkontakte.android")

    def test_huawei_requires_listing_and_package(self):
        data = {"rtnCode": 0, "data": [{"appid": "C101133225", "package": "com.uma.musicvk",
                                      "versionName": "8.54"}]}
        body = json.dumps(data).encode()
        self.assertEqual(stores.huawei_version(body, "com.uma.musicvk", "C101133225"), {"version": "8.54"})
        with self.assertRaises(stores.StoreUnavailable):
            stores.huawei_version(body, "com.vkontakte.android", "C101133225")
        with self.assertRaises(stores.StoreUnavailable):
            stores.huawei_version(b'{"rtnCode":1002}', "com.uma.musicvk", "C101133225")

    def test_samsung_scoped_version(self):
        body = b'{"DetailMain":{"contentBinaryVersion":"8.54","guid":"com.uma.musicvk"}}'
        self.assertEqual(stores.samsung_version(body, "com.uma.musicvk"), {"version": "8.54"})
        with self.assertRaises(stores.StoreUnavailable):
            stores.samsung_version(body, "com.vkontakte.android")
        with self.assertRaises(stores.StoreUnavailable):
            stores.samsung_version(b'{"DetailMain":{"contentBinaryVersion":null}}', "com.uma.musicvk")

    def test_no_untrusted_version_text(self):
        for value in ("<script>", "1\n@owner", "null", "", None):
            with self.assertRaises(stores.StoreUnavailable):
                stores.version(value)

    def test_confirmed_version_change_includes_old_and_new(self):
        state, _ = monitor.transition({}, {"version": "8.53"}, None, 1)
        state, events = monitor.transition(state, {"version": "8.54"}, None, 2)
        self.assertEqual(events, [])
        state, events = monitor.transition(state, {"version": "8.54"}, None, 3)
        self.assertIn("Previous version: 8.53", events[0][1])
        self.assertIn("Observed version: 8.54", events[0][1])
        self.assertEqual(state["baseline"], {"version": "8.54"})

    def test_six_independent_sources(self):
        config = json.loads((monitor.ROOT / "config.json").read_text())
        sources = [s for s in config if s["kind"] == "store"]
        self.assertEqual(len(sources), 6)
        self.assertEqual(len({s["id"] for s in sources}), 6)
        self.assertEqual(len({(s["store"], s["package"]) for s in sources}), 6)

    @patch("monitor.store_versions.fetch_version", return_value={"version": "8.54"})
    @patch("monitor.notify")
    def test_dry_run_does_not_notify_or_write(self, notify, fetch):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state.json"
            monitor.run(state, True, True, stores_only=True)
            self.assertFalse(state.exists())
        self.assertEqual(fetch.call_count, 6)
        notify.assert_not_called()


if __name__ == "__main__":
    unittest.main()
