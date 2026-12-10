"""Coverage progress, fair queues and bounded automatic batches."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import monitor
import operations as ops
import ops_cli
import state_store

NOW = 1800000000


def source(name, **extra):
    return {"id": name, "kind": "store", "store": "rustore", "minutes": 60,
            "url": "https://example.com/" + name, "severity": "medium", "component": "test", **extra}


class CoverageTests(unittest.TestCase):
    def test_bootstrap_refresh_and_confirmation_each_receive_capacity(self):
        sources = [source(prefix + str(i)) for prefix in ("urgent", "new", "old") for i in range(10)]
        records = {s["id"]: {"checked_at": NOW-100000} for s in sources if s["id"].startswith("old")}
        records.update({s["id"]: {"checked_at": NOW-2000, "candidate": {"version": "2"}}
                        for s in sources if s["id"].startswith("urgent")})
        chosen = ops.choose(sources, records, 6, NOW)
        self.assertEqual(len(chosen), 6)
        for prefix in ("urgent", "new", "old"):
            self.assertEqual(sum(s["id"].startswith(prefix) for s in chosen), 2)
        self.assertEqual({s["id"].rstrip("0123456789") for s in chosen[:3]}, {"urgent", "new", "old"})

    def test_partial_batches_start_all_source_classes(self):
        sources = [source("core"+str(i)) for i in range(10)]
        sources += [source("region"+str(i), regional_shard=0) for i in range(10)]
        sources += [source("world"+str(i), world_shard=0) for i in range(10)]
        with patch("monitor.time.time", return_value=NOW):
            selected = monitor.select_sources(sources, {"sources": {}}, False, regional_budget=6, world_budget=6)
        self.assertEqual({s["id"].rstrip("0123456789") for s in selected[:3]}, {"core", "region", "world"})
        self.assertEqual(len(selected), 22)
        self.assertEqual(len({s["id"] for s in selected}), 22)

    def test_report_distinguishes_attempts_from_verified_results_and_cooldown(self):
        sources = [source("ok"), source("error"), source("new", world_shard=0), source("wait", regional_shard=0)]
        state = {"version": 1, "sources": {
            "ok": {"checked_at": NOW, "last_success": NOW, "baseline": {"version": "1"}},
            "error": {"checked_at": NOW, "failure": "network", "failure_count": 1},
            "wait": {"retry_at": NOW+3600}}, "pending": []}
        report = ops.report(state, sources, NOW)
        self.assertEqual(report["coverage"], {"total": 4, "attempted": 2, "verified": 1, "unobserved": 2, "attempted_percent": 50.0})
        self.assertEqual(report["queues"]["world"]["unobserved"], 1)
        self.assertEqual(report["queues"]["regional"]["cooldown"], 1)
        self.assertEqual(report["queues"]["regional"]["due"], 0)
        wait = next(r for r in report["sources"] if r["id"] == "wait")
        self.assertEqual(wait["next_due"], NOW+3600)
        self.assertTrue(wait["cooldown"])

    def test_elapsed_budget_preserves_partial_progress_for_next_batch(self):
        sources = [source("core"+str(i)) for i in range(3)]
        sources += [source("region"+str(i), regional_shard=0) for i in range(3)]
        sources += [source("world"+str(i), world_shard=0) for i in range(3)]
        with tempfile.TemporaryDirectory() as d:
            path = Path(d)/"state.json"
            clock = [0]
            def observe(s):
                clock[0] += 4
                return {"version": "1"}
            with patch("monitor.load_config", return_value=sources), patch("monitor.time.time", side_effect=lambda: NOW+clock[0]), \
                 patch("monitor.time.monotonic", side_effect=lambda: clock[0]), patch("monitor.observe_source", side_effect=observe) as observed:
                monitor.run(path, False, False, regional_budget=3, world_budget=3, max_seconds=10)
                first = [c.args[0]["id"] for c in observed.call_args_list]
                self.assertEqual({s.rstrip("0123456789") for s in first}, {"core", "region", "world"})
                self.assertEqual(len(first), 3)
                saved = state_store.load(path, sources)
                self.assertEqual(sum(bool(r.get("checked_at")) for r in saved["sources"].values()), 3)
                self.assertEqual(saved["ops"]["runs"][-1]["counts"]["probes"], 3)
                observed.reset_mock()
                monitor.run(path, False, False, regional_budget=3, world_budget=3, max_seconds=10)
                second = [c.args[0]["id"] for c in observed.call_args_list]
                self.assertFalse(set(first) & set(second))

    def test_registered_sources_receive_first_attempts_with_slow_batches(self):
        sources = monitor.load_config()
        records = {}
        attempted = set()
        # Simulate a 75-minute fallback cadence and 20 seconds per source:
        # at most 45 observations fit in the 900-second soft batch budget.
        for cycle in range(58):
            now = NOW + cycle*75*60
            with patch("monitor.time.time", return_value=now):
                selected = monitor.select_sources(sources, {"sources": records}, False,
                                                  regional_budget=24, world_budget=48)
            for s in selected[:45]:
                attempted.add(s["id"])
                records[s["id"]] = {"checked_at": now, "last_success": now}
        self.assertEqual(attempted, {s["id"] for s in sources})

    def test_selection_respects_cooldown_and_fills_unused_lane_capacity(self):
        sources = [source("a"), source("b"), source("c")]
        records = {"a": {"retry_at": NOW+3600}, "b": {"checked_at": NOW-4000}}
        self.assertEqual({s["id"] for s in ops.choose(sources, records, 10, NOW, True)}, {"b", "c"})
        self.assertEqual(ops.choose(sources, records, 0, NOW), [])
        self.assertEqual(len(ops.choose(sources, records, 1, NOW)), 1)

    def test_full_attempt_coverage_does_not_claim_verified_external_results(self):
        sources = [source("error"), source("experimental", scope="experimental-region")]
        sources += [source("unknown", kind="store_catalog"), source("candidate")]
        records = {
            "error": {"checked_at": NOW, "failure": "network"},
            "experimental": {"checked_at": NOW, "last_success": NOW, "baseline": {"version": "1"}},
            "unknown": {"checked_at": NOW, "last_success": NOW, "baseline": {"listing": "unresolved"}},
            "candidate": {"checked_at": NOW, "last_success": NOW, "candidate": {"version": "2"}, "baseline": {"version": "1"}}}
        report = ops.report({"version": 1, "sources": records, "pending": []}, sources, NOW)
        self.assertEqual(report["coverage"]["attempted_percent"], 100.0)
        self.assertEqual(report["coverage"]["verified"], 0)
        self.assertEqual(report["coverage"]["unobserved"], 0)
        self.assertEqual(sum(q["verified"] for q in report["queues"].values()), 0)
        rendered = ops_cli.markdown(report, {}, 0).decode("utf-8")
        self.assertIn("Попытка проверки выполнена: **4/4 (100.0%)**", rendered)
        self.assertIn("Подтверждены последним результатом: **0/4**", rendered)
        self.assertIn("Отложены сервером", rendered)

    def test_invalid_time_budgets_and_strict_audits_never_use_partial_batches(self):
        with tempfile.TemporaryDirectory() as d:
            for budget in (0, -1, True, 1201, "900"):
                with self.subTest(budget=budget), self.assertRaises(ValueError):
                    monitor.run(Path(d)/"state.json", False, False, max_seconds=budget)
            with self.assertRaises(ValueError):
                monitor.run(Path(d)/"state.json", True, True, ci_probe=True, max_seconds=900)
