package app.alcovaibe.vkmusicexport.diagnostics

import android.app.*
import android.content.Context
import android.os.*
import kotlinx.serialization.json.*
import java.io.File
import java.time.Instant
import java.util.concurrent.*
import java.util.concurrent.atomic.AtomicLong

object Diagnostics {
    private data class Item(val json: String? = null, val action: (() -> Unit)? = null)
    private val queue = ArrayBlockingQueue<Item>(1024)
    private val sequence = AtomicLong()
    private val lost = AtomicLong()
    private val totalLost = AtomicLong()
    private val ioFailures = AtomicLong()
    private val main = Handler(Looper.getMainLooper())
    private val monitor = Executors.newSingleThreadScheduledExecutor { r -> Thread(r, "diagnostics-watchdog").apply { isDaemon = true } }
    private var journal: RunJournal? = null
    private lateinit var app: Context
    private var crashes: CrashSnapshots?=null
    private val authorizationScreens=java.util.concurrent.atomic.AtomicInteger()
    fun authorizationScreen(open: Boolean){if(open)authorizationScreens.incrementAndGet()else authorizationScreens.updateAndGet{(it-1).coerceAtLeast(0)}}
    fun interaction(kind: String){if(authorizationScreens.get()==0)event("ui_interaction",mapOf("kind" to kind))}
    fun failure(type: String,error: Throwable,fields: Map<String,Any?> = emptyMap()){event(type,fields+mapOf("exception" to ExceptionSnapshot.capture(error)))}
    @Volatile private var enabled = false
    private val pingPending = java.util.concurrent.atomic.AtomicBoolean(false)
    @Volatile private var pingSent = SystemClock.elapsedRealtime()
    @Volatile private var foreground = false
    @Volatile private var writerAlive = false
    private var lastStall = false
    fun start(context: Context) {
        if (enabled) return
        app = context; crashes=CrashSnapshots(File(context.noBackupFilesDir,"diagnostic-crashes")); enabled = true
        Thread({
            writerAlive = true
            try { journal = RunJournal(File(app.noBackupFilesDir, "diagnostics"), monotonicNanos = SystemClock::elapsedRealtimeNanos) } catch (_: Exception) { ioFailures.incrementAndGet() }
            var lastSync = SystemClock.elapsedRealtime()
            while (true) {
                val item = queue.poll(500, TimeUnit.MILLISECONDS)
                try {
                    item?.json?.let { journal?.append(it) }
                    item?.action?.invoke()
                    if (SystemClock.elapsedRealtime() - lastSync >= 1000) {
                        journal?.sync(); lastSync = SystemClock.elapsedRealtime()
                    }
                } catch (_: Exception) { ioFailures.incrementAndGet() }
            }
        }, "diagnostics-writer").apply { isDaemon = true; start() }
        event("process_attach", mapOf("pid" to Process.myPid(), "api" to Build.VERSION.SDK_INT,
            "android" to Build.VERSION.RELEASE, "manufacturer" to Build.MANUFACTURER, "model" to Build.MODEL))
        val previousHandler = Thread.getDefaultUncaughtExceptionHandler()
        Thread.setDefaultUncaughtExceptionHandler { thread, error ->
            try {
                // Sync directly before touching the bounded asynchronous writer queue.
                val record=CrashSnapshots.record(error,Process.myPid(),thread===Looper.getMainLooper().thread)
                runCatching{crashes?.save(record)}
                event("uncaught_exception",mapOf("main_thread" to (thread===Looper.getMainLooper().thread),"exception" to record["exception"]))
                val done = CountDownLatch(1)
                queue.offer(Item(action = { try { journal?.sync() } finally { done.countDown() } }))
                done.await(750, TimeUnit.MILLISECONDS)
            }catch(_: Throwable) {
                // A diagnostic failure (including an exhausted heap) must not replace the original crash.
            }finally {
                previousHandler?.uncaughtException(thread, error) ?: Process.killProcess(Process.myPid())
            }
        }
        var healthTick = 0
        monitor.scheduleAtFixedRate({
            if (++healthTick % 10 == 0 || lost.get() > 0) event("journal_health", mapOf("dropped_total" to totalLost.get(),"io_failures" to ioFailures.get()))
            val lag = if(pingPending.get()) SystemClock.elapsedRealtime() - pingSent else 0L
            val stalled = foreground && lag > 5000
            if (stalled && !lastStall) event("main_thread_stall", mapOf("lag_ms" to lag,
                "detector" to "background_elapsedRealtime_vs_main_handler_ack", "not_platform_anr" to true))
            if (!stalled && lastStall) event("main_thread_recovered", mapOf("lag_ms" to lag))
            lastStall = stalled
            // One outstanding ping; a blocked main thread cannot accumulate runnable objects.
            if (pingPending.compareAndSet(false,true)) {
                pingSent=SystemClock.elapsedRealtime()
                main.post { pingPending.set(false) }
            }
        }, 1, 1, TimeUnit.SECONDS)
    }
    fun foreground(value: Boolean) { foreground = value }
    @Synchronized fun event(type: String, fields: Map<String, Any?> = emptyMap()) {
        if (!enabled || !DiagnosticPolicy.allowed(type,fields)) return
        if(authorizationScreens.get()>0&&type !in setOf("uncaught_exception","journal_health","main_thread_stall","main_thread_recovered")&&
            !type.startsWith("activity_")&&!type.startsWith("network_"))return
        fun record(name: String, data: Map<String, Any?>): Item {
            val seq = sequence.incrementAndGet()
            return Item(buildJsonObject {
                put("capture_seq", seq); put("time", Instant.now().toString()); put("wall_ms", System.currentTimeMillis())
                put("elapsed_ns", SystemClock.elapsedRealtimeNanos()); put("type", name)
                put("data", buildJsonObject { data.forEach { (k,v) -> when (v) {
                    is JsonElement -> put(k,v)
                    is Boolean -> put(k,v); is Number -> put(k,v); null -> put(k, JsonNull)
                    else -> put(k,v.toString().take(4096))
                } } })
            }.toString())
        }
        val dropped = lost.getAndSet(0)
        if (dropped > 0 && !queue.offer(record("queue_loss", mapOf("count" to dropped)))) lost.addAndGet(dropped)
        if (!queue.offer(record(type, fields))) { lost.incrementAndGet(); totalLost.incrementAndGet() }
    }
    fun action(name: String) = event("app_action", mapOf("action" to name))
    fun button(name: String) = event("native_button", mapOf("action" to name))
    fun hasPreviousRun(): Boolean {
        check(Looper.myLooper()!=Looper.getMainLooper())
        val future=CompletableFuture<Boolean>()
        if(!queue.offer(Item(action={future.complete(journal?.previous()!=null)}),3,TimeUnit.SECONDS))return false
        return future.get(5,TimeUnit.SECONDS)
    }
    private fun writerHealth() = buildJsonObject {
        put("pending_loss", lost.get())
        put("current_process_total_dropped", totalLost.get())
        put("current_process_io_failures", ioFailures.get())
        put("writer_alive", writerAlive)
        put("health_scope", "exporting process; prior runs only have persisted loss markers")
    }

    fun export(previous: Boolean = false): String {
        check(Looper.myLooper() != Looper.getMainLooper())
        val future = CompletableFuture<String>()
        check(queue.offer(Item(action = {
            try {
                val j = checkNotNull(journal) { "Journal unavailable" }; j.sync()
                val id = if (previous) j.previous() ?: error("No previous run") else j.runId
                val output = java.io.StringWriter()
                j.writeExport(output, id, writerHealth(), crashRecords=crashes?.read())
                future.complete(output.toString())
            } catch (e: Exception) { future.completeExceptionally(e) }
        }), 3, TimeUnit.SECONDS)) { "Journal busy" }
        return future.get(10, TimeUnit.SECONDS)
    }

    /**
     * The sharing path must not construct a multi-megabyte String or JsonObject
     * in the app heap. Write the same valid JSON schema straight to a cache file
     * on the single journal writer thread, then atomically replace the old export.
     */
    fun exportToFile(previous: Boolean = false): File {
        check(Looper.myLooper() != Looper.getMainLooper())
        val future = CompletableFuture<File>()
        check(queue.offer(Item(action = {
            try {
                val j = checkNotNull(journal) { "Journal unavailable" }; j.sync()
                val id = if (previous) j.previous() ?: error("No previous run") else j.runId
                val dir = File(app.cacheDir, "diagnostic-export").apply { check(isDirectory || mkdirs()) }
                val file = File(dir, if (previous) "vk-music-diagnostics-previous.json" else "vk-music-diagnostics.json")
                val temporary = File(dir, file.name + ".tmp")
                try {
                    temporary.outputStream().bufferedWriter(Charsets.UTF_8).use {
                        j.writeExport(it, id, writerHealth(), crashRecords=crashes?.read())
                    }
                    java.nio.file.Files.move(temporary.toPath(), file.toPath(),
                        java.nio.file.StandardCopyOption.REPLACE_EXISTING)
                    future.complete(file)
                } finally { temporary.delete() }
            } catch (e: Exception) { future.completeExceptionally(e) }
        }), 3, TimeUnit.SECONDS)) { "Journal busy" }
        return future.get(10, TimeUnit.SECONDS)
    }

    fun shareFile(json: String,previous: Boolean=false): File {
        val dir = File(app.cacheDir, "diagnostic-export").apply { mkdirs() }
        // One export file per menu action; retained journals are bounded to five runs.
        return File(dir, if(previous)"vk-music-diagnostics-previous.json" else "vk-music-diagnostics.json").apply { writeText(json) }
    }
}
