package app.alcovaibe.vkmusicexport

import androidx.activity.compose.setContent
import androidx.compose.foundation.layout.Column
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.ViewModelStore
import androidx.test.ext.junit.runners.AndroidJUnit4
import app.alcovaibe.vkmusicexport.music.*
import kotlinx.coroutines.*
import org.junit.Assert.*
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith

@RunWith(AndroidJUnit4::class)
class CollectionTrackStatusDeviceTest {
    @get:Rule val ui=createAndroidComposeRule<MainActivity>()

    @Test fun compactCollectionShowsCircleStatusesWithoutVisibleLabelsAndKeepsLocalPlayback() {
        val track=NativeTrack("12_99101","Synthetic title","Synthetic artist",180,restricted=true)
        val copy=PublishedAudio("test",track,"content://synthetic/audio/1","test.mp3","Music/","mp3","audio/mpeg",180000,100,"0".repeat(64))
        var opened=false;var downloaded=false
        ui.runOnUiThread { ui.activity.setContent { MusicTheme { Column {
            MusicTrackRow(track,1,saved=copy,compact=true,onOpen={opened=true},onDownload={downloaded=true})
            MusicTrackRow(track.copy(id="12_99102"),2,compact=true,onDownload={downloaded=true})
        } } } }
        ui.onNodeWithContentDescription("Есть копия на устройстве").assertIsDisplayed().performClick()
        ui.onAllNodesWithContentDescription("Недоступно в ВК").assertCountEquals(1)
        ui.onNodeWithText("Ограничение ВК").assertDoesNotExist()
        ui.onNodeWithText("Недоступно").assertDoesNotExist()
        ui.onNodeWithText("Скачано").assertDoesNotExist()
        ui.onNodeWithContentDescription("Скачать Synthetic title, Synthetic artist").assertDoesNotExist()
        ui.runOnIdle { assertTrue(opened);assertFalse(downloaded) }
    }

    @Test fun unavailableCollectionTrackReplacesDownloadAndSavedCopyWinsOverRemoteFailure() {
        val track=NativeTrack("12_99111","Collection status","Synthetic",180)
        val copy=PublishedAudio("test",track,"content://synthetic/audio/1","test.mp3","Music/","mp3","audio/mpeg",180000,100,"0".repeat(64))
        ui.runOnUiThread { ui.activity.setContent { MusicTheme { Column {
            MusicTrackRow(track,1,compact=true,unavailable=true,onDownload={})
            MusicTrackRow(track.copy(id="12_99112"),2,compact=true,unavailable=true,saved=copy,onOpen={})
            MusicTrackRow(track.copy(id="12_99113"),3,compact=true,onDownload={})
        } } } }
        ui.onNodeWithTag("unavailable_1_12_99111").assertIsDisplayed()
        ui.onNodeWithTag("saved_copy_2_12_99112").assertIsDisplayed()
        ui.onAllNodesWithContentDescription("Недоступно в ВК").assertCountEquals(1)
        ui.onAllNodesWithContentDescription("Скачать Collection status, Synthetic").assertCountEquals(1)
    }

    @Test fun initialLibraryPaginationAndRefreshContinueAfterOnStopWithoutRestartingPages() {
        val app=ui.activity.application
        val store=ViewModelStore()
        val vault=MusicAccessStore(app)
        val first=NativeTrack("12_99103","First","Synthetic",180)
        val second=first.copy(id="12_99104",title="Second")
        var entered=CompletableDeferred<Unit>()
        var release=CompletableDeferred<Unit>()
        var pages=0
        val api=object: MusicApi {
            override suspend fun library(access: MusicAccess)=NativeProbe(12,NativePage(listOf(first),2))
            override suspend fun libraryPage(access: MusicAccess,owner: Long,offset: Int): NativePage {
                assertEquals(1,offset);pages++;entered.complete(Unit);release.await()
                return NativePage(listOf(second.copy(title="Second $pages")),2)
            }
            override suspend fun catalog(access: MusicAccess,owner: Long)=NativeCatalog(emptyList(),0)
            override suspend fun playlist(access: MusicAccess,list: NativePlaylist)=NativePage(emptyList(),0)
            override suspend fun media(access: MusicAccess,track: NativeTrack): String=error("No audio download expected")
        }
        lateinit var model: NativeMusicViewModel
        try {
            ui.runOnUiThread{ui.activity.setContent { }}
            vault.save(MusicAccess("vk1.a."+"SYNTHETIC".repeat(12),"CI/1",accountId=12))
            ui.runOnUiThread {
                model=ViewModelProvider(store,object: ViewModelProvider.Factory {
                    @Suppress("UNCHECKED_CAST") override fun <T: androidx.lifecycle.ViewModel> create(modelClass: Class<T>): T = NativeMusicViewModel(app,api) as T
                })[NativeMusicViewModel::class.java]
            }
            ui.waitUntil(10000){model.state.value.initialized}
            for(refresh in listOf(false,true)) {
                if(refresh){entered=CompletableDeferred();release=CompletableDeferred()}
                ui.runOnUiThread { model.checkAccess() }
                ui.waitUntil(10000){entered.isCompleted&&(if(refresh)model.state.value.libraryRefreshing else model.state.value.busy)}
                ui.runOnUiThread {
                    assertTrue(LibraryReadRuntime.active)
                    model.stopInBackground()
                }
                release.complete(Unit)
                ui.waitUntil(15000) {
                    val state=model.state.value
                    !state.busy&&!state.libraryRefreshing&&!state.catalogRefreshing&&state.probe?.library?.tracks?.size==2
                }
                assertNull(model.state.value.error)
                assertEquals(if(refresh)2 else 1,pages)
                assertEquals(listOf(first,second.copy(title="Second $pages")),model.state.value.probe!!.library.tracks)
            }
        }finally {
            release.complete(Unit)
            ui.runOnUiThread{store.clear()}
            vault.delete()
        }
    }
}
