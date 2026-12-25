"""Atomic Git tree publishing, verified backups and an independent watchdog."""
import argparse
import datetime as dt
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time

import monitor
import operations as ops
import state_store

DATE = re.compile(r"\d{4}-\d{2}-\d{2}\Z")
SHA = re.compile(r"[a-f0-9]{64}\Z")
COMMIT = re.compile(r"[a-f0-9]{40}\Z")


def git(*args, data=None, env=None):
    return subprocess.run(["git",*args],input=data,stdout=subprocess.PIPE,stderr=subprocess.PIPE,
                          check=True,timeout=60,env=env).stdout


def encoded(value):
    return (json.dumps(value,ensure_ascii=True,sort_keys=True,indent=2)+"\n").encode()


def sha(data):
    return hashlib.sha256(data).hexdigest()


def read_manifest(parent):
    if not parent:
        return {}
    if not COMMIT.fullmatch(parent):
        raise ValueError("Invalid parent")
    names = git("ls-tree","-r","--name-only",parent).decode().splitlines()
    if "backups/index.json" not in names:
        if any(n.startswith("backups/") for n in names):
            raise ValueError("Missing backup index")
        return {}
    raw = json.loads(git("show",parent+":backups/index.json"))
    if not isinstance(raw,dict) or len(raw)>54:
        raise ValueError("Invalid backup index")
    for day,meta in raw.items():
        if not DATE.fullmatch(day) or dt.date.fromisoformat(day).isoformat()!=day or not isinstance(meta,dict) or set(meta)!={"sha256","bytes"} or not SHA.fullmatch(meta["sha256"]) or not ops.integer(meta["bytes"]) or meta["bytes"]>state_store.MAX_BYTES:
            raise ValueError("Invalid backup index entry")
        if "backups/"+day+".json.gz" not in names:
            raise ValueError("Missing backup file")
    return raw


def retained(dates):
    days = sorted(set(dates),reverse=True)
    daily = set(days[:30])
    weekly, monthly = {}, {}
    for day in days:
        date = dt.date.fromisoformat(day)
        year,week,_ = date.isocalendar()
        weekly.setdefault((year,week),day)
        monthly.setdefault((date.year,date.month),day)
    return daily | set(list(weekly.values())[:12]) | set(list(monthly.values())[:12])


def decompress_verified(blob, meta):
    with gzip.GzipFile(fileobj=io.BytesIO(blob)) as stream:
        raw = stream.read(state_store.MAX_BYTES+1)
    if len(raw)>state_store.MAX_BYTES or len(raw)!=meta["bytes"] or sha(raw)!=meta["sha256"]:
        raise ValueError("Backup integrity mismatch")
    return raw


def backup_bytes(parent, day, expected):
    manifest = read_manifest(parent)
    if day not in manifest or not SHA.fullmatch(expected) or manifest[day]["sha256"] != expected:
        raise ValueError("Backup date or SHA-256 mismatch")
    return decompress_verified(git("show",parent+":backups/"+day+".json.gz"),manifest[day])


def timestamp(value):
    return dt.datetime.fromtimestamp(value,dt.timezone.utc).isoformat() if value else "—"


# Localize only the human-readable dashboard. The report and watchdog retain
# their original machine-readable status values and diagnostic codes.
STATUS_RU = {
    "unobserved": "Ещё не проверен",
    "observed": "Проверен",
    "error": "Ошибка проверки",
    "unresolved": "Статус не определён",
    "experimental": "Экспериментальная проверка",
    "pending-confirmation": "Ожидает подтверждения",
    "overdue": "Просрочена проверка",
    "incidents": "Открытые инциденты",
}
LISTING_RU = {
    "listed": "Есть в каталоге",
    "not-listed": "Не найден в каталоге",
    "unresolved": "Не удалось определить",
}
HEALTH_RU = {
    "healthy": "Исправен",
    "warning": "Предупреждение",
    "critical": "Критическая ошибка",
}
HEALTH_REASON_RU = {
    "heartbeat missing or older than 3 hours": "Нет сигнала активности или он старше 3 часов",
    "heartbeat older than 90 minutes": "Последний сигнал активности старше 90 минут",
    "scheduled collection older than 3 hours": "Последняя плановая проверка была более 3 часов назад",
    "scheduled collection older than 90 minutes": "Последняя плановая проверка была более 90 минут назад",
    "internal probe exception recorded": "Зафиксирована внутренняя ошибка проверки",
    "notification queue near capacity": "Очередь уведомлений близка к заполнению",
    "pending notification delivery stale": "Ожидающие уведомления долго не доставляются",
    "sources still unobserved after initial 72 hours": "Через 72 часа после первого запуска остались непроверенные источники",
    "one or more sources overdue": "Одна или несколько проверок просрочены",
    "monitor heartbeat and checked source freshness normal": "Сигнал активности и актуальность проверенных источников в норме",
}


def legal_problem(row):
    """Explain recorded evidence without guessing why VK redirected a request."""
    reason = row.get("failure", "")
    if not reason and row.get("cooldown"):
        return "Проверка отложена по запросу сервера."
    if not reason and row.get("overdue"):
        return "Проверка просрочена. Сохранённый эталон требует нового чтения."
    if not reason and row["status"] == "pending-confirmation":
        return ("Текст получен один раз; ожидается повторное совпадение."
                + (" Инцидент пока не закрывается." if row.get("incident") else ""))
    if reason in {"legal-document-redirect", "legal-browser-document-redirect"}:
        return "Переход на другую страницу: текст нужного документа не подтверждён. Причина перенаправления не установлена."
    if reason == "legal-browser-document-redirect-return-timeout":
        return "Страница VK указала обратный адрес нужного документа, но браузер не вернулся к нему за время ожидания."
    if reason == "legal-browser-document-redirect-timeout":
        return "Браузер остался на промежуточной странице VK. Адрес документа не подтверждён."
    if reason == "legal-browser-challenge":
        return "Получена страница проверки доступа вместо документа."
    if reason in {"legal-document-unverifiable", "legal-browser-document-unverifiable"}:
        return "Не удалось подтвердить содержимое и принадлежность текста нужному документу."
    if re.fullmatch(r"http-[345]\d\d", reason):
        return "HTTP " + reason[5:] + ": документ не получен; этот код сам по себе не доказывает удаление документа."
    return "Проверка не завершена достоверным результатом; см. код и журнал соответствующего запуска."


def markdown(report, manifest, state_bytes):
    level,reason = ops.health(report,report["generated_at"])
    lines=["# VK Upstream Monitor — состояние мониторинга","",
           "Отчёт сформирован (UTC): "+timestamp(report["generated_at"]),
           "Последний сигнал активности (UTC): "+timestamp(report["heartbeat"]),
           "Последняя автоматическая проверка (UTC): "+timestamp(report["last_scheduled"]),
           "Последняя проверка GitHub Cron (UTC): "+timestamp(report.get("last_github_scheduled",0)),
           "Последняя проверка Cloudflare (UTC): "+timestamp(report.get("last_cloudflare_scheduled",0)),
           "Последняя ручная проверка (UTC): "+timestamp(report.get("last_manual",0)),
           "Источник последнего сбора: "+report.get("last_trigger","unknown"),
           "Последняя успешная доставка уведомлений (UTC): "+timestamp(report["delivered_at"]),
           f"**{HEALTH_RU.get(level,level)}** — {HEALTH_REASON_RU.get(reason,reason)}","",
           f"Источники: {report['total']} · Уведомления в очереди: {report['pending']} · Размер состояния: {state_bytes} байт","",
           "## Состояние источников","","| Состояние | Количество |","|---|---:|"]
    lines += [f"| {STATUS_RU.get(k,k)} | {v} |" for k,v in sorted(report["summary"].items())]
    lines += ["","Просроченные проверки и открытые инциденты учитываются дополнительно к основным состояниям источников."]
    progress = report.get("coverage", {})
    if progress:
        lines += ["","## Охват источников","",
                  f"Попытка проверки выполнена: **{progress['attempted']}/{progress['total']} ({progress['attempted_percent']}%)**.",
                  f"Подтверждены последним результатом: **{progress['verified']}/{progress['total']}**. Ещё не проверены: **{progress['unobserved']}**.",
                  "Попытка проверки может закончиться ошибкой или неопределённым ответом. Экспериментальные проверки и ожидающие подтверждения результаты не считаются подтверждёнными.",
                  "","| Очередь | Всего | Была попытка | Подтверждены | Ещё не проверены | Пора проверить | Просрочены | Отложены сервером |",
                  "|---|---:|---:|---:|---:|---:|---:|---:|"]
        names = {"core":"Основные", "regional":"Региональные", "world":"Мировые"}
        for name,q in report.get("queues", {}).items():
            lines.append("| " + names.get(name,name) + " | " + " | ".join(str(q[k]) for k in
                         ("total","attempted","verified","unobserved","due","overdue","cooldown")) + " |")
        lines += ["","Очереди обслуживаются поочерёдно. Автоматический сбор ограничен числом источников и временем между проверками; прогресс незавершённой порции сохраняется. Полный обход не гарантирует доступность всех источников."]
    gallery = [row for row in report["sources"] if "card_observed" in row]
    if gallery:
        cards = sum(row["card_observed"] for row in gallery)
        echoes = sum(bool(row.get("appgallery", {}).get("country_echo")) for row in gallery)
        lines += ["", "## Региональные запросы AppGallery", "",
                  f"Карточки с версией получены в {cards} из {len(gallery)} запросов. "
                  f"Совпадений страны в карточке со страной запроса — {echoes}.",
                  "В таблице указаны исходные коды кнопки и совместимости. "
                  "Эти коды и страна в карточке не подтверждают возможность установки. Прочерк означает отсутствие данных.",
                  "", "| Источник | Запрос | Страна в карточке | Версия | btnDisable | nonAdaptType | Последняя попытка (UTC) |",
                  "|---|---|---|---|---:|---:|---|"]
        for row in gallery:
            version = row["version"] if row["card_observed"] else "—"
            info = row.get("appgallery", {})
            lines.append(f"| {row['id']} | {row['region']} | {info.get('country_echo') or '—'} | "
                         f"{version} | {info.get('btnDisable','—')} | {info.get('nonAdaptType','—')} | "
                         f"{timestamp(row['checked_at'])} |")
    explanations = {
        "country-or-mcc-unsupported":"Каталог сообщает, что страна или мобильный код страны (MCC) не поддерживается.",
        "ambiguous-status":"Публикация приостановлена, прекращена или её статус неизвестен. Уточнить причину нельзя.",
    }
    samsung = [r for r in report["sources"] if r["group"] == "galaxy-store" and r["status"] == "unresolved"]
    if samsung:
        lines += ["", "## Неподтверждённые карточки Galaxy Store", "",
                  "Ответ каталога не определяет возможность установки на конкретном устройстве.", "",
                  "| Источник | Страна | Код | Совпадение при повторе | Ответ магазина |", "|---|---|---|---|---|"]
        for row in samsung:
            detail = explanations.get(row.get("catalog_reason"),"Однозначной причины нет.")
            repeated = "Да" if row.get("catalog_repeated") else "Не подтверждено"
            lines.append(f"| {row['id']} | {row['region']} | {row['catalog_error']} | {repeated} | {detail} |")
    coverage=report.get("legal_coverage",{})
    if coverage.get("total"):
        lines += ["","## Покрытие юридических документов","",
                  f"Подтверждены по последнему состоянию: {coverage['currently_verified']}/{coverage['total']}; ранее подтверждённые эталоны: {coverage['confirmed']}; ошибки проверки: {coverage['failed']}.",
                  "Сигнал активности мониторинга не означает, что все документы доступны."]
        review = [r for r in report["sources"] if r["group"] == "legal"
                  and not ops.legal_current(r)]
        if review:
            lines += ["", "Неподтверждённые документы и открытые инциденты:", "",
                      "| Источник | Последняя попытка (UTC) | Текущий код | Что установлено |",
                      "|---|---|---|---|"]
            for row in review:
                lines.append("| " + " | ".join([row["id"], timestamp(row["checked_at"]),
                             row["failure"] or row["status"], legal_problem(row)]) + " |")
            lines += ["", "Ошибка чтения документа не доказывает его удаление или недоступность VK Музыки. "
                      "Юридический инцидент закрывается только после двух последовательных проверок с одинаковым подтверждённым текстом."]
    lines += ["","## Статистика работы (календарные периоды UTC)","",
              "| Дни | Проверки | Ошибки | HTTP-запросы | Повторные попытки | Изменения | Инциденты | Восстановления | Время сбора, с |",
              "|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for days in ("1","7","30"):
        c=report["periods"][days]
        lines.append("| "+days+" | "+" | ".join(str(c[k]) for k in ops.COUNTERS)+" |")
    lines += ["","## Перечень источников","","| Источник | Регион | Состояние | Последнее подтверждённое наличие | Последняя подтверждённая версия | Последняя проверка (UTC) | Последняя успешная проверка (UTC) | Следующая проверка (UTC) | Код ошибки | Код каталога |",
              "|---|---|---|---|---|---|---|---|---|---|"]
    for r in report["sources"]:
        status=STATUS_RU.get(r["status"],r["status"])+(" / просрочена проверка" if r["overdue"] else "")
        version = "" if "card_observed" in r else r["version"]
        lines.append("| "+" | ".join([r["id"],r["region"],status,LISTING_RU.get(r["listing"],r["listing"]),version,timestamp(r["checked_at"]),timestamp(r["last_success"]),timestamp(r["next_due"]),r["failure"],r.get("catalog_error","")])+" |")
    lines += ["","## Резервные копии состояния","","| Дата (UTC) | SHA-256 | Размер, байт |","|---|---|---:|"]
    for day,meta in sorted(manifest.items(),reverse=True):
        lines.append(f"| {day} | {meta['sha256']} | {meta['bytes']} |")
    lines += ["","Состояние в машиночитаемом формате, история событий и последние запуски: [status.json](status.json).",
              "Результат проверки каталога не доказывает возможность установки приложения на конкретное устройство.",
              "Срок хранения резервных копий применяется к текущему дереву ветки; история Git может сохранять более ранние объекты.",""]
    return "\n".join(lines).encode("utf-8")


def build_tree(path,parent,final=False,now=None):
    now=int(time.time()) if now is None else now
    sources=monitor.load_config()
    state=state_store.load(path,sources)
    raw=path.read_bytes()
    manifest=read_manifest(parent)
    additions={"state.json":raw}
    previous=set(manifest)
    if final:
        day=ops.utc_day(now)
        if day not in manifest:
            manifest[day]={"sha256":sha(raw),"bytes":len(raw)}
            blob=gzip.compress(raw,mtime=0)
            decompress_verified(blob,manifest[day])
            additions["backups/"+day+".json.gz"]=blob
        keep=retained(manifest)
        manifest={k:v for k,v in manifest.items() if k in keep}
    removals=["backups/"+day+".json.gz" for day in previous-set(manifest)]
    additions["backups/index.json"]=encoded(manifest)
    status=ops.report(state,sources,now)
    status["state_bytes"]=len(raw)
    status["backups"]=manifest
    additions["status.json"]=encoded(status)
    additions["scheduler.json"]=encoded({k:status[k] for k in ("heartbeat","last_scheduled","last_github_scheduled","last_cloudflare_scheduled","last_manual","last_trigger")})
    additions["README.md"]=markdown(status,manifest,len(raw))
    with tempfile.TemporaryDirectory() as temp:
        env={**os.environ,"GIT_INDEX_FILE":str(Path(temp)/"index")}
        git("read-tree",parent if parent else "--empty",env=env)
        rows=[]
        for name,data in additions.items():
            ident=git("hash-object","-w","--stdin",data=data,env=env).decode().strip()
            rows.append(f"100644 {ident}\t{name}\n")
        rows += [f"0 {'0'*40}\t{name}\n" for name in removals]
        git("update-index","--index-info",data="".join(rows).encode(),env=env)
        return git("write-tree",env=env).decode().strip()


def restore(path,parent,day,expected):
    sources=monitor.load_config()
    if not path.exists():
        raise ValueError("Missing current state; use offline recovery")
    current=state_store.load(path,sources)
    if current["pending"]:
        raise ValueError("Deliver current pending events before restoring")
    raw=backup_bytes(parent,day,expected)
    backup=state_store.validate(json.loads(raw),sources)
    if backup["pending"]:
        raise ValueError("Choose a backup with an empty notification queue")
    for name,r in backup["sources"].items():
        old=current["sources"].get(name,{})
        r.pop("candidate",None)
        r["sequence"]=max(r.get("sequence",0),old.get("sequence",0))
        if old.get("retry_at",0)>r.get("retry_at",0):
            r["retry_at"]=old["retry_at"]
    # Preserve sequence counters even for sources added after the backup.
    for name,r in current["sources"].items():
        if name not in backup["sources"]:
            backup["sources"][name]={"sequence":r.get("sequence",0)}
            if r.get("retry_at"):
                backup["sources"][name]["retry_at"]=r["retry_at"]
    if "ops" in current:
        backup["ops"]=current["ops"]
    state_store.save(path,backup,sources)


def fallback_gate(path, now=None):
    now = int(time.time()) if now is None else now
    state = state_store.load(path, monitor.load_config()) if path.exists() else None
    return ops.fallback_due(state, now)


def overdue_details(report):
    rows = sorted((r for r in report["sources"] if r["overdue"]),
                  key=lambda r: (r["next_due"], r["id"]))
    counts = ", ".join(f"{name}={q['overdue']}" for name,q in report["queues"].items())
    lines = [f"Overdue: {len(rows)} ({counts})", "",
             "Source | Last check (UTC) | Due (UTC)", "---|---|---"]
    for row in rows[:20]:
        lines.append(f"`{row['id']}` | {timestamp(row['checked_at'])} | {timestamp(row['next_due'])}")
    if len(rows) > 20:
        lines.extend(["", f"Showing the oldest 20 of {len(rows)}."])
    return "\n".join(lines)


def watchdog(path,repo,now=None,parent="",load_failed=False,sender=None):
    now=int(time.time()) if now is None else now
    try:
        if load_failed:
            level,reason="critical","state branch fetch or read failed"
        elif not path.exists():
            level,reason="warning","state branch not initialized"
        else:
            report=ops.report(state_store.load(path,monitor.load_config()),monitor.load_config(),now)
            level,reason=ops.health(report,now)
            if parent:
                manifest=read_manifest(parent)
                if manifest:
                    latest=max(manifest)
                    backup_bytes(parent,latest,manifest[latest]["sha256"])
                elif report["first_heartbeat"] and now-report["first_heartbeat"]>86400:
                    level,reason="critical","daily backup missing"
    except (ValueError,OSError,TypeError,EOFError,subprocess.CalledProcessError):
        level,reason="critical","state failed integrity validation"
    if sender is not None:
        sender(level, "R2 state read failed" if load_failed else reason)
        return level
    title="[VK Monitor] watchdog: infrastructure"
    endpoint=f"repos/{repo}/issues"
    pages=monitor.gh_api(endpoint+"?state=open&per_page=100",paginate=True)
    existing=next((i for p in pages for i in p if i.get("title")==title and "pull_request" not in i and i["user"]["login"]=="github-actions[bot]"),None)
    if existing and reason == "state branch not initialized":
        created=dt.datetime.fromisoformat(existing["created_at"].replace("Z","+00:00")).timestamp()
        if now-created>=10800:
            level,reason="critical","state branch still missing after 3 hours"
    if reason == "one or more sources overdue":
        reason += "\n\n" + overdue_details(report)
    marker="<!-- vk-watchdog:"+level+":"+hashlib.sha256(reason.encode()).hexdigest()+" -->"
    body=f"Status: {level}\n\nReason: {reason}\n\n{marker}"
    if level=="healthy":
        if existing:
            item=endpoint+"/"+str(existing["number"])
            monitor.gh_api(item,"PATCH",{"state":"closed","state_reason":"completed"})
    elif not existing:
        monitor.gh_api(endpoint,"POST",{"title":title,"body":body})
    else:
        item=endpoint+"/"+str(existing["number"])
        if marker not in (existing.get("body") or ""):
            monitor.gh_api(item,"PATCH",{"body":body})
    print(f"Watchdog: {level}: {reason}")
    return level


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("command",choices=("tree","diagnostics","restore","watchdog","fallback-gate"))
    p.add_argument("--state",type=Path,required=True)
    p.add_argument("--parent",default="")
    p.add_argument("--final",action="store_true")
    p.add_argument("--date",default="")
    p.add_argument("--sha256",default="")
    p.add_argument("--load-failed",action="store_true")
    a=p.parse_args()
    if a.command=="tree":
        print(build_tree(a.state,a.parent,a.final))
    elif a.command=="diagnostics":
        print(json.dumps(ops.report(state_store.load(a.state,monitor.load_config()),monitor.load_config(),int(time.time())),indent=2))
    elif a.command=="restore":
        restore(a.state,a.parent,a.date,a.sha256)
    elif a.command=="fallback-gate":
        print("skip=" + str(not fallback_gate(a.state)).lower())
    else:
        if watchdog(a.state,os.environ["GITHUB_REPOSITORY"],parent=a.parent,load_failed=a.load_failed)=="critical":
            raise SystemExit(1)
