package app.alcovaibe.vkmusicexport

import app.alcovaibe.vkmusicexport.diagnostics.Diagnostics
import org.junit.Assert.assertFalse

/** Scan the entire real export, including secrets crossing a buffer boundary. */
internal fun assertDiagnosticReportExcludes(vararg secrets: String) {
    require(secrets.isNotEmpty()&&secrets.all{it.isNotEmpty()})
    val overlap=secrets.maxOf{it.length}-1
    Diagnostics.exportToFile().reader(Charsets.UTF_8).use { reader ->
        val buffer=CharArray(4096)
        var tail=""
        while(true) {
            val count=reader.read(buffer)
            if(count<0)break
            val text=tail+String(buffer,0,count)
            for(secret in secrets)assertFalse("Credential appeared in diagnostic export",text.contains(secret))
            tail=text.takeLast(overlap)
        }
    }
}
