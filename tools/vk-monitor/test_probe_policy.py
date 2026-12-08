import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import monitor
import probe_report
import state_store
import operations


class ProbePolicyTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.state=self.root/"state.json"
        self.summary=self.root/"summary.md"
        self.sources=[
            {"id":"test-a","kind":"html","url":"https://example.com/a","minutes":60,"severity":"high","component":"A"},
            {"id":"test-b","kind":"html","url":"https://example.com/b","minutes":60,"severity":"high","component":"B"},
        ]
        self.snapshot={"text_sha256":"a"*64}

    def run_ci(self,effects,sources=None):
        with patch("monitor.load_config",return_value=sources if sources is not None else self.sources), patch("monitor.observe_source",side_effect=effects), patch.dict(os.environ,{"GITHUB_STEP_SUMMARY":str(self.summary)}):
            return monitor.run(self.state,True,True,ci_probe=True)

    def test_upstream_redirect_report_not_code_failure(self):
        self.assertFalse(self.run_ci([monitor.Unavailable("legal-document-redirect"),self.snapshot]))
        text=self.summary.read_text()
        self.assertIn("1/2",text)
        self.assertIn("| test-a | unverified | legal-document-redirect |",text)
        self.assertIn("| test-b | verified | - |",text)
        self.assertFalse(self.state.exists())

    def test_unexpected_error_remains_failure(self):
        for error in (TypeError("unexpected"),monitor.Unavailable("unknown-error"),monitor.Unavailable("legal-browser-session-failed"),monitor.Unavailable("legal-browser-unavailable")):
            with self.subTest(error=error):
                with self.assertRaisesRegex(RuntimeError,"Internal monitor"):
                    self.run_ci([error,self.snapshot])
        self.assertFalse(self.state.exists())

    def test_invalid_snapshot_remains_failure(self):
        with self.assertRaisesRegex(RuntimeError,"Internal monitor"):
            self.run_ci([{"invalid":True},self.snapshot])

    def test_experimental_internal_failure_not_hidden(self):
        sources=[{**self.sources[0],"scope":"experimental-zone"},self.sources[1]]
        with self.assertRaisesRegex(RuntimeError,"Internal monitor"):
            self.run_ci([ValueError("unexpected"),self.snapshot],sources)

    def test_strict_audit_still_returns_failure(self):
        with patch("monitor.load_config",return_value=self.sources),patch("monitor.observe_source",side_effect=[monitor.Unavailable("http-403"),self.snapshot]):
            self.assertFalse(monitor.run(self.state,True,True))

    def test_deferred_is_not_verified(self):
        state_store.save(self.state,{"version":1,"sources":{"test-a":{"retry_at":2**40}},"pending":[]},self.sources)
        self.assertFalse(self.run_ci([self.snapshot]))
        self.assertIn("| test-a | deferred | server-cooldown |",self.summary.read_text())

    def test_zero_coverage_not_claimed_as_verified(self):
        self.assertFalse(self.run_ci([monitor.Unavailable("network"),monitor.Unavailable("network")]))
        self.assertIn("0/2",self.summary.read_text())

    def test_report_requires_every_source(self):
        with self.assertRaisesRegex(RuntimeError,"Incomplete"):
            probe_report.publish(self.sources,{"test-a":("verified","")})

    def test_dashboard_separates_legal_coverage(self):
        sources=[{**self.sources[0],"kind":"legal"}]
        state={"version":1,"sources":{"test-a":{"checked_at":100,"failure":"legal-document-redirect"}},"pending":[]}
        result=operations.report(state,sources,100)
        self.assertEqual(result["legal_coverage"],{"total":1,"confirmed":0,"currently_verified":0,"failed":1})
