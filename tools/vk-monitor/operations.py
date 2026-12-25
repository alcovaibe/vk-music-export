"""Bounded operational history, scheduling and status. Standard library only."""
import collections
import datetime as dt
import hashlib
import json
import re
import time
import store_metadata

TRANSIENT_LEGAL_REDIRECTS = frozenset({
    "legal-browser-document-redirect-timeout", "legal-browser-document-redirect-return-timeout",
})
MAX_HISTORY = 2000
MAX_DAYS = 366
MAX_RUNS = 96
COUNTERS = ("probes", "failures", "requests", "retries", "changes", "incidents", "recoveries", "seconds")
DAY = re.compile(r"\d{4}-\d{2}-\d{2}\Z")
ID = re.compile(r"[a-z0-9][a-z0-9-]{0,79}\Z")
HASH = re.compile(r"[a-f0-9]{64}\Z")


def utc_day(now):
    return dt.datetime.fromtimestamp(now, dt.timezone.utc).date().isoformat()


TRIGGER_TIMES = {"github": "last_github_scheduled", "cloudflare": "last_cloudflare_scheduled", "manual": "last_manual"}
LEGACY_FIELDS = {"runs", "days", "history", "heartbeat", "first_heartbeat", "last_scheduled", "delivered_at", "pending"}


def blank():
    return {"runs": [], "days": {}, "history": [], "heartbeat": 0, "first_heartbeat": 0, "last_scheduled": 0, "delivered_at": 0, "pending": 0,
            **dict.fromkeys(TRIGGER_TIMES.values(), 0), "last_trigger": "unknown"}


def trigger_fields(value):
    # Old states recorded only native scheduled runs; their timestamp is preserved.
    return {"last_github_scheduled": value.get("last_github_scheduled", value["last_scheduled"]),
            "last_cloudflare_scheduled": value.get("last_cloudflare_scheduled", 0),
            "last_manual": value.get("last_manual", 0),
            "last_trigger": value.get("last_trigger", "unknown")}


def integer(x):
    return type(x) is int and 0 <= x < 2**53


def fallback_due(state, now):
    """Recheck automatic freshness after acquiring the monitor state lock."""
    if state is None:
        return True
    op = state.get("ops", {}) if isinstance(state, dict) else None
    if not isinstance(op, dict):
        raise ValueError("Invalid scheduler timestamp")
    last = op.get("last_scheduled", 0)
    if not integer(last) or last > now + 60:
        raise ValueError("Invalid scheduler timestamp")
    return not last or now - last >= 40 * 60  # Same threshold as the Cloudflare monitor dispatch.


def valid(value, ids):
    if not isinstance(value, dict) or (set(value) != LEGACY_FIELDS and set(value) != set(blank())):
        return False
    if not all(integer(value[k]) for k in ("heartbeat", "first_heartbeat", "last_scheduled", "delivered_at", "pending")):
        return False
    if set(value) != LEGACY_FIELDS:
        if not all(integer(value[k]) for k in TRIGGER_TIMES.values()) or value["last_trigger"] not in ("unknown", "github", "cloudflare", "manual"):
            return False
        if value["last_scheduled"] != max(value["last_github_scheduled"], value["last_cloudflare_scheduled"]):
            return False
    def counts(v):
        return isinstance(v, dict) and set(v) == set(COUNTERS) and all(integer(x) for x in v.values())
    days, runs, history = value["days"], value["runs"], value["history"]
    if not isinstance(days, dict) or len(days) > MAX_DAYS or not all(DAY.fullmatch(k) and counts(v) for k,v in days.items()):
        return False
    if not isinstance(runs, list) or len(runs) > MAX_RUNS:
        return False
    if not all(isinstance(r, dict) and set(r) == {"at", "counts"} and integer(r["at"]) and counts(r["counts"]) for r in runs):
        return False
    if not isinstance(history, list) or len(history) > MAX_HISTORY:
        return False
    return all(isinstance(e, dict) and set(e) == {"id","source","kind","at","detail"}
               and isinstance(e["id"], str) and HASH.fullmatch(e["id"])
               and e["source"] in ids and e["kind"] in {"change","availability","recovery"}
               and integer(e["at"]) and isinstance(e["detail"], str) and len(e["detail"]) <= 400
               for e in history)


def interval(source, record):
    base = source["minutes"]
    if ("candidate" in record and not store_metadata.unresolved_code(record["candidate"])) or record.get("failure_count") == 1:
        return 30
    # A stalled public navigation can vary across collections. Give it
    # another chance after 1, 2 and 4 hours before resuming the 6h cadence.
    if source.get("legal_browser_primary") and record.get("failure") in TRANSIENT_LEGAL_REDIRECTS:
        retry_minutes = {2: 60, 3: 120, 4: 240}
        return min(base, retry_minutes.get(record.get("failure_count"), 360))
    if record.get("incident") and store_metadata.unresolved_failure_code(record.get("failure")):
        return min(base, 360)
    if record.get("failure_count", 0) >= 2:
        return min(base, 360)
    if ("world_shard" in source and record.get("baseline", {}).get("listing") == "not-listed"
            and record.get("stable_since", 0) and record.get("checked_at", 0)-record["stable_since"] >= 7*86400):
        # Conservative backoff only after a stable baseline, never for a candidate.
        return 4320
    return base


def due(source, record, now, force=False):
    # A server-requested cooldown cannot be overridden by manual force.
    if record.get("retry_at", 0) > now:
        return False
    return force or now - record.get("checked_at", 0) >= (interval(source, record) - 5) * 60


def choose(sources, records, budget, now, force=False):
    if budget is None:
        budget = len(sources)
    if budget <= 0:
        return []
    ready = [s for s in sources if due(s, records.get(s["id"], {}), now, force)]
    def pending(s):
        r = records.get(s["id"], {})
        return ("candidate" in r and not store_metadata.unresolved_code(r["candidate"])) or r.get("failure_count") == 1
    def oldest(s):
        return (records.get(s["id"], {}).get("checked_at", 0), s["id"])
    urgent = sorted((s for s in ready if pending(s)), key=oldest)
    refresh = sorted((s for s in ready if not pending(s) and records.get(s["id"], {}).get("checked_at")), key=oldest)
    bootstrap = sorted((s for s in ready if not pending(s) and not records.get(s["id"], {}).get("checked_at")), key=oldest)
    lanes = [lane for lane in (urgent, refresh, bootstrap) if lane]
    if not lanes:
        return []
    if budget < len(lanes):
        return sorted(ready, key=oldest)[:budget]
    # Every nonempty lane gets capacity; first observations must not indefinitely
    # postpone refreshes, and confirmations must not consume the entire batch.
    chosen = []
    offsets = [0] * len(lanes)
    while len(chosen) < budget:
        progressed = False
        for i, lane in enumerate(lanes):
            if offsets[i] < len(lane) and len(chosen) < budget:
                chosen.append(lane[offsets[i]])
                offsets[i] += 1
                progressed = True
        if not progressed:
            break
    return chosen


def record_run(state, started, ended, counts, new_events, scheduled=True, trigger=None):
    trigger = trigger or ("github" if scheduled else "manual")
    if trigger not in TRIGGER_TIMES or scheduled != (trigger != "manual"):
        raise ValueError("Invalid collection trigger")
    op = state.setdefault("ops", blank())
    op.update(trigger_fields(op))
    op[TRIGGER_TIMES[trigger]] = ended
    op["last_trigger"] = trigger
    op["heartbeat"] = ended
    if not op["first_heartbeat"]:
        op["first_heartbeat"] = ended
    if scheduled:
        op["last_scheduled"] = ended
    op["pending"] = len(state["pending"])
    op["runs"] = (op["runs"] + [{"at": ended, "counts": counts}])[-MAX_RUNS:]
    day = utc_day(ended)
    old = op["days"].setdefault(day, dict.fromkeys(COUNTERS, 0))
    for k in COUNTERS:
        old[k] += counts[k]
    op["days"] = dict(sorted(op["days"].items())[-MAX_DAYS:])
    known = {e["id"] for e in op["history"]}
    for e in new_events:
        if e["id"] not in known:
            op["history"].append({"id":e["id"],"source":e["source"],"kind":e["kind"],
                                  "at":e["observed_at"],"detail":e["detail"][:400]})
            known.add(e["id"])
    op["history"] = op["history"][-MAX_HISTORY:]


def legal_current(row):
    """Distinguish a recent successful check from a retained fingerprint."""
    return bool(row["status"] == "observed" and row.get("legal_sha256")
                and row.get("checked_at") and row["checked_at"] == row.get("last_success")
                and not (row.get("overdue") or row.get("incident") or row.get("cooldown")))


def report(state, sources, now):
    op = state.get("ops", blank())
    rows = []
    summary = collections.Counter()
    for s in sources:
        r = state["sources"].get(s["id"], {})
        b = r.get("baseline", {})
        diagnostic = store_metadata.unresolved_failure_code(r.get("failure")) if s.get("store") == "galaxy-store" else None
        legacy = store_metadata.unresolved_code(r.get("candidate")) or store_metadata.unresolved_code(b)
        legacy_unresolved = b.get("listing") == "unresolved" or r.get("candidate",{}).get("listing") == "unresolved"
        checked = r.get("checked_at", 0)
        overdue = bool(checked and now > checked + interval(s,r)*60 + 3600 and now > r.get("retry_at",0))
        status = ("unobserved" if not checked else "unresolved" if diagnostic else "error" if r.get("failure") else
                  "unresolved" if legacy_unresolved else
                  "experimental" if s.get("scope","").startswith("experimental-") else
                  "pending-confirmation" if r.get("candidate") else "observed")
        summary[status] += 1
        if overdue:
            summary["overdue"] += 1
        if r.get("incident"):
            summary["incidents"] += 1
        rows.append({"id":s["id"],"group":s.get("store",s["kind"]),"region":s.get("region",""),
                     "status":status,"listing":b.get("listing","") if b.get("listing") != "unresolved" else "","version":b.get("version",""),
                     "checked_at":checked,"last_success":r.get("last_success",0) if not legacy_unresolved else 0,
                     "next_due":max(checked+interval(s,r)*60 if checked else 0,r.get("retry_at",0)),
                     "cooldown":r.get("retry_at",0)>now,"due":due(s,r,now),
                     "overdue":overdue,"failure":r.get("failure",""),"incident":r.get("incident",""),
                     "candidate":bool(r.get("candidate")) and not bool(store_metadata.unresolved_code(r.get("candidate"))),
                     "catalog_reason":store_metadata.catalog_reason(r.get("failure")) if diagnostic else "",
                     "catalog_error":diagnostic or legacy or "","legal_sha256":b.get("document_sha256",""),"legal_blocks":len(b.get("blocks",[]))})
        if diagnostic:
            rows[-1]["catalog_repeated"] = r["failure"].endswith("-repeated")
        if s.get("store") == "appgallery" and s.get("scope") == "experimental-zone":
            row = rows[-1]
            row["listing"] = ""
            row["region_verified"] = False
            row["card_observed"] = bool(status == "experimental" and r.get("last_success")
                                        and b.get("listing") == "listed" and b.get("version"))
            # A legacy card has no recorded flags. Failed probes may retain
            # an older baseline, which must not describe the current response.
            if row["card_observed"] and "appgallery" in b:
                row["appgallery"] = b["appgallery"]
    coverage = {"total":len(rows),"attempted":sum(bool(r["checked_at"]) for r in rows),
                "verified":sum(r["status"]=="observed" and bool(r["last_success"]) for r in rows),
                "unobserved":summary["unobserved"]}
    coverage["attempted_percent"] = round(100*coverage["attempted"]/len(rows),1) if rows else 0.0
    queues = {}
    for source,row in zip(sources,rows):
        name = "world" if "world_shard" in source else "regional" if "regional_shard" in source else "core"
        q = queues.setdefault(name,dict.fromkeys(("total","attempted","verified","unobserved","due","overdue","cooldown"),0))
        q["total"] += 1
        q["attempted"] += bool(row["checked_at"])
        q["verified"] += row["status"]=="observed" and bool(row["last_success"])
        q["unobserved"] += row["status"]=="unobserved"
        for key in ("due","overdue","cooldown"):
            q[key] += row[key]
    legal_rows = [r for r in rows if r["group"] == "legal"]
    legal_coverage = {"total":len(legal_rows), "confirmed":sum(bool(r["legal_sha256"]) for r in legal_rows),
                      "currently_verified":sum(legal_current(r) for r in legal_rows),
                      "failed":sum(r["status"]=="error" for r in legal_rows)}
    today = dt.date.fromisoformat(utc_day(now))
    periods = {}
    for days in (1,7,30):
        since = (today-dt.timedelta(days=days-1)).isoformat()
        sums = dict.fromkeys(COUNTERS,0)
        for day,counts in op["days"].items():
            if since <= day <= today.isoformat():
                for k in COUNTERS:
                    sums[k] += counts[k]
        periods[str(days)] = sums
    return {"generated_at":now,"heartbeat":op["heartbeat"],"first_heartbeat":op["first_heartbeat"],"last_scheduled":op["last_scheduled"],**trigger_fields(op),"delivered_at":op["delivered_at"],
            "total":len(sources),"summary":dict(summary),"coverage":coverage,"queues":queues,"legal_coverage":legal_coverage,"pending":len(state["pending"]),
            "periods":periods,"sources":rows,"history":op["history"],"runs":op["runs"]}


def health(report, now):
    age = now-report["heartbeat"] if report["heartbeat"] else None
    if age is None or age >= 10800:
        return "critical", "heartbeat missing or older than 3 hours"
    if age >= 5400:
        return "warning", "heartbeat older than 90 minutes"
    scheduled_age = now-(report["last_scheduled"] or report["first_heartbeat"] or now)
    if scheduled_age >= 10800:
        return "critical", "scheduled collection older than 3 hours"
    if scheduled_age >= 5400:
        return "warning", "scheduled collection older than 90 minutes"
    if any(r.get("failure")=="probe-internal-error" for r in report.get("sources",[])):
        return "critical", "internal probe exception recorded"
    if report["pending"] >= 800:
        return "critical", "notification queue near capacity"
    if report["pending"] and now-report["delivered_at"] >= 10800:
        return "warning", "pending notification delivery stale"
    if report["summary"].get("unobserved",0) and report["first_heartbeat"] and now-report["first_heartbeat"] >= 72*3600:
        return "warning", "sources still unobserved after initial 72 hours"
    if report["summary"].get("overdue",0):
        return "warning", "one or more sources overdue"
    return "healthy", "monitor heartbeat and checked source freshness normal"


def grouping(event, source):
    category = event["detail"].split("\n",1)[0]
    if (event["kind"] == "change" and source.get("store") == "google-play"
            and category in {"APP_LISTING_RETURNED","APP_NOT_LISTED"}):
        return ("vk-music" if source["package"] == "com.uma.musicvk" else "vk", category.lower())
    return None
