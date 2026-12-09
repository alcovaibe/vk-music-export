import json
import re
import unittest
from pathlib import Path
from unittest.mock import patch

import contracts
import monitor
import state_store


class ContractTests(unittest.TestCase):
    def test_registry_matches_client(self):
        base = monitor.ROOT.parents[1] / "app/src/main/java/app/alcovaibe/vkmusicexport/music"
        # Include the central method allowlist and the actual transport/auth call sites.
        names = set()
        for filename in ("NativeProtocol.kt", "VkAudioClient.kt", "DeviceAuth.kt", "ArtistLoadingFailure.kt"):
            names.update(re.findall(r'"((?:audio|catalog|auth|users|friends|execute)\.[A-Za-z][A-Za-z0-9]*)"',
                                    (base / filename).read_text()))
        entries = contracts.registry()
        self.assertEqual(names, {r["method"] for r in entries})
        self.assertEqual(len(entries), len(names))
        sources = monitor.load_config()
        probes = {s["method"] for s in sources if s["kind"] == "api_read"}
        self.assertEqual(probes | {"users.get"}, {r["method"] for r in entries if r["mode"] == "read"})
        for source in sources:
            if source["kind"] == "api_read":
                self.assertEqual(source["url"], "https://api.vk.com/method/" + source["method"] + "?v=5.199")

    def test_public_probe_does_not_store_values(self):
        source = {"kind": "api_read", "method": "audio.get"}
        raw = b'{"error":{"error_code":15,"error_msg":"private","request_params":[{"value":"secret"}]}}'
        result = monitor.normalize("api_read", raw, source)
        state_store.snapshot(result, "api_read")
        self.assertNotIn("secret", str(result))
        for body in (b'{"response":[1]}', b'{"error":{"error_code":6}}', b'{"error":{"error_code":14}}'):
            with self.assertRaises(monitor.Unavailable):
                monitor.normalize("api_read", body, source)

    def test_contract_diff_and_prose(self):
        source = {"kind": "contract_schema", "namespace": "users"}
        def schema(required=False, prose="one", name="users.get"):
            return {"methods": [{"name": name, "description": prose,
                                 "parameters": [{"name":"user_ids", "type":"string", "required":required}],
                                 "responses": {"response":{"$ref":"response"}}}]}
        old = contracts.normalize("contract_schema", schema(), source)
        self.assertEqual(old, contracts.normalize("contract_schema", schema(prose="two"), source))
        new = contracts.normalize("contract_schema", schema(required=True), source)
        state_store.snapshot(new, "contract_schema")
        detail = contracts.classify(source, old, new)
        self.assertIn("API_CONTRACT_CHANGED", detail)
        self.assertIn("param/users.get/user_ids", detail)
        self.assertIn("VkAudioClient.kt", detail)
        absent = contracts.normalize("contract_schema", schema(name="users.other"), source)
        self.assertIn("API_REMOVED", contracts.classify(source, new, absent))
        self.assertIn("API_ADDED", contracts.classify(source, absent, new))

    def test_sdk_tree_and_releases(self):
        tree = {"tree": [{"type":"blob", "path":"CHANGELOG.md", "sha":"a"*40},
                         {"type":"blob", "path":"src/auth/client.ts", "sha":"b"*40},
                         {"type":"blob", "path":"docs/generated.html", "sha":"c"*40}]}
        result = contracts.normalize("sdk_tree", tree, {})
        self.assertEqual(set(result), {"CHANGELOG.md","src/auth/client.ts"})
        state_store.snapshot(result, "sdk_tree")
        with self.assertRaises(ValueError):
            contracts.normalize("sdk_tree", {**tree, "truncated":True}, {})
        empty = contracts.normalize("sdk_releases", [], {})
        release = contracts.normalize("sdk_releases", [{"id":1,"tag_name":"v1","body":"release"}], {})
        state_store.snapshot(empty, "sdk_releases")
        state_store.snapshot(release, "sdk_releases")
        self.assertNotEqual(empty, release)
        self.assertNotIn("v1", str(release))

    def test_classification_survives_confirmation(self):
        source = {"kind":"api_read"}
        a = {"error_code":5,"error_fields":["error_code"]}
        b = {"error_code":15,"error_fields":["error_code"]}
        state, _ = monitor.transition({}, a, None, 1, source)
        state, events = monitor.transition(state, b, None, 2, source)
        self.assertEqual(events, [])
        state, events = monitor.transition(state, b, None, 3, source)
        self.assertIn("PUBLIC_API_SIGNAL_CHANGED", events[0][1])
        self.assertIn("5 -> 15", events[0][1])


if __name__ == "__main__":
    unittest.main()
