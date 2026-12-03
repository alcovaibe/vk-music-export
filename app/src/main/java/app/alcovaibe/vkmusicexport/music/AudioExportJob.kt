package app.alcovaibe.vkmusicexport.music

import android.app.*
import android.app.job.*
import android.content.*
import app.alcovaibe.vkmusicexport.MainActivity
import app.alcovaibe.vkmusicexport.R
import app.alcovaibe.vkmusicexport.diagnostics.Diagnostics
import kotlinx.coroutines.*
import kotlinx.coroutines.flow.*
import java.io.File
import java.util.concurrent.atomic.AtomicBoolean
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock

internal object AudioExportRuntime {
    const val OPEN_EXTRA="open_music_downloads"
    const val JOB_ID=10051;const val NOTIFICATION_ID=10052;const val CHANNEL="music-downloads"
    private val scope=CoroutineScope(SupervisorJob()+Dispatchers.IO)
    private var readiness: RetryableReadiness?=null
    private val controls=Mutex()
    private var friendMigration: Job?=null
    private lateinit var app: Context
    private lateinit var database: AudioExportStore
    private lateinit var engine: AudioExportEngine
    val active=AtomicBoolean(false)
    private val mutable=MutableStateFlow(ExportSnapshot());val state=mutable.asStateFlow()
    @Synchronized private fun readiness(context: Context): Deferred<Unit> {
        if(readiness==null) {
            app=context.applicationContext
            readiness=RetryableReadiness(scope) {
                if(::database.isInitialized)database.close()
                database=AudioExportStore(app)
                engine=AudioExportEngine(database,SharedAudioStore(app),File(app.cacheDir,"audio-export-transfer"),
                    api=VkAudioClient(sessions=MusicSessions.get(app)),credential={queueAccess()},accountGuard={queueAccess();Unit})
                engine.recover();refresh()
                // A background, bounded migration runs only while no music job owns
                // the queue. New operations take the same mutex between batches.
                if(friendMigration==null)friendMigration=scope.launch {
                    delay(500)
                    try {
                        while(isActive) {
                            var completed=false;var retry=false
                            controls.withLock {
                                if(!active.get()&&state.value.status!="QUEUED"&&
                                    !DuplicateCheckRuntime.transferring&&!MaintenanceRuntime.busy) {
                                    val result=FriendFolderMigration(app,database).run()
                                    Diagnostics.event("friend_folder_migration",mapOf(
                                        "moved" to result.moved,"skipped" to result.skipped,
                                        "failures" to result.failures,"playlists" to result.playlists,
                                        "remaining" to result.more))
                                    completed=!result.more
                                    retry=result.more
                                }else retry=true
                            }
                            if(completed)break
                            if(retry)delay(1200L)else break
                        }
                    }catch(e: CancellationException){throw e}
                     catch(_: Exception) {
                        Diagnostics.event("friend_folder_migration",mapOf("status" to "retry_on_restart"))
                    }
                }
            }
        }
        return readiness!!.deferred()
    }
    private suspend fun queueAccess(): MusicAccess {
        val owner=database.account()
        musicCheck(owner>0,MusicError.QUEUE_ACCOUNT)
        var access=MusicSessions.get(app).current()
        if(access.accountId==null) {
            val ownerProof=VkAudioClient(sessions=MusicSessions.get(app)).accountOwner(access)
            MusicAccessStore(app).replace(access,access.withSession(accountId=ownerProof))
            access=MusicSessions.get(app).current()
        }
        musicCheck(access.accountId==owner,MusicError.ACCOUNT_CHANGED)
        return access
    }
    suspend fun initialize(context: Context) {
        try{readiness(context).await()}
        catch(e: CancellationException){throw e}
        catch(_: Exception){mutable.update{it.copy(status="PAUSED",error=MusicError.STORAGE)};throw MusicFailure(MusicError.STORAGE)}
    }
    suspend fun replace(context: Context,tasks: List<AudioExportTask>,sourceIssues: Int=0,account: Long=0,
        sources: List<ExportSourceFailure> = emptyList()) {
        musicCheck(!DuplicateCheckRuntime.transferring&&!MaintenanceRuntime.busy,MusicError.BUSY)
        initialize(context);controls.withLock {
            musicCheck(!active.get()&&state.value.status!="QUEUED",MusicError.BUSY)
            musicCheck(!DuplicateCheckRuntime.transferring&&!MaintenanceRuntime.busy,MusicError.BUSY)
            database.replace(tasks.distinctBy{it.key},sourceIssues,account,sources);refresh()
        }
    }
    suspend fun start(context: Context,retryFailed: Boolean=false) {
        musicCheck(!DuplicateCheckRuntime.transferring&&!MaintenanceRuntime.busy,MusicError.BUSY)
        initialize(context);controls.withLock {
        musicCheck(!DuplicateCheckRuntime.transferring&&!MaintenanceRuntime.busy,MusicError.BUSY)
        if(active.get()||state.value.status=="QUEUED")return
        if(retryFailed)database.retryFailed()
        if(!database.snapshot().unfinished){refresh();return}
        musicCheck(database.account()>0,MusicError.QUEUE_ACCOUNT)
        database.status("QUEUED");refresh()
        settleQueueScheduling(schedule={
            withContext(Dispatchers.Main) {
                    BackgroundTransport.startExport(context)
            }
        },settled={accepted->
            withContext(Dispatchers.IO) {
                if(!accepted&&database.snapshot().status=="QUEUED"){database.status("PAUSED");refresh()}
                Diagnostics.event("audio_queue_schedule",mapOf("accepted" to accepted,"transport" to if(BackgroundTransport.usesUserInitiatedJobs(android.os.Build.VERSION.SDK_INT)) "user_initiated_job" else "foreground_service"))
            }
        })
        }
    }
    suspend fun bindAccount(context: Context,owner: Long) {
        initialize(context);controls.withLock {
            musicCheck(!active.get()&&state.value.status!="QUEUED"&&!DuplicateCheckRuntime.transferring&&!MaintenanceRuntime.busy,MusicError.BUSY)
            val access=MusicSessions.get(context).current()
            val proof=VkAudioClient(sessions=MusicSessions.get(context)).library(access)
            musicCheck(proof.owner==owner,MusicError.ACCOUNT_CHANGED)
            MusicAccessStore(context).replace(access,access.withSession(accountId=owner))
            database.bindAccount(owner);refresh()
        }
    }
    suspend fun retrySource(context: Context,source: ExportSource,tasks: List<AudioExportTask>,failures: List<ExportSourceFailure> = emptyList(),expectedQueueId: String?=null,completedSources: List<ExportSource> = tasks.mapNotNull{it.source}.distinct(),catalogSources: List<ExportSource>?=null) {
        initialize(context);controls.withLock {
            musicCheck(!active.get()&&state.value.status!="QUEUED"&&!DuplicateCheckRuntime.transferring&&!MaintenanceRuntime.busy,MusicError.BUSY)
            musicCheck(expectedQueueId==null||database.snapshot().queueId==expectedQueueId,MusicError.LIBRARY_CHANGED)
            engine.recover() // Settle any publication completed just before an in-process pause.
            queueAccess()
            database.retrySource(source,tasks,completedSources,catalogSources,failures)
            try{SharedPlaylistStore(app,database).publishRefreshes()}catch(e: MusicFailure){
                database.sourceFailure(ExportSourceFailure(ExportSource(database.account(),"playlist_file","all"),"Файлы порядка M3U8",e.code))
            }
            refresh()
        }
    }
    suspend fun pause(context: Context) {
        initialize(context);controls.withLock {
            database.status("PAUSED",database.snapshot().error);refresh()
            BackgroundTransport.stopExport(context)
        }
    }
    suspend fun clear(context: Context) {
        musicCheck(!DuplicateCheckRuntime.transferring&&!MaintenanceRuntime.busy,MusicError.BUSY)
        initialize(context);controls.withLock {
            musicCheck(!active.get()&&state.value.status!="QUEUED",MusicError.BUSY)
            BackgroundTransport.stopExport(context)
            database.clearQueue();refresh()
        }
    }
    fun progress(value: AudioProgress){mutable.update{it.copy(progress=value)}}
    suspend fun <T> editSaved(context: Context,duplicateCheck: Boolean=false,maintenance: Boolean=false,block: suspend()->T): T {
        musicCheck((duplicateCheck||!DuplicateCheckRuntime.transferring)&&(maintenance||!MaintenanceRuntime.busy),MusicError.BUSY)
        initialize(context)
        return controls.withLock {
            musicCheck((duplicateCheck||!DuplicateCheckRuntime.transferring)&&(maintenance||!MaintenanceRuntime.busy),MusicError.BUSY)
            musicCheck(!active.get()&&state.value.status!="QUEUED",MusicError.BUSY)
            TrackMetadataRepair(context,database,SharedAudioStore(context)).recover()
            block()
        }
    }
    suspend fun clearRecentFiles(context: Context) {
        musicCheck(!DuplicateCheckRuntime.transferring&&!MaintenanceRuntime.busy,MusicError.BUSY)
        initialize(context);controls.withLock {database.clearRecentFiles();refresh()}
    }
    @Synchronized fun refresh(){
        val next=database.snapshot();val previous=mutable.value
        mutable.value=next.copy(progress=previous.progress?.takeIf{next.status=="RUNNING"&&
            (next.currentTask!=null&&next.currentTask.key==previous.currentTask?.key||
                next.currentTask==null&&it.stage=="checking_saved")})
    }
    suspend fun run(update: suspend(ExportSnapshot)->Unit){engine.run{refresh();update(state.value)}}
    suspend fun taskStates(context: Context): Map<String,String> {initialize(context);return database.taskStates()}
    suspend fun stopped(){withContext(NonCancellable+Dispatchers.IO){database.releaseRunning();if(database.snapshot().unfinished)database.status("PAUSED",database.snapshot().error);refresh()}}
    fun notification(context: Context,snapshot: ExportSnapshot): Notification {
        val manager=context.getSystemService(NotificationManager::class.java)
        manager.createNotificationChannel(NotificationChannel(CHANNEL,"Скачивание музыки",NotificationManager.IMPORTANCE_LOW))
        val open=PendingIntent.getActivity(context,JOB_ID,Intent(context,MainActivity::class.java).putExtra(OPEN_EXTRA,true).addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP),PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
        val pause=PendingIntent.getBroadcast(context,0,Intent(context,AudioExportPauseReceiver::class.java),PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
        val ongoing=snapshot.status in setOf("RUNNING","QUEUED")
        val text=when(snapshot.status){"FINISHED"->"Музыка сохранена";"FINISHED_WITH_ERRORS"->"Завершено с пропусками: ${snapshot.failed+snapshot.sourceIssues}";"PAUSED"->"Приостановлено. Продолжить можно в приложении";else->"Сохранено ${snapshot.done} из ${snapshot.total}"}
        val completed = snapshot.status in setOf("FINISHED", "FINISHED_WITH_ERRORS")
        val saved = snapshot.savedTitles.takeIf { completed }.orEmpty()
        val title = saved.firstOrNull() ?: if (completed) "Скачивание музыки" else "VK Music Export"
        return Notification.Builder(context,CHANNEL).setSmallIcon(R.drawable.ic_music_note).setContentTitle(title)
            .setContentText(text).setContentIntent(open).setOnlyAlertOnce(true).setVisibility(Notification.VISIBILITY_PRIVATE)
            .setOngoing(ongoing).apply {
                if (ongoing) {
                    setProgress(snapshot.total, snapshot.done + snapshot.failed, snapshot.total == 0)
                    addAction(Notification.Action.Builder(R.drawable.ic_music_note, "Пауза", pause).build())
                }
                if (saved.size > 1) {
                    val remaining = (snapshot.done - saved.size).coerceAtLeast(0)
                    val summary = if (remaining > 0) "$text · ещё $remaining" else text
                    val inbox = Notification.InboxStyle().setBigContentTitle(title).setSummaryText(summary)
                    saved.drop(1).forEach { inbox.addLine(it) }
                    setStyle(inbox)
                    setContentText("Сохранено треков: ${snapshot.done}")
                }
            }
            .build()
    }
}

@android.annotation.TargetApi(34)
class AudioExportJob: JobService() {
    private val scope=CoroutineScope(SupervisorJob()+Dispatchers.IO)
    private var work: Job?=null;@Volatile private var stopped=false
    override fun onStartJob(params: JobParameters): Boolean {
        if(!AudioExportRuntime.active.compareAndSet(false,true))return false
        stopped=false
        setNotification(params,AudioExportRuntime.NOTIFICATION_ID,AudioExportRuntime.notification(this,AudioExportRuntime.state.value),JOB_END_NOTIFICATION_POLICY_DETACH)
        work=scope.launch {
            try {
                AudioExportRuntime.initialize(this@AudioExportJob)
                AudioExportRuntime.run{snapshot->withContext(Dispatchers.Main){if(!stopped)setNotification(params,AudioExportRuntime.NOTIFICATION_ID,AudioExportRuntime.notification(this@AudioExportJob,snapshot),JOB_END_NOTIFICATION_POLICY_DETACH)}}
            }catch(e: CancellationException){throw e}
             catch(_: Exception){Diagnostics.event("audio_queue_failure",mapOf("code" to "STORAGE"))}
             finally {
                withContext(NonCancellable){
                    try{AudioExportRuntime.stopped()}catch(_: Exception){Diagnostics.event("audio_queue_failure",mapOf("code" to "STORAGE"))}
                    finally{AudioExportRuntime.active.set(false)}
                    withContext(Dispatchers.Main){if(!stopped){
                        try{setNotification(params,AudioExportRuntime.NOTIFICATION_ID,AudioExportRuntime.notification(this@AudioExportJob,AudioExportRuntime.state.value),JOB_END_NOTIFICATION_POLICY_DETACH)}
                        finally{jobFinished(params,false)}
                    }}
                }
             }
        }
        return true
    }
    override fun onStopJob(params: JobParameters): Boolean {
        stopped=true;Diagnostics.event("audio_queue_system_stop",mapOf("reason" to if(android.os.Build.VERSION.SDK_INT>=31) params.stopReason else -1))
        work?.cancel();return false // Persisted queue remains available for an explicit resume.
    }
    override fun onDestroy(){work?.cancel();scope.cancel();super.onDestroy()}
}

class AudioExportPauseReceiver: BroadcastReceiver() {
    override fun onReceive(context: Context,intent: Intent) {
        val pending=goAsync()
        CoroutineScope(SupervisorJob()+Dispatchers.IO).launch{try{AudioExportRuntime.pause(context)}catch(_: Exception){Diagnostics.event("audio_queue_failure",mapOf("code" to "STORAGE"))}finally{pending.finish()}}
    }
}
