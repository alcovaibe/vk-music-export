package app.alcovaibe.vkmusicexport.music

import org.junit.Assert.*
import org.junit.Test
import kotlinx.serialization.json.*

class AnonymousExportReportTest {
    @Test fun onlyAllowedCountersEnumsAndBuildIdentityLeaveTheIssueExport() {
        val private="PRIVATE_TOKEN_title_песня_/storage/emulated/0/secret.mp3_https://vk.com/?token=secret"
        val snapshot=ExportSnapshot(status=private,total=2,done=1,failed=1,account=987654321,
            queueId=private,savedTitles=listOf(private),currentTask=AudioExportTask(private,
                NativeTrack("987654321_123456789",private,private,1,accessKey=private),listOf(private),1))
        val text=anonymousExportReport(snapshot,mapOf(MusicError.HTTP to 1))
        listOf(private,"987654321","123456789","/storage","https://","secret","песня","token","account","path","track","title").forEach{assertFalse(it,text.contains(it,true))}
        val report=Json.parseToJsonElement(text).jsonObject
        assertEquals("UNKNOWN",report.getValue("state").jsonPrimitive.content)
        assertEquals(setOf("schema","kind","anonymous","version","version_code","state","selected","saved","failed","source_issues","error_counts"),report.keys)
        assertEquals(1,report.getValue("error_counts").jsonObject.getValue("HTTP").jsonPrimitive.int)
    }
}
