import datetime as dt
import gzip
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

import monitor
import net
import operations as ops
import ops_cli
import state_store
import store_versions

NOW = 1796688000


def source(name, **kwargs):
    return {"id":name,"kind":"store_catalog","store":"google-play","package":"com.vkontakte.android",
            "region":"US","minutes":2880,"url":"https://play.google.com/store/apps/details?id=com.vkontakte.android",
            "severity":"medium","component":"VK",**kwargs}


def event(name, token, detail="APP_NOT_LISTED\nPublic listing observation"):
    return {"id":token*64,"source":name,"kind":"change","detail":detail,"observed_at":NOW}


class OperationsTests(unittest.TestCase):
    def test_fair_selection_and_cooldown(self):
        sources=[source("urgent-"+str(i)) for i in range(10)]+[source("normal-"+str(i)) for i in range(10)]
        records={s["id"]:{"checked_at":NOW-1000000,"candidate":{"listing":"listed"}} for s in sources[:10]}
        records["normal-0"]={"retry_at":NOW+100}
        chosen=ops.choose(sources,records,6,NOW,True)
        self.assertEqual(len(chosen),6)
        self.assertEqual(sum(s["id"].startswith("urgent") for s in chosen),3)
        self.assertNotIn("normal-0",{s["id"] for s in chosen})

    def test_adaptive_interval_and_confirmation(self):
        s=source("a",world_shard=0)
        record={"baseline":{"listing":"not-listed"},"checked_at":NOW,"stable_since":NOW-8*86400}
        self.assertEqual(ops.interval(s,record),4320)
        self.assertEqual(ops.interval(s,{**record,"stable_since":NOW}),2880)
        self.assertEqual(ops.interval(s,{**record,"candidate":{"listing":"listed"}}),30)
        self.assertEqual(ops.interval(s,{**record,"failure_count":2}),360)

    def test_history_and_health(self):
        sources=[source("a")]
        state={"version":1,"sources":{"a":{"checked_at":NOW,"last_success":NOW,"baseline":{"listing":"listed"}}},"pending":[event("a","a")]}
        counts=dict.fromkeys(ops.COUNTERS,0)
        counts["probes"]=1
        counts["changes"]=1
        ops.record_run(state,NOW-5,NOW,counts,state["pending"])
        state["ops"]["delivered_at"]=NOW
        state_store.validate(state,sources)
        report=ops.report(state,sources,NOW+1)
        self.assertEqual(report["periods"]["7"]["probes"],1)
        self.assertEqual(len(report["history"]),1)
        self.assertEqual(ops.health(report,NOW+1)[0],"healthy")
        self.assertEqual(ops.health(report,NOW+5400)[0],"warning")
        self.assertEqual(ops.health(report,NOW+10800)[0],"critical")
        ops.record_run(state,NOW+10800,NOW+10801,counts,[],scheduled=False)
        report=ops.report(state,sources,NOW+10801)
        self.assertEqual(ops.health(report,NOW+10801)[0],"critical")

    def test_fallback_trigger_preserves_legacy_and_manual_distinction(self):
        state={"version":1,"sources":{},"pending":[]}
        counts=dict.fromkeys(ops.COUNTERS,0)
        ops.record_run(state,NOW,NOW,counts,[])
        for key in (*ops.TRIGGER_TIMES.values(), "last_trigger"):
            del state["ops"][key]
        state_store.validate(state,[])
        ops.record_run(state,NOW+3600,NOW+3601,counts,[],scheduled=False)
        self.assertEqual(state["ops"]["last_scheduled"],NOW)
        self.assertEqual(state["ops"]["last_github_scheduled"],NOW)
        self.assertEqual(state["ops"]["last_manual"],NOW+3601)
        ops.record_run(state,NOW+7200,NOW+7201,counts,[],trigger="cloudflare")
        state_store.validate(state,[])
        report=ops.report(state,[],NOW+7202)
        self.assertEqual(report["last_cloudflare_scheduled"],NOW+7201)
        self.assertEqual(report["last_github_scheduled"],NOW)
        self.assertEqual(report["last_scheduled"],NOW+7201)
        self.assertEqual(report["last_trigger"],"cloudflare")
        self.assertEqual(ops.health(report,NOW+7202)[0],"healthy")
        with self.assertRaises(ValueError):
            ops.record_run(state,NOW,NOW,counts,[],scheduled=False,trigger="cloudflare")

    def test_fallback_rechecks_saved_automatic_progress_after_lock_wait(self):
        state={"version":1,"sources":{},"pending":[]}
        counts=dict.fromkeys(ops.COUNTERS,0)
        ops.record_run(state,NOW-4001,NOW-4000,counts,[])
        self.assertTrue(ops.fallback_due(state,NOW))
        # Another automatic job finishes while this dispatch waits for the lock.
        for trigger in ("github", "cloudflare"):
            with self.subTest(trigger=trigger):
                ops.record_run(state,NOW-1,NOW,counts,[],trigger=trigger)
                self.assertFalse(ops.fallback_due(state,NOW+1))
                self.assertFalse(ops.fallback_due(state,NOW+2399))
                self.assertTrue(ops.fallback_due(state,NOW+2400))

    def test_fallback_ignores_manual_progress_and_preserves_state_bytes(self):
        state={"version":1,"sources":{},"pending":[]}
        counts=dict.fromkeys(ops.COUNTERS,0)
        ops.record_run(state,NOW-4001,NOW-4000,counts,[])
        ops.record_run(state,NOW-1,NOW,counts,[],scheduled=False,trigger="manual")
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp)/"state.json"
            state_store.save(path,state,[])
            original=path.read_bytes()
            with patch("monitor.load_config",return_value=[]):
                self.assertTrue(ops_cli.fallback_gate(path,NOW))
            self.assertEqual(path.read_bytes(),original)

    def test_fallback_bootstrap_and_invalid_timestamps(self):
        self.assertTrue(ops.fallback_due(None,NOW))
        self.assertTrue(ops.fallback_due({"version":1,"sources":{},"pending":[]},NOW))
        for last in (-1,True,"0",None,NOW+61):
            with self.subTest(last=last), self.assertRaises(ValueError):
                ops.fallback_due({"ops":{"last_scheduled":last}},NOW)
        self.assertFalse(ops.fallback_due({"ops":{"last_scheduled":NOW+60}},NOW))

    def test_fallback_gate_fails_closed_on_corruption_and_allows_missing_state(self):
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp)/"state.json"
            self.assertTrue(ops_cli.fallback_gate(path,NOW))
            path.write_text('{"version":999,"sources":{},"pending":[]}')
            with patch("monitor.load_config",return_value=[]), self.assertRaises(ValueError):
                ops_cli.fallback_gate(path,NOW)

    def test_bounds_and_invalid_ops(self):
        state={"version":1,"sources":{},"pending":[]}
        counts=dict.fromkeys(ops.COUNTERS,0)
        for i in range(100):
            ops.record_run(state,NOW,NOW+i,counts,[])
        self.assertEqual(len(state["ops"]["runs"]),96)
        state_store.validate(state,[])
        state["ops"]["runs"][0]["counts"]["probes"]=-1
        with self.assertRaises(ValueError):
            state_store.validate(state,[])

    def test_retry_after_persisted_across_store(self):
        sources=[source("a"),source("b",region="DE")]
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp)/"state.json"
            def reject(s):
                net.RETRY_AT=NOW+3600
                raise store_versions.StoreUnavailable("http-429")
            with patch("monitor.load_config",return_value=sources),patch("monitor.time.time",return_value=NOW),patch("monitor.observe_source",side_effect=reject) as observe:
                self.assertFalse(monitor.run(path,True,False))
                self.assertEqual(observe.call_count,1)
                state=state_store.load(path,sources)
                self.assertEqual(state["sources"]["a"]["retry_at"],NOW+3600)
                self.assertEqual(state["sources"]["b"]["retry_at"],NOW+3600)
                monitor.run(path,True,False)
                self.assertEqual(observe.call_count,1)
        err=HTTPError("https://play.google.com",429,"rate",{"Retry-After":"120"},None)
        with patch("net.time.time",return_value=NOW):
            self.assertEqual(net.cooldown(err),NOW+120)

    def test_grouped_delivery_idempotence(self):
        sources=[source("a"),source("b",region="DE")]
        by_id={s["id"]:s for s in sources}
        events=[event("a","a"),event("b","b")]
        key=ops.grouping(events[0],sources[0])
        with patch.dict(os.environ,{"GITHUB_RUN_ID":"1"}),patch("monitor.gh_api",side_effect=[[[]],{}]) as gh:
            monitor.notify_group("owner/repo",key,events,by_id)
            body=gh.call_args.args[2]["body"]
            self.assertIn("US | a",body)
            self.assertIn("DE | b",body)
            self.assertIn(events[0]["id"],body)
        issue={"title":"[VK Monitor] google-play-vk: app_not_listed","number":1,"state":"closed","user":{"login":"github-actions[bot]"},"body":body}
        with patch.dict(os.environ,{"GITHUB_RUN_ID":"1"}),patch("monitor.gh_api",side_effect=[[[issue]],[[]]]) as gh:
            monitor.notify_group("owner/repo",key,events,by_id)
            self.assertEqual(gh.call_count,2)

    def test_group_delivery_failure_keeps_order(self):
        sources=[source("a"),source("b",region="DE")]
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp)/"state.json"
            state={"version":1,"sources":{"a":{},"b":{}},"pending":[event("a","a"),event("b","b"),event("a","c","APP_LISTING_RETURNED")]}
            state_store.save(path,state,sources)
            with patch.dict(os.environ,{"GITHUB_REPOSITORY":"owner/repo"}),patch("monitor.load_config",return_value=sources),patch("monitor.notify_group",side_effect=OSError("failure")) as notify:
                self.assertFalse(monitor.deliver(path))
                self.assertEqual(notify.call_count,1)
                self.assertEqual(state_store.load(path,sources)["pending"],state["pending"])

    def test_manual_selection(self):
        sources=[source("a"),source("b",region="DE"),{"id":"api","kind":"api","url":"https://api.vk.com","minutes":60}]
        self.assertEqual([s["id"] for s in monitor.select_mode(sources,"region","de")],["b"])
        self.assertEqual([s["id"] for s in monitor.select_mode(sources,"source","a")],["a"])
        self.assertEqual([s["id"] for s in monitor.select_mode(sources,"api")],["api"])
        with self.assertRaises(ValueError):
            monitor.select_mode(sources,"source","bad")

    def test_backup_retention_and_integrity(self):
        today=dt.date(2026,12,8)
        days=[(today-dt.timedelta(days=i)).isoformat() for i in range(400)]
        kept=ops_cli.retained(days)
        self.assertLessEqual(len(kept),54)
        self.assertTrue(set(days[:30])<=kept)
        raw=b'{"version":1}'
        meta={"sha256":ops_cli.sha(raw),"bytes":len(raw)}
        self.assertEqual(ops_cli.decompress_verified(gzip.compress(raw),meta),raw)
        with self.assertRaises(ValueError):
            ops_cli.decompress_verified(gzip.compress(raw),{**meta,"sha256":"0"*64})

    def test_atomic_git_tree_and_restore(self):
        sources=[source("a")]
        with tempfile.TemporaryDirectory() as temp:
            old=os.getcwd()
            os.chdir(temp)
            try:
                ops_cli.git("init","-q")
                ops_cli.git("config","user.name","Test")
                ops_cli.git("config","user.email","test@example.invalid")
                path=Path(temp)/"state.json"
                state={"version":1,"sources":{"a":{"baseline":{"listing":"listed"},"sequence":1}},"pending":[]}
                state_store.save(path,state,sources)
                with patch("monitor.load_config",return_value=sources):
                    tree=ops_cli.build_tree(path,"",True,NOW)
                    commit=ops_cli.git("commit-tree",tree,"-m","test").decode().strip()
                    day=ops.utc_day(NOW)
                    manifest=ops_cli.read_manifest(commit)
                    self.assertIn(day,manifest)
                    self.assertEqual(ops_cli.backup_bytes(commit,day,manifest[day]["sha256"]),path.read_bytes())
                    self.assertIn("Перечень источников",ops_cli.git("show",commit+":README.md").decode("utf-8"))
                    state["sources"]["a"]["sequence"]=3
                    state["sources"]["a"]["baseline"]={"listing":"not-listed"}
                    state_store.save(path,state,sources)
                    with self.assertRaises(ValueError):
                        ops_cli.restore(path,commit,day,"0"*64)
                    ops_cli.restore(path,commit,day,manifest[day]["sha256"])
                    restored=state_store.load(path,sources)
                    self.assertEqual(restored["sources"]["a"]["sequence"],3)
                    self.assertEqual(restored["sources"]["a"]["baseline"],{"listing":"listed"})
                    tree2=ops_cli.build_tree(path,commit,True,NOW+86400)
                    commit2=ops_cli.git("commit-tree",tree2,"-p",commit,"-m","test2").decode().strip()
                    self.assertEqual(len(ops_cli.read_manifest(commit2)),2)
            finally:
                os.chdir(old)

    def test_dashboard_russian_labels_preserve_technical_values(self):
        sources=[source("vk-method-audio-get"),source("vk-appgallery-de",region="DE"),
                 source("vk-google-play-us",region="US"),source("vk-legal-terms")]
        state={"version":1,"sources":{
            "vk-method-audio-get":{"checked_at":NOW,"last_success":NOW,"baseline":{"listing":"listed","version":"10.1"}},
            "vk-appgallery-de":{"checked_at":NOW,"failure":"http-429"},
            "vk-google-play-us":{"checked_at":NOW,"last_success":NOW,"baseline":{"listing":"not-listed"}}
        },"pending":[]}
        ops.record_run(state,NOW-5,NOW,dict.fromkeys(ops.COUNTERS,0),[])
        report=ops.report(state,sources,NOW)
        report["legal_coverage"]={"total":8,"currently_verified":3,"confirmed":5,"failed":2}
        original=json.dumps(report,sort_keys=True)
        backup_hash="a"*64
        rendered=ops_cli.markdown(report,{"2026-12-08":{"sha256":backup_hash,"bytes":42}},42).decode("utf-8")
        for label in ("Состояние источников","Покрытие юридических документов",
                      "Статистика работы","Перечень источников","Резервные копии состояния",
                      "Проверен","Ошибка проверки","Ещё не проверен","Есть в каталоге",
                      "Не найден в каталоге","Исправен","3/8"):
            self.assertIn(label,rendered)
        for value in ("vk-method-audio-get","vk-appgallery-de","http-429","DE","10.1",
                      "SHA-256",backup_hash,"[status.json](status.json)"):
            self.assertIn(value,rendered)
        self.assertEqual(original,json.dumps(report,sort_keys=True))

    def test_dashboard_health_translations_and_unknown_codes(self):
        report=ops.report({"version":1,"sources":{},"pending":[]},[source("a")],NOW)
        self.assertIn("Критическая ошибка",ops_cli.markdown(report,{},0).decode("utf-8"))
        report["sources"][0]["status"]="future-status"
        report["sources"][0]["listing"]="future-listing"
        report["sources"][0]["overdue"]=True
        with patch("ops_cli.ops.health",return_value=("warning","one or more sources overdue")):
            rendered=ops_cli.markdown(report,{},0).decode("utf-8")
        self.assertIn("Предупреждение",rendered)
        self.assertIn("Одна или несколько проверок просрочены",rendered)
        self.assertIn("future-status / просрочена проверка",rendered)
        self.assertIn("future-listing",rendered)

    def test_overdue_issue_updates_only_when_evidence_changes(self):
        sources = [source("apple-am",regional_shard=0)]
        checked = NOW - 2880*60 - 3605
        row = {"checked_at":checked,"last_success":checked,"baseline":{"listing":"listed"}}
        state = {"version":1,"sources":{"apple-am":row},"pending":[]}
        ops.record_run(state,NOW-4500,NOW-4488,dict.fromkeys(ops.COUNTERS,0),[])
        with tempfile.TemporaryDirectory() as temp, patch("monitor.load_config",return_value=sources):
            path = Path(temp)/"state.json"
            state_store.save(path,state,sources)
            with patch("monitor.gh_api",side_effect=[[[]],{}]) as gh:
                self.assertEqual(ops_cli.watchdog(path,"owner/repo",NOW),"warning")
                issue = gh.call_args.args[2]
            self.assertIn("regional=1",issue["body"])
            self.assertIn("apple-am",issue["body"])
            self.assertIn(ops_cli.timestamp(NOW-3605),issue["body"])
            issue.update(number=165,user={"login":"github-actions[bot]"})
            with patch("monitor.gh_api",return_value=[[issue]]) as gh:
                ops_cli.watchdog(path,"owner/repo",NOW+1)
                gh.assert_called_once()
            issue["body"]="previous generic warning"
            with patch("monitor.gh_api",side_effect=[[[issue]],{}]) as gh:
                ops_cli.watchdog(path,"owner/repo",NOW+2)
                self.assertEqual(gh.call_args.args[1],"PATCH")

    def test_watchdog_issue_and_recovery(self):
        sources=[source("a")]
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp)/"state.json"
            with patch("monitor.load_config",return_value=sources),patch("monitor.gh_api",side_effect=[[[]],{}]) as gh:
                self.assertEqual(ops_cli.watchdog(path,"owner/repo",NOW),"warning")
                self.assertEqual(gh.call_args.args[1],"POST")
            path.write_text("invalid")
            with patch("monitor.load_config",return_value=sources),patch("monitor.gh_api",side_effect=[[[]],{}]):
                self.assertEqual(ops_cli.watchdog(path,"owner/repo",NOW),"critical")
            state={"version":1,"sources":{},"pending":[]}
            ops.record_run(state,NOW,NOW,dict.fromkeys(ops.COUNTERS,0),[])
            state_store.save(path,state,sources)
            issue={"title":"[VK Monitor] watchdog: infrastructure","number":1,"user":{"login":"github-actions[bot]"}}
            with patch("monitor.load_config",return_value=sources),patch("monitor.gh_api",side_effect=[[[issue]],{}]) as gh:
                self.assertEqual(ops_cli.watchdog(path,"owner/repo",NOW),"healthy")
                self.assertEqual(gh.call_args.args[2]["state"],"closed")


if __name__=="__main__":
    unittest.main()
