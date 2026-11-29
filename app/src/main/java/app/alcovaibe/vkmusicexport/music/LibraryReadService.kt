package app.alcovaibe.vkmusicexport.music

import android.app.*
import android.content.*
import android.content.pm.ServiceInfo
import android.os.IBinder
import android.os.PowerManager
import androidx.core.content.ContextCompat
import app.alcovaibe.vkmusicexport.MainActivity
import app.alcovaibe.vkmusicexport.R
import kotlinx.coroutines.*
import kotlinx.coroutines.flow.StateFlow
import java.util.UUID

/** Keeps active screen readers protected during Home/lock, without creating another VK reader.
 * Process death still ends a read; reopening the app performs a fresh, identity-checked read.
 * All registry access is on Main, including job completion callbacks.
 */
internal object LibraryReadRuntime {
    val stages=setOf("probe","resume_refresh","catalog_refresh","library_refresh_after_add","playlist")
    internal data class Read(val job: Job,val state: StateFlow<NativeMusicState>,val stop: ()->Unit)
    private val scope=CoroutineScope(SupervisorJob()+Dispatchers.Main.immediate)
    private val reads=linkedMapOf<String,Read>()
    val active get()=reads.values.any{it.job.isActive}
    val current get()=reads.entries.lastOrNull{it.value.job.isActive}

    fun protect(context: Context,job: Job,state: StateFlow<NativeMusicState>,onFailure: ()->Unit) {
        if(!job.isActive||reads.values.any{it.job===job})return
        val id=UUID.randomUUID().toString()
        reads[id]=Read(job,state){job.cancel()}
        job.invokeOnCompletion{scope.launch{reads.remove(id)}}
        try {
            ContextCompat.startForegroundService(context,Intent(context,LibraryReadService::class.java))
        }catch(_: Exception) {
            reads.remove(id)
            onFailure()
            job.cancel(CancellationException("Library foreground service unavailable"))
        }
    }
    fun stop(id: String){reads[id]?.stop?.invoke()}
    fun stopAll(){reads.values.toList().forEach{it.stop()}}
}

/** Started while the Activity is visible; ordinary onStop must not cancel its protected jobs. */
class LibraryReadService: Service() {
    private val scope=CoroutineScope(SupervisorJob()+Dispatchers.Main.immediate)
    private var observer: Job?=null
    private var wake: PowerManager.WakeLock?=null
    private var completed=false
    override fun onBind(intent: Intent?): IBinder?=null
    override fun onStartCommand(intent: Intent?,flags: Int,startId: Int): Int {
        completed=false
        try {
            // Even a read that completed before this callback must satisfy the FGS start contract.
            startForeground(NOTIFICATION_ID,notification(),ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC)
            if(wake?.isHeld!=true)wake=getSystemService(PowerManager::class.java)
                .newWakeLock(PowerManager.PARTIAL_WAKE_LOCK,"$packageName:library-read").apply {
                    setReferenceCounted(false);acquire(30L*60*1000)
                }
            observer?.cancel()
            observer=scope.launch {
                while(isActive&&LibraryReadRuntime.active) {
                    getSystemService(NotificationManager::class.java).notify(NOTIFICATION_ID,notification())
                    delay(500)
                }
                completed=true
                stopForeground(STOP_FOREGROUND_REMOVE)
                stopSelfResult(startId)
            }
        }catch(_: Exception) {
            LibraryReadRuntime.stopAll()
            stopForeground(STOP_FOREGROUND_REMOVE)
            stopSelfResult(startId)
        }
        return START_NOT_STICKY
    }
    override fun onTimeout(startId: Int,fgsType: Int) {
        LibraryReadRuntime.stopAll();stopForeground(STOP_FOREGROUND_REMOVE);stopSelf(startId)
    }
    override fun onDestroy() {
        if(!completed)LibraryReadRuntime.stopAll()
        observer?.cancel();scope.cancel()
        wake?.takeIf{it.isHeld}?.release();wake=null
        super.onDestroy()
    }
    private fun notification(): Notification {
        val manager=getSystemService(NotificationManager::class.java)
        manager.createNotificationChannel(NotificationChannel(CHANNEL,"Загрузка музыкальной библиотеки",NotificationManager.IMPORTANCE_LOW))
        val read=LibraryReadRuntime.current
        val state=read?.value?.state?.value
        val detail=state?.preparing?:if(state?.selected!=null)"Получаем список треков подборки" else "Получаем музыку и подборки ВК"
        val open=PendingIntent.getActivity(this,NOTIFICATION_ID,
            Intent(this,MainActivity::class.java).setAction(Intent.ACTION_MAIN).addCategory(Intent.CATEGORY_LAUNCHER)
                .addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
        return Notification.Builder(this,CHANNEL).setSmallIcon(R.drawable.ic_music_note)
            .setContentTitle("Загрузка музыкальной библиотеки").setContentText(detail)
            .setContentIntent(open).setOnlyAlertOnce(true).setVisibility(Notification.VISIBILITY_PRIVATE)
            .setOngoing(read!=null).setProgress(0,0,true)
            .apply{if(read!=null) {
                val stop=PendingIntent.getBroadcast(this@LibraryReadService,NOTIFICATION_ID,
                    Intent(this@LibraryReadService,LibraryReadStopReceiver::class.java).putExtra(RUN_EXTRA,read.key),
                    PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
                addAction(Notification.Action.Builder(R.drawable.ic_music_note,"Остановить",stop).build())
            }}.build()
    }
    companion object {
        const val NOTIFICATION_ID=10073
        const val CHANNEL="library-read"
        const val RUN_EXTRA="library_read_run"
    }
}

class LibraryReadStopReceiver: BroadcastReceiver() {
    override fun onReceive(context: Context,intent: Intent) {
        intent.getStringExtra(LibraryReadService.RUN_EXTRA)?.let(LibraryReadRuntime::stop)
    }
}
