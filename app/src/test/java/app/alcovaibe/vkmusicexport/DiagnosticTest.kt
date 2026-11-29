package app.alcovaibe.vkmusicexport

import app.alcovaibe.vkmusicexport.diagnostics.*
import kotlinx.serialization.json.*
import org.junit.Test
import org.junit.Assert.*
import java.io.File
import java.nio.file.Files

class DiagnosticTest {
    @Test fun urlRedactionIsDenyByDefault() {
        val secrets=listOf("+79991234567","pAssw0rd","123456","vk1.a.secret","cookieSecret","short")
        for(s in secrets) {
            listOf("https://id.vk.com/auth?phone=$s&password=$s#code=$s", "https://$s.evil.test/login/$s",
                "https://vk.ru/$s/callback/$s", "intent://$s#Intent;token=$s;end", "data:text/html,$s",
                "https://user:$s@vk.ru/login", "https://vk.ru/%2B79991234567/$s").forEach { raw ->
                assertFalse(Privacy.url(raw),Privacy.url(raw).contains(s))
            }
        }
        assertEquals("https://id.vk.com/auth[parameters-omitted]", Privacy.url("https://id.vk.com/auth?x=y"))
        assertFalse(Privacy.url("https://vk.ru/music/playlist/123_456_secret").contains("secret"))
    }
    @Test fun arbitraryMessagesAndCodesNeverSurvive() {
        for(s in listOf("short", "password=abc", "1234", "token=foo", "TypeError: password=abc", "Bearer abc")) {
            assertFalse(Privacy.messageKind(s).contains(s))
            assertEquals("OTHER_CODE_OMITTED", Privacy.code(s))
        }
        assertEquals("TypeError",Privacy.messageKind("TypeError: code 123456"))
        assertEquals("[unexpected-agent-omitted]",Privacy.agent("password=short"))
    }
    @Test fun aliasesCorrelateResourcesWithoutQueriesOrRawSecrets() {
        val a=Privacy.resource("https://private-host.test/path/private-secret?phone=79991234567#token")
        val b=Privacy.resource("https://private-host.test/path/private-secret?password=different")
        val c=Privacy.resource("https://another-host.test/path/private-secret")
        val d=Privacy.resource("https://private-host.test/another-path")
        assertEquals(a["resource_id"],b["resource_id"])
        assertEquals(a["origin_id"],d["origin_id"])
        assertNotEquals(a["origin_id"],c["origin_id"])
        assertNotEquals(a["resource_id"],d["resource_id"])
        for(secret in listOf("private-host","private-secret","79991234567","different")) assertFalse(a.toString().contains(secret))
        assertEquals(a["resource_id"],Privacy.resource("https://private-host.test/path/private-secret","source")["source_resource_id"])
    }
    @Test fun errorCategoriesKeepNoPageText() {
        val examples=mapOf("CORS password=secret" to "cors","Error with Permissions-Policy header secret" to "permissions_policy",
            "Third-party cookie code=123456" to "cookie_policy","WebAuthn token=secret" to "webauthn",
            "Failed to load module secret" to "script_module_load","Content Security Policy secret" to "csp")
        examples.forEach{(message,kind)->assertEquals(kind,Privacy.messageKind(message))}
        assertEquals("ERR_BLOCKED_BY_CLIENT",Privacy.networkError("token=secret net::ERR_BLOCKED_BY_CLIENT"))
        assertNull(Privacy.networkError("net::ERR_PRIVATE_SECRET"))
    }
    @Test fun interruptedTailExportsValidJsonAndPreviousSurvivesRestart() {
        val root=Files.createTempDirectory("journal").toFile()
        try {
            val first=RunJournal(root,"001")
            first.append("{\"type\":\"before_kill\"}"); first.close()
            File(root,"001/0.ndjson").appendText("{\"type\":\"interrupted")
            val second=RunJournal(root,"002")
            assertEquals("001",second.previous())
            val data=Json.parseToJsonElement(second.export("001")).jsonObject
            assertEquals(1,data["recovery_invalid_records"]!!.jsonPrimitive.int)
            assertEquals("before_kill",data["events"]!!.jsonArray.single().jsonObject["type"]!!.jsonPrimitive.content)
            second.close()
        } finally { root.deleteRecursively() }
    }
    @Test fun startupVersionMetadataSurvivesEventRotation() {
        val root=Files.createTempDirectory("journal-meta").toFile()
        try {
            val journal=RunJournal(root,"001",segmentLimit=12_000)
            journal.append("{\"type\":\"application_create\",\"data\":{\"version\":\"0.3.3\"}}")
            repeat(70) {journal.append(buildJsonObject{put("type","test");put("padding","x".repeat(1500))}.toString())}
            val data=Json.parseToJsonElement(journal.export()).jsonObject
            assertTrue(data["history_truncated"]!!.jsonPrimitive.boolean)
            assertTrue(data["startup_snapshot"]!!.jsonArray.any{it.jsonObject["data"]?.jsonObject?.get("version")?.jsonPrimitive?.content=="0.3.3"})
            journal.close()
        } finally {root.deleteRecursively()}
    }
    @Test fun capsFiveRunsAndSegmentsWithExplicitRotationAndSequence() {
        val root=Files.createTempDirectory("journal").toFile()
        try {
            repeat(8) { i ->
                val journal=RunJournal(root,"run-$i",segmentLimit=12_000)
                repeat(70) { journal.append(buildJsonObject {put("type","test");put("padding","x".repeat(1500))}.toString()) }
                val data=Json.parseToJsonElement(journal.export()).jsonObject
                assertTrue(data["history_truncated"]!!.jsonPrimitive.boolean)
                val events=data["events"]!!.jsonArray.map{it.jsonObject}
                assertTrue(events.any{it["type"]!!.jsonPrimitive.content=="segment_rotation"})
                val seq=events.map{it["seq"]!!.jsonPrimitive.long}
                assertEquals(seq.sorted().distinct(),seq)
                assertTrue(events.all{it["run_id"]!!.jsonPrimitive.content=="run-$i" && it["elapsed_ns"]!=null && it["time"]!=null})
                journal.close()
                assertTrue(root.listFiles()!!.size<=5)
                assertTrue(root.walkTopDown().filter{it.isFile}.sumOf{it.length()}<=5*2*12_000)
            }
        } finally {root.deleteRecursively()}
    }
    @Test fun bundledReportKeepsCrashRunAcrossIntermediateBackgroundRestartsAndFiltersOldAuth() {
        val root=Files.createTempDirectory("diagnostic-bundle").toFile()
        try {
            RunJournal(root,"001").useJournal {journal->
                journal.append("{\"type\":\"playback_selection\",\"data\":{\"accepted\":true}}")
                journal.append("{\"type\":\"uncaught_exception\",\"data\":{\"kind\":\"test\"}}")
                // Legacy records bypassed the new capture boundary: export must remove them too.
                File(root,"001/0.ndjson").appendText("{\"type\":\"native_auth_phase\",\"data\":{\"stage\":\"secret-login\"}}\n")
            }
            RunJournal(root,"002").useJournal{it.append("{\"type\":\"process_attach\"}")}
            RunJournal(root,"003").useJournal {journal->
                journal.append("{\"type\":\"process_attach\"}")
                val report=Json.parseToJsonElement(journal.export()).jsonObject
                assertEquals("003",report.getValue("run_id").jsonPrimitive.content)
                val recent=report.getValue("recent_runs").jsonArray
                assertEquals(2,recent.size)
                assertTrue(recent.any{it.jsonObject.getValue("events").jsonArray.any{event->event.jsonObject["type"]?.jsonPrimitive?.content=="uncaught_exception"}})
                assertFalse(report.toString().contains("secret-login"))
                assertFalse(report.toString().contains("native_auth_phase"))
            }
        }finally{root.deleteRecursively()}
    }
    @Test fun exceptionSnapshotsKeepCauseClassesAndFrameworkFramesWithoutMessages() {
        val error=IllegalStateException("password=VERY_SECRET",java.io.IOException("https://secret/token"))
        error.addSuppressed(IllegalArgumentException("otp=183947"))
        val result=ExceptionSnapshot.capture(error)
        val raw=result.toString()
        assertTrue(raw.contains("java.lang.IllegalStateException"))
        assertTrue(raw.contains("java.io.IOException"))
        assertTrue(raw.contains("java.lang.IllegalArgumentException"))
        assertTrue(result.getValue("chain").jsonArray.all{it.jsonObject.getValue("frames").jsonArray.isNotEmpty()})
        for(secret in listOf("VERY_SECRET","https://secret","183947","password="))assertFalse(raw.contains(secret))
    }
    @Test fun crashSnapshotsSurviveRunRotationAndRemainBounded() {
        val root=Files.createTempDirectory("diagnostic-crashes").toFile()
        try {
            repeat(8){CrashSnapshots(root).save(CrashSnapshots.record(IllegalArgumentException("secret"),it,false))}
            val restored=CrashSnapshots(root).read()
            assertEquals(5,restored.size)
            assertEquals(5,root.listFiles()!!.size)
            assertFalse(restored.toString().contains("secret"))
        }finally{root.deleteRecursively()}
    }
    @Test fun authorizationEventsAndFieldsAreExcludedButMusicActionsRemain() {
        for(event in listOf("native_auth_phase","native_auth_failed","native_access_renewal","browser_provider"))
            assertFalse(DiagnosticPolicy.allowed(event,emptyMap()))
        assertFalse(DiagnosticPolicy.allowed("native_button",mapOf("action" to "native_auth_submit_code")))
        assertFalse(DiagnosticPolicy.allowed("native_music_request",mapOf("stage" to "identity")))
        assertFalse(DiagnosticPolicy.allowed("example",mapOf("token" to "secret")))
        assertTrue(DiagnosticPolicy.allowed("native_button",mapOf("action" to "playback_next")))
        assertTrue(DiagnosticPolicy.allowed("playback_error",mapOf("code" to 2001)))
    }
    private inline fun RunJournal.useJournal(block: (RunJournal)->Unit) {try{block(this)}finally{close()}}

}
