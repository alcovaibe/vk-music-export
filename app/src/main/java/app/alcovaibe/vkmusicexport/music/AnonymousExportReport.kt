package app.alcovaibe.vkmusicexport.music

import kotlinx.serialization.json.*

/** An allowlist, not redaction of the detailed report. Never serialize a task, file or source. */
internal fun anonymousExportReport(snapshot: ExportSnapshot,errors: Map<MusicError,Int>): String=buildJsonObject {
    put("schema",1);put("kind","github_issue_summary");put("anonymous",true)
    put("version",app.alcovaibe.vkmusicexport.BuildConfig.VERSION_NAME)
    put("version_code",app.alcovaibe.vkmusicexport.BuildConfig.VERSION_CODE)
    put("state",snapshot.status.takeIf{it in setOf("EMPTY","READY","QUEUED","RUNNING","PAUSED","FINISHED","FINISHED_WITH_ERRORS")}?:"UNKNOWN")
    put("selected",snapshot.total.coerceAtLeast(0));put("saved",snapshot.done.coerceAtLeast(0))
    put("failed",snapshot.failed.coerceAtLeast(0));put("source_issues",snapshot.sourceIssues.coerceAtLeast(0))
    putJsonObject("error_counts"){errors.toSortedMap(compareBy{it.name}).forEach{(code,count)->put(code.name,count.coerceAtLeast(0))}}
}.toString()
