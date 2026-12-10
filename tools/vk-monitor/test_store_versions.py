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

    def test_rustore_metadata_exact_package(self):
        for package, ver in (("com.vkontakte.android", "10.1"),
                             ("com.uma.musicvk", "8.54")):
            body = json.dumps({"code": "OK", "body": {"packageName": package,
                               "versionName": ver, "versionCode": 123}}).encode()
            self.assertEqual(stores.rustore_metadata_version(body, package), {"version": ver})
            with self.assertRaises(stores.StoreUnavailable):
                stores.rustore_metadata_version(body, "com.other.app")
        with self.assertRaises(stores.StoreUnavailable):
            stores.rustore_metadata_version(b'{"code":"ERROR"}', "com.vkontakte.android")

    def test_rustore_visible_release_section(self):
        pkg = "com.vkontakte.android"
        html = ('<link rel="canonical" href="https://www.rustore.ru/catalog/app/' + pkg
                + '"><script>Что нового Версия 99.0</script><div>Отзыв: Версия 1.0</div>'
                '<h2>Что нового</h2><span>Версия</span><span>10.1</span><p>4 дек 2026</p>')
        self.assertEqual(stores.rustore_visible_version(html.encode(), pkg), {"version": "10.1"})
        with self.assertRaises(stores.StoreUnavailable):
            stores.rustore_visible_version(html.encode(), "com.uma.musicvk")
        with self.assertRaises(stores.StoreUnavailable):
            stores.rustore_visible_version((html + "<h2>Что нового</h2>Версия 11.0").encode(), pkg)

    @patch("store_versions.request")
    def test_rustore_metadata_fallback(self, request):
        pkg = "com.uma.musicvk"
        url = "https://www.rustore.ru/catalog/app/" + pkg
        source = {"package": pkg, "store": "rustore", "url": url}
        request.side_effect = [stores.StoreUnavailable("http-503"),
                               ('<link rel="canonical" href="' + url +
                                '"><h2>Что нового</h2><div>Версия 8.54</div>').encode()]
        self.assertEqual(stores.fetch_version(source), {"version": "8.54"})
        self.assertEqual(request.call_count, 2)

    @patch("store_versions.request")
    def test_rustore_header_and_missing_identity_fallback(self, request):
        pkg = "com.uma.musicvk"
        url = "https://www.rustore.ru/catalog/app/" + pkg
        source = {"package": pkg, "store": "rustore", "url": url}
        request.side_effect = [
            b'{"code":"OK","body":{"versionName":"99.0"}}',
            ('<link rel="canonical" href="/catalog/app/' + pkg
             + '"><h2>Что нового</h2>8.54').encode()
        ]
        self.assertEqual(stores.fetch_version(source), {"version": "8.54"})
        self.assertEqual(request.call_args_list[0].args[1]["ruStoreVerCode"],
                         stores.RUSTORE_VERSION_CODE)
        self.assertEqual(request.call_count, 2)

    @patch("store_versions.request")
    def test_rustore_explicit_wrong_package_stops(self, request):
        request.return_value = b'{"code":"OK","body":{"packageName":"com.other.app","versionName":"99.0"}}'
        with self.assertRaisesRegex(stores.StoreUnavailable, "store-package-mismatch"):
            stores.fetch_version({"store":"rustore", "package":"com.uma.musicvk",
                                  "url":"https://www.rustore.ru/catalog/app/com.uma.musicvk"})
        self.assertEqual(request.call_count, 1)

    def test_rustore_history_identity_without_canonical(self):
        pkg = "com.uma.musicvk"
        html = ('<h1>VK Музыка: аудиокниги</h1><h2>Что нового</h2>8.54'
                '<a href="/catalog/app/' + pkg + '/versions">История версий</a>')
        self.assertEqual(stores.rustore_visible_version(html.encode(), pkg), {"version": "8.54"})
        with self.assertRaises(stores.StoreUnavailable):
            stores.rustore_visible_version(html.encode(), "com.vkontakte.android")
        with self.assertRaises(stores.StoreUnavailable):
            stores.rustore_visible_version(b"<h1>VK Music</h1>", pkg)

    def test_rustore_conflicting_page_identity(self):
        pkg = "com.uma.musicvk"
        html = ('<link rel="canonical" href="/catalog/app/' + pkg + '">'
                '<meta property="og:url" content="https://www.rustore.ru/catalog/app/com.other.app">'
                '<h2>Что нового</h2>8.54')
        with self.assertRaisesRegex(stores.StoreUnavailable, "store-package-mismatch"):
            stores.rustore_visible_version(html.encode(), pkg)

    @patch("monitor.store_versions.fetch_version", side_effect=stores.StoreUnavailable("network"))
    def test_strict_probe_rejects_unavailable_stores(self, fetch):
        with tempfile.TemporaryDirectory() as tmp, patch("monitor.store_versions.fetch_catalog", return_value={"listing":"listed"}):
            state = Path(tmp) / "state.json"
            self.assertFalse(monitor.run(state, True, True, stores_only=True))
            self.assertFalse(state.exists())
        self.assertEqual(fetch.call_count, 8)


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

    def test_eight_independent_sources(self):
        config = json.loads((monitor.ROOT / "config.json").read_text())
        sources = [s for s in config if s["kind"] == "store"]
        self.assertEqual(len(sources), 8)
        self.assertEqual(len({s["id"] for s in sources}), 8)
        self.assertEqual(len({(s["store"], s["package"]) for s in sources}), 8)

    @patch("monitor.store_versions.fetch_version", return_value={"version": "8.54"})
    @patch("monitor.notify")
    def test_dry_run_does_not_notify_or_write(self, notify, fetch):
        with tempfile.TemporaryDirectory() as tmp, patch("monitor.store_versions.fetch_catalog", return_value={"listing":"listed"}):
            state = Path(tmp) / "state.json"
            monitor.run(state, True, True, stores_only=True)
            self.assertFalse(state.exists())
        self.assertEqual(fetch.call_count, 8)
        notify.assert_not_called()


if __name__ == "__main__":
    unittest.main()
