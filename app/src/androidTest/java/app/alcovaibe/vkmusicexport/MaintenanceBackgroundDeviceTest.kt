package app.alcovaibe.vkmusicexport

import android.app.Application
import android.app.NotificationManager
import android.app.Notification
import android.net.Uri
import android.os.ParcelFileDescriptor
import androidx.activity.compose.setContent
import androidx.compose.material3.Text
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.ViewModelStore
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import app.alcovaibe.vkmusicexport.music.*
import kotlinx.coroutines.*
import kotlinx.serialization.json.Json
import org.junit.Assert.*
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import java.io.File
import java.util.UUID

@RunWith(AndroidJUnit4::class)
class MaintenanceBackgroundDeviceTest {
    @get:Rule val ui=createAndroidComposeRule<MainActivity>()
    private val inst=InstrumentationRegistry.getInstrumentation()
    private suspend fun until(label: String,check:()->Boolean) {
        android.util.Log.i("VKMaintenanceTest","Await $label; status=${MaintenanceRuntime.status.value}")
        try {withTimeout(25000){while(!check())delay(25)}}
        catch(e: TimeoutCancellationException) {
            val notes=ui.activity.application.getSystemService(NotificationManager::class.java).activeNotifications
                .map{"${it.id}: ${it.notification.extras.getString("android.text")}"}
            throw AssertionError("Timeout waiting for $label; status=${MaintenanceRuntime.status.value}; notifications=$notes",e)
        }
        android.util.Log.i("VKMaintenanceTest","Ready $label; status=${MaintenanceRuntime.status.value}")
    }
    private fun shell(command: String)=ParcelFileDescriptor.AutoCloseInputStream(inst.uiAutomation.executeShellCommand(command))
        .use{it.readBytes().toString(Charsets.UTF_8).trim()}
    @Suppress("DEPRECATION")
    private fun maintenanceServiceStopped()=ui.activity.application
        .getSystemService(android.app.ActivityManager::class.java).getRunningServices(Int.MAX_VALUE)
        .none{it.service.className==MaintenanceService::class.java.name}
    private fun isolated(real: Application,dir: File)=object: Application(){init{attachBaseContext(real)}
        override fun getNoBackupFilesDir()=File(dir,"private").apply{mkdirs()}
        override fun getFilesDir()=File(dir,"files").apply{mkdirs()}
        override fun getCacheDir()=File(dir,"cache").apply{mkdirs()}
    }
    private fun model(holder: ViewModelStore,app: Application,api: MusicApi,before:suspend(String,Int)->Unit={_,_->}): NativeMusicViewModel =
        ViewModelProvider(holder,object: ViewModelProvider.Factory {
            @Suppress("UNCHECKED_CAST")override fun <T: androidx.lifecycle.ViewModel> create(modelClass: Class<T>): T=
                NativeMusicViewModel(app,api,maintenanceBeforeItem=before) as T
        })[NativeMusicViewModel::class.java]

    @Test fun completionNotificationSurvivesUpdateQuotaAfterActivityStops()=runBlocking<Unit> {
        val real=ui.activity.application
        val manager=real.getSystemService(NotificationManager::class.java)
        val setting="max_notification_enqueue_rate"
        val original=shell("settings get global $setting")
        fun effectiveRate()=Regex("mMaxPackageEnqueueRate=([0-9.]+)")
            .find(shell("dumpsys notification"))?.groupValues?.get(1)
            ?:error("NotificationManager did not expose its effective enqueue rate")
        val effective=effectiveRate()
        val entered=CompletableDeferred<Unit>();val proceed=CompletableDeferred<Unit>()
        var worker: Job?=null
        try {
            if(android.os.Build.VERSION.SDK_INT>=33)
                shell("pm grant ${real.packageName} android.permission.POST_NOTIFICATIONS")
            withContext(Dispatchers.IO){MaintenanceRuntime.initialize(real)}
            manager.cancel(MaintenanceService.NOTIFICATION_ID)
            ui.runOnUiThread {
                MaintenanceRuntime.files.value=SavedFilesState(total=1)
                worker=MaintenanceRuntime.launch(real,"saved_files_background",UUID.randomUUID().toString()) {
                    MaintenanceRuntime.awaitAdmission()
                    entered.complete(Unit);proceed.await()
                    MaintenanceRuntime.files.value=SavedFilesState(processed=1,total=1)
                }
            }
            withTimeout(20000){entered.await()}
            until("notification visible before quota"){manager.activeNotifications.any{it.id==MaintenanceService.NOTIFICATION_ID&&
                it.notification.flags and Notification.FLAG_FOREGROUND_SERVICE!=0}}
            ui.activityRule.scenario.moveToState(Lifecycle.State.CREATED)
            // Force Android's real update quota only after the running FGS is visible.
            // Await the server-side setting, rather than sleeping or hoping for CI load.
            shell("settings put global $setting 0")
            until("notification server quota becomes zero"){effectiveRate().toFloat()==0f}
            proceed.complete(Unit)
            until("quota fixture worker completes"){!MaintenanceRuntime.busy}
            assertEquals(MaintenancePhase.COMPLETED,MaintenanceRuntime.status.value.phase)
            until("completion notification survives quota"){manager.activeNotifications.any{it.id==MaintenanceService.NOTIFICATION_ID&&
                it.notification.extras.getString(Notification.EXTRA_TEXT).orEmpty().contains("Завершено")&&
                it.notification.flags and (Notification.FLAG_ONGOING_EVENT or Notification.FLAG_FOREGROUND_SERVICE)==0}}
            until("quota fixture service stops"){maintenanceServiceStopped()}
        }finally {
            // Deleting an absent setting alone leaves NMS's cached zero rate in place.
            shell("settings put global $setting $effective")
            until("notification server quota restored"){effectiveRate().toFloat()==effective.toFloat()}
            if(original=="null")shell("settings delete global $setting")
            else shell("settings put global $setting $original")
            proceed.complete(Unit);MaintenanceRuntime.pause()
            withTimeout(25000){worker?.join()}
            real.stopService(android.content.Intent(real,MaintenanceService::class.java))
            until("quota fixture service teardown"){maintenanceServiceStopped()}
            ui.activityRule.scenario.moveToState(Lifecycle.State.RESUMED)
            manager.cancel(MaintenanceService.NOTIFICATION_ID)
        }
    }

    @Test fun allThreeOperationsContinueWithActivityStoppedAndViewModelClearedAndNotificationReopensProgress()=runBlocking {
        val real=ui.activity.application;lateinit var home: NativeMusicViewModel
        ui.runOnUiThread{home=ViewModelProvider(ui.activity)[NativeMusicViewModel::class.java]}
        until("home initialized"){home.state.value.initialized}
        if(android.os.Build.VERSION.SDK_INT>=33)
            shell("pm grant ${real.packageName} android.permission.POST_NOTIFICATIONS")
        try {
            val passes=InstrumentationRegistry.getArguments().getString("maintenanceLifecyclePasses")?.toInt()?:1
            require(passes in 1..20)
            repeat(passes) { pass ->
                android.util.Log.i("VKMaintenanceTest","Lifecycle pass ${pass+1}/$passes")
                for((number,stage) in MaintenanceRuntime.stages.withIndex()) {
                    val dir=File(real.cacheDir,"maintenance-life-${UUID.randomUUID()}").apply{mkdirs()};val app=isolated(real,dir)
                    val holder=ViewModelStore();val nextHolder=ViewModelStore();val rows=mutableListOf<PublishedAudio>()
                    val reached=CompletableDeferred<Unit>();val proceed=CompletableDeferred<Unit>()
                    val calls=mutableListOf<String>();lateinit var current: NativeMusicViewModel;lateinit var reopened: NativeMusicViewModel
                    val api=object: MusicApi {
                        override suspend fun library(access: MusicAccess)=NativeProbe(12,NativePage(emptyList(),0))
                        override suspend fun catalog(access: MusicAccess,owner: Long)=NativeCatalog(emptyList(),0)
                        override suspend fun playlist(access: MusicAccess,list: NativePlaylist)=error("No playlist")
                        override suspend fun media(access: MusicAccess,track: NativeTrack): String=error("No audio download")
                        override suspend fun metadata(access: MusicAccess,id: String): NativeTrack? {
                            calls.add(id);return rows.firstOrNull{it.track.id==id&&it==rows.first()}?.track?.copy(subtitle="Cover")
                        }
                        override suspend fun artworkCandidates(access: MusicAccess,track: NativeTrack)=emptyList<ArtworkCandidate>()
                    }
                    try {
                        withContext(Dispatchers.IO){
                            AudioExportRuntime.clear(real)
                            AudioExportStore(app).use{store->
                                for(index in 1..2) {
                                    val t=NativeTrack("12_${991000+number*10+index}","Maintenance $index","CI",1)
                                    val task=ExportLayout.task(t,listOf("CI maintenance ${dir.name}"),index,ExportSource(12,"library","my"))
                                    val input=File(dir,"input.mp3").apply{writeBytes(inst.context.assets.open("native-audio/tone.mp3").use{it.readBytes()})}
                                    val row=SharedAudioStore(app).publish(task,TransferResult(input,ProcessedAudio("mp3","audio/mpeg",1200))){}
                                    store.done(task,row);rows.add(row)
                                }
                            }
                            MusicAccessStore(app).save(MusicAccess("a".repeat(64),"CI/1",accountId=12))
                        }
                        ui.runOnUiThread{current=model(holder,app,api){kind,index->if(kind==stage&&index==0){reached.complete(Unit);proceed.await()}}}
                        until("$stage model initialized"){current.state.value.initialized}
                        ui.runOnUiThread {
                            current.setForeground(true)
                            when(stage){"track_metadata"->{current.showTrackMetadata();current.updateSavedTrackMetadata()};"artwork"->{current.showArtwork();current.addSavedArtwork()};else->current.checkSavedFiles()}
                        }
                        withTimeout(20000){reached.await()}
                        val runId=MaintenanceRuntime.status.value.id
                        until("$stage running notification"){real.getSystemService(NotificationManager::class.java).activeNotifications.any{
                            it.id==MaintenanceService.NOTIFICATION_ID&&it.notification.extras.getString(MaintenanceRuntime.RUN_EXTRA)==runId}}
                        ui.runOnUiThread{current.stopInBackground();holder.clear()}
                        ui.activityRule.scenario.moveToState(Lifecycle.State.CREATED)
                        assertTrue(MaintenanceRuntime.busy)
                        proceed.complete(Unit)
                        until("$stage worker completion"){!MaintenanceRuntime.busy}
                        assertEquals(MaintenancePhase.COMPLETED,MaintenanceRuntime.status.value.phase)
                        when(stage) {
                            "track_metadata"->{assertEquals(2,MaintenanceRuntime.metadata.value.processed);assertEquals(1,MaintenanceRuntime.metadata.value.updated);assertEquals(1,MaintenanceRuntime.metadata.value.unavailable);assertNotNull(MaintenanceRuntime.metadata.value.issues.single().target)}
                            "artwork"->{assertEquals(2,MaintenanceRuntime.artwork.value.processed);assertEquals(2,MaintenanceRuntime.artwork.value.noCover)}
                            else->{assertEquals(2,MaintenanceRuntime.files.value.processed);assertTrue(MaintenanceRuntime.files.value.problems.isEmpty());assertTrue(calls.isEmpty())}
                        }
                        until("$stage completion notification"){real.getSystemService(NotificationManager::class.java).activeNotifications.any{
                            it.id==MaintenanceService.NOTIFICATION_ID&&it.notification.extras.getString(MaintenanceRuntime.RUN_EXTRA)==runId&&
                            it.notification.extras.getString(Notification.EXTRA_TEXT).orEmpty().contains("Завершено")&&
                            it.notification.flags and (Notification.FLAG_ONGOING_EVENT or Notification.FLAG_FOREGROUND_SERVICE)==0}}
                        until("$stage service stops"){maintenanceServiceStopped()}
                        ui.activityRule.scenario.moveToState(Lifecycle.State.RESUMED)
                        ui.runOnUiThread{reopened=model(nextHolder,app,api)}
                        until("$stage reopened model initialized"){reopened.state.value.initialized}
                        val note=real.getSystemService(NotificationManager::class.java).activeNotifications.single{
                            it.id==MaintenanceService.NOTIFICATION_ID&&it.notification.extras.getString(MaintenanceRuntime.RUN_EXTRA)==runId}
                        val previousNavigation=home.maintenanceNavigation.value
                        note.notification.contentIntent.send()
                        until("$stage notification intent handled"){home.maintenanceNavigation.value>previousNavigation}
                        until("$stage result visible"){when(stage){"track_metadata"->reopened.trackMetadata.value.visible;"artwork"->reopened.artwork.value.visible;else->reopened.savedFiles.value.visible}}
                        until("$stage reopened model idle"){!reopened.state.value.busy}
                        assertFalse(reopened.state.value.busy)
                        withContext(Dispatchers.IO) {
                            val checkpoint=Json{ignoreUnknownKeys=true}.decodeFromString<MaintenanceCheckpoint>(File(app.noBackupFilesDir,"maintenance.json").readText())
                            assertEquals(MaintenancePhase.COMPLETED,checkpoint.status.phase)
                            for(row in rows)assertTrue(SharedAudioStore(app).present(AudioExportStore(app).use{it.existing(row.taskKey)!!}))
                        }
                    }finally {
                        proceed.complete(Unit);MaintenanceRuntime.pause();until("$stage worker completion"){!MaintenanceRuntime.busy}
                        real.stopService(android.content.Intent(real,MaintenanceService::class.java))
                        until("$stage service teardown"){maintenanceServiceStopped()}
                        ui.activityRule.scenario.moveToState(Lifecycle.State.RESUMED)
                        ui.runOnUiThread{ui.activity.setContent{MusicTheme{Text("CI")}};holder.clear();nextHolder.clear()}
                        withContext(Dispatchers.IO){rows.forEach{real.contentResolver.delete(Uri.parse(it.uri),null,null)};MaintenanceRuntime.initialize(real);dir.deleteRecursively()}
                    }
                }
            }
        }finally{real.getSystemService(NotificationManager::class.java).cancel(MaintenanceService.NOTIFICATION_ID)}
    }

    @Test fun savedCheckpointRestoresPausedCursorReportsAndNeverRestoresManualConsent()=runBlocking<Unit>(Dispatchers.IO) {
        val real=ui.activity.application;lateinit var home: NativeMusicViewModel
        ui.runOnUiThread{home=ViewModelProvider(ui.activity)[NativeMusicViewModel::class.java]}
        until("home initialized"){home.state.value.initialized}
        val dir=File(real.cacheDir,"maintenance-checkpoint-${UUID.randomUUID()}").apply{mkdirs()}
        val app=isolated(real,dir)
        try {
            val row=PublishedAudio("key",NativeTrack("12_1","CI","Artist",1),"content://media/external_primary/audio/media/1","CI.mp3",ExportLayout.ROOT+"Моя музыка/","mp3","audio/mpeg",1000,10,"a".repeat(64))
            val state=MaintenanceCheckpoint(MaintenanceStatus("saved_files_background","ci-run",MaintenancePhase.RUNNING),targets=listOf(row,row.copy(taskKey="other")),next=1,search=true,
                files=SavedFilesState(processed=1,total=2,problems=listOf(SavedFileProblem(row,SavedFileReason.MISSING)),forget=row,selecting=row))
            File(app.noBackupFilesDir,"maintenance.json").writeText(Json.encodeToString(MaintenanceCheckpoint.serializer(),state))
            MaintenanceRuntime.initialize(app)
            assertEquals(MaintenancePhase.PAUSED,MaintenanceRuntime.status.value.phase)
            assertEquals(1,MaintenanceRuntime.files.value.processed);assertTrue(MaintenanceRuntime.files.value.resumable)
            assertNull(MaintenanceRuntime.files.value.forget);assertNull(MaintenanceRuntime.files.value.selecting)
            assertTrue(MaintenanceRuntime.savedSearch())
            val batch=MaintenanceRuntime.batch("saved_files_background",0,emptyList(),search=true)
            assertTrue(batch.resumed);assertEquals(1,batch.next);assertEquals(2,batch.rows.size)
            assertEquals(1,MaintenanceRuntime.files.value.problems.size)
            val persisted=Json.decodeFromString<MaintenanceCheckpoint>(File(app.noBackupFilesDir,"maintenance.json").readText())
            assertTrue(persisted.queueToken.isNotEmpty());assertTrue(persisted.targets.isEmpty())
            MaintenanceRuntime.initialize(real);MaintenanceRuntime.initialize(app)
            val restored=MaintenanceRuntime.batch("saved_files_background",0,emptyList(),search=true)
            assertTrue(restored.resumed);assertEquals(1,restored.next);assertEquals(batch.rows,restored.rows)
            assertNull(MaintenanceRuntime.files.value.forget);assertNull(MaintenanceRuntime.files.value.selecting)
        }finally{MaintenanceRuntime.initialize(real);dir.deleteRecursively()}
    }
}
