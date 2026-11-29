package app.alcovaibe.vkmusicexport.diagnostics

import kotlinx.serialization.json.*
import java.io.File
import java.io.FileOutputStream
import java.nio.file.Files
import java.nio.file.StandardCopyOption
import java.time.Instant
import java.util.Collections
import java.util.IdentityHashMap
import java.util.UUID

/** Structural stack traces only: Throwable messages, URLs, paths and input text never enter a report. */
internal object ExceptionSnapshot {
    private fun symbol(value: String)=value.take(240).takeIf{Regex("[A-Za-z0-9_.$<>-]+").matches(it)}?:"omitted"
    fun capture(error: Throwable): JsonObject {
        val seen=Collections.newSetFromMap(IdentityHashMap<Throwable,Boolean>())
        val pending=java.util.ArrayDeque<Pair<String,Throwable>>();pending.add("root" to error)
        val chain=buildJsonArray {
            while(pending.isNotEmpty()&&seen.size<8) {
                val (relation,current)=pending.removeFirst()
                if(!seen.add(current))continue
                add(buildJsonObject {
                    put("relation",relation);put("class",symbol(current.javaClass.name))
                    put("frames",buildJsonArray {current.stackTrace.take(40).forEach {frame->
                        // Authentication internals are intentionally excluded, even in a crash stack.
                        if(!Regex("auth|credential|oauth|login",RegexOption.IGNORE_CASE).containsMatchIn(frame.className+"."+frame.methodName))
                            add(buildJsonObject{put("class",symbol(frame.className));put("method",symbol(frame.methodName));put("line",frame.lineNumber)})
                    }})
                })
                current.cause?.let{pending.add("cause" to it)}
                current.suppressed.take(3).forEach{pending.add("suppressed" to it)}
            }
        }
        return buildJsonObject {put("class",symbol(error.javaClass.name));put("chain",chain)}
    }
}

/** Separate durable files survive journal rotation and background-only process restarts. */
internal class CrashSnapshots(private val root: File) {
    @Synchronized fun save(record: JsonObject) {
        check(root.isDirectory||root.mkdirs())
        val bytes=record.toString().toByteArray(Charsets.UTF_8);require(bytes.size<=MAX_BYTES)
        val file=File(root,"${System.currentTimeMillis()}-${UUID.randomUUID()}.json")
        val tmp=File(root,file.name+".tmp")
        try {
            FileOutputStream(tmp).use{it.write(bytes);it.fd.sync()}
            Files.move(tmp.toPath(),file.toPath(),StandardCopyOption.REPLACE_EXISTING)
            files().drop(5).forEach{it.delete()}
        }finally{tmp.delete()}
    }
    @Synchronized fun read(): JsonArray=buildJsonArray {
        files().take(5).forEach {file->
            if(file.length()<=MAX_BYTES)runCatching{Json.parseToJsonElement(file.readText()).jsonObject}.getOrNull()?.let{add(it)}
        }
    }
    private fun files()=root.listFiles().orEmpty().filter{it.isFile&&it.extension=="json"}.sortedByDescending{it.name}
    companion object {
        const val MAX_BYTES=128*1024
        fun record(error: Throwable,pid: Int,mainThread: Boolean)=buildJsonObject {
            put("time",Instant.now().toString());put("pid",pid);put("main_thread",mainThread)
            put("exception",ExceptionSnapshot.capture(error))
        }
    }
}
