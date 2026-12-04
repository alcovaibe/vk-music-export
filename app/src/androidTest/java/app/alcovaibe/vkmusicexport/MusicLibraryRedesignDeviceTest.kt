package app.alcovaibe.vkmusicexport

import android.app.Application
import android.graphics.Bitmap
import android.os.ParcelFileDescriptor
import android.view.KeyEvent
import androidx.activity.compose.setContent
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.ViewModelStore
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import app.alcovaibe.vkmusicexport.music.*
import org.junit.Assert.*
import kotlinx.coroutines.*
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import java.io.File
import java.time.LocalDate

@RunWith(AndroidJUnit4::class)
class MusicLibraryRedesignDeviceTest {
    @get:Rule val ui=createAndroidComposeRule<MainActivity>()
    private fun screenshot(name: String) {
        ui.waitForIdle()
        saveScreenshot(name,InstrumentationRegistry.getInstrumentation().uiAutomation.takeScreenshot())
    }
    private fun saveScreenshot(name: String,bitmap: Bitmap) {
        val i=InstrumentationRegistry.getInstrumentation()
        val file=File(i.targetContext.getExternalFilesDir(null),"screenshots/$name.png").apply{parentFile!!.mkdirs()}
        file.outputStream().use{bitmap.compress(Bitmap.CompressFormat.PNG,100,it)};bitmap.recycle()
        for(cmd in listOf("mkdir -p /data/local/tmp/vk-music-export-screenshots","cp ${file.absolutePath} /data/local/tmp/vk-music-export-screenshots/$name.png"))
            ParcelFileDescriptor.AutoCloseInputStream(i.uiAutomation.executeShellCommand(cmd)).use{it.readBytes()}
    }
    private fun fixture(block:(NativeMusicViewModel)->Unit) {
        val context=ui.activity.application;val vmStore=ViewModelStore();val vault=MusicAccessStore(context)
        val tracks=listOf(NativeTrack("12_1","Миражи","Егор Крид",161,subtitle="hehehe Cover sped up"),
            NativeTrack("12_2","Белый шум","Север",238,subtitle="Live at Roof"),NativeTrack("12_3","Ночной рейс","MAREVO",202,subtitle="Remix"))
        val album=NativePlaylist(12,4,"I AM",3,null,null,null,null,PlaylistKind.ALBUM)
        val api=object: MusicApi {
            override suspend fun library(access: MusicAccess)=NativeProbe(12,NativePage(tracks,3))
            override suspend fun catalog(access: MusicAccess,owner: Long)=NativeCatalog(listOf(album),1)
            override suspend fun playlist(access: MusicAccess,list: NativePlaylist)=NativePage(tracks,3)
            override suspend fun media(access: MusicAccess,track: NativeTrack): String=error("No audio request")
            private var followsCreed = true
            override suspend fun followedArtists(access: MusicAccess,owner: Long) =
                listOfNotNull(MusicArtist("creed","Егор Крид").takeIf { followsCreed }, MusicArtist("north","Север"))
            override suspend fun setArtistFollowed(access: MusicAccess, owner: Long, artistId: String, followed: Boolean) {
                assertEquals(12L, owner)
                assertEquals("creed", artistId)
                assertTrue(followed != followsCreed)
                followsCreed = followed
            }
            override suspend fun artistDetails(access: MusicAccess,artist: MusicArtist): MusicArtistDetails {
                val release=MusicArtistRelease(album,"Альбом",LocalDate.of(2026,11,6))
                val artistTracks=tracks.map{it.copy(album=release.trackAlbum)}
                val guest=MusicArtistRelease(NativePlaylist(12,5,"Гостевой релиз",1,null,null,null,null,PlaylistKind.ALBUM),
                    performer="Другой артист",featuredTracks=listOf("Ночной рейс"))
                return MusicArtistDetails(artist,NativePage(artistTracks,3),listOf(release),
                    popular=listOf(artistTracks[1],artistTracks[0]),appearances=listOf(guest),latest=release)
            }
        }
        lateinit var model: NativeMusicViewModel
        try {
            vault.delete();FriendListCacheStore(context).clear()
            ui.runOnUiThread {
                model=ViewModelProvider(vmStore,object: ViewModelProvider.Factory {
                    @Suppress("UNCHECKED_CAST") override fun <T: androidx.lifecycle.ViewModel> create(modelClass: Class<T>): T=NativeMusicViewModel(context,api) as T
                })[NativeMusicViewModel::class.java]
            }
            ui.waitUntil(10_000){model.state.value.initialized}
            ui.runOnUiThread{model.configure("vk1.a."+"SYNTHETIC".repeat(12),"CI/1")}
            ui.waitUntil(10_000){!model.state.value.busy&&model.state.value.page!=null}
            ui.runOnUiThread{ui.activity.setContent{MusicTheme{NativeMusicPanel(model,true,{})}}}
            block(model)
        }finally{ui.runOnUiThread{vmStore.clear()};vault.delete();FriendListCacheStore(context).clear()}
    }
    @Test fun warmLibraryKeepsToolsAndShowsVersionSeparatelyWithoutArtistLinks()=fixture {
        awaitTestWindowFocus(ui.activity)
        run {
            val icon=ui.activity.applicationInfo.loadIcon(ui.activity.packageManager)
            assertTrue(icon is android.graphics.drawable.AdaptiveIconDrawable)
            val bitmap=Bitmap.createBitmap(512,512,Bitmap.Config.ARGB_8888)
            icon.setBounds(0,0,512,512);icon.draw(android.graphics.Canvas(bitmap))
            saveScreenshot("launcher-icon",bitmap)
        }
        ui.onNodeWithTag("native_music_screen_list").performScrollToNode(hasTestTag("music_track_1_12_1"))
        ui.onNodeWithText("Миражи").assertIsDisplayed();ui.onNodeWithText("hehehe Cover sped up").assertIsDisplayed()
        ui.onNodeWithText("Егор Крид",useUnmergedTree=true).assertHasNoClickAction()
        ui.onNodeWithTag("music_track_1_12_1").assertHasClickAction()
        ui.onNodeWithTag("native_music_screen_list").performScrollToIndex(0)
        screenshot("redesign-library")
        ui.onNodeWithTag("vk_connection_logo",useUnmergedTree=true).assertIsDisplayed()
        ui.onNodeWithText("VK").assertDoesNotExist()
        ui.onNodeWithText("Друзья").assertIsDisplayed()
        ui.onNodeWithTag("music_connection").performClick()
        ui.onNodeWithTag("music_access_connection").assertIsDisplayed()
        ui.onNodeWithText("Доступ сохранён").assertIsDisplayed()
        ui.onNodeWithText("Вернуться в библиотеку").assertDoesNotExist()
        ui.onNodeWithTag("music_access_check").assertIsEnabled()
        screenshot("redesign-music-access")
        ui.onNodeWithTag("music_access_management_list").performScrollToNode(hasTestTag("music_access_info_toggle"))
        ui.onNodeWithText("Новый доступ сохраняется после успешной проверки музыкального раздела.").assertDoesNotExist()
        ui.onNodeWithTag("music_access_info_toggle").performClick()
        ui.onNodeWithText("Новый доступ сохраняется после успешной проверки музыкального раздела.").assertExists()
        ui.onNodeWithTag("music_access_info_toggle").performClick()
        ui.onNodeWithTag("music_access_management_list").performScrollToNode(hasTestTag("music_access_forget"))
        ui.onNodeWithTag("music_access_forget").assertIsEnabled()
        ui.onNodeWithContentDescription("Назад").performClick()
        ui.onNodeWithTag("native_music_screen_list").performScrollToNode(hasTestTag("library_tools"))
        ui.onNodeWithTag("reopen_duplicates").assertDoesNotExist()
        ui.onNodeWithTag("library_tools").performClick()
        ui.onNodeWithTag("clean_duplicates").assertDoesNotExist()
        ui.onNodeWithTag("native_music_screen_list").performScrollToNode(hasTestTag("reopen_duplicates"))
        ui.onNodeWithTag("reopen_duplicates").assertIsDisplayed()
        ui.onNodeWithTag("native_music_screen_list").performScrollToNode(hasTestTag("check_unavailable"))
        ui.onNodeWithTag("check_unavailable").assertIsDisplayed()
        ui.onNodeWithTag("music_nav_SAVED").performClick()
        ui.onNodeWithTag("saved_artwork").assertDoesNotExist()
        ui.onNodeWithTag("saved_tools_toggle").performScrollTo().performClick()
        for(tag in listOf("saved_artwork","saved_track_metadata","saved_file_recovery"))ui.onNodeWithTag(tag).assertIsDisplayed()
        screenshot("redesign-saved")
        ui.onNodeWithTag("open_music_downloads").performClick()
        ui.onNodeWithTag("downloads_status").assertIsDisplayed();screenshot("redesign-downloads")
    }
    @Test fun sortingChangesOnlyPresentationAndDownloadKeepsTheOriginalVkPosition()=fixture {model->
        val context=ui.activity.application;val vault=MusicAccessStore(context)
        runBlocking(Dispatchers.IO) {
            AudioExportRuntime.initialize(context);AudioExportRuntime.clear(context)
            val old=vault.read()!!;assertTrue(vault.replace(old,old.withSession(rejected=true)))
        }
        try {
            ui.onNodeWithTag("native_music_screen_list").performScrollToNode(hasTestTag("library_sort"))
            ui.onNodeWithTag("library_sort").performClick()
            ui.onNodeWithTag("sort_TITLE").performClick()
            ui.onNodeWithTag("native_music_screen_list").performScrollToNode(hasTestTag("track_menu_2_12_2"))
            ui.onNodeWithTag("track_menu_2_12_2").performClick()
            ui.onAllNodesWithText("Скачать этот трек").assertCountEquals(0)
            ui.onNodeWithTag("track_menu_2_12_2").performClick()
            ui.onNode(hasContentDescription("Скачать Белый шум (Live at Roof), Север") and hasAnyAncestor(hasTestTag("music_track_2_12_2")),useUnmergedTree=true).performClick()
            ui.waitUntil(10_000){model.downloadsOpen.value&&!model.state.value.busy}
            runBlocking(Dispatchers.IO) {
                val task=AudioExportStore(context).use{it.taskRows().single().first}
                assertEquals("12_2",task.track.id);assertEquals(2,task.position)
            }
        }finally {
            runBlocking(Dispatchers.IO) {
                AudioExportRuntime.pause(context)
                withTimeout(15_000){while(AudioExportRuntime.active.get())delay(25)}
                AudioExportRuntime.clear(context)
            }
        }
    }
    @Test fun followedArtistsOpenOnlyFromTheirCategoryAndAlbumsReturnToTheArtist()=fixture {model->
        ui.onNodeWithTag("library_category_ARTISTS").performClick()
        ui.waitUntil(10_000){model.artists.value.loaded&&!model.artists.value.busy}
        ui.onNodeWithTag("followed_artist_creed").assertIsDisplayed()
        ui.onNodeWithText("MAREVO").assertDoesNotExist()
        screenshot("redesign-artists")
        ui.onNodeWithTag("followed_artist_creed").performClick()
        ui.waitUntil(10_000){model.artists.value.details!=null&&!model.artists.value.busy}
        val list=ui.onNodeWithTag("native_music_screen_list")
        ui.onNodeWithTag("artist_play").assertIsEnabled()
        ui.onNodeWithText("Исполнитель").assertDoesNotExist()
        ui.onNodeWithText("В подписках").assertDoesNotExist()
        ui.onNodeWithContentDescription("Отписаться от исполнителя").performClick()
        ui.waitUntil(10_000){model.artists.value.artists.none { it.id == "creed" } && !model.artists.value.subscriptionPending}
        ui.onNodeWithContentDescription("Подписаться на исполнителя").performClick()
        ui.waitUntil(10_000){model.artists.value.artists.any { it.id == "creed" } && !model.artists.value.subscriptionPending}
        screenshot("redesign-artist-details")
        list.performScrollToNode(hasTestTag("artist_open_POPULAR"))
        ui.onNodeWithTag("artist_open_POPULAR").performClick()
        ui.onNodeWithTag("artist_queue_count").assertTextEquals("2 трека")
        ui.onNodeWithTag("artist_queue_track_1_12_2").assertHasClickAction()
        ui.onNodeWithTag("artist_queue_track_3_12_3").assertDoesNotExist()
        screenshot("redesign-artist-popular")
        ui.onNodeWithContentDescription("Назад").performClick()
        list.performScrollToNode(hasTestTag("artist_open_ALL"))
        ui.onNodeWithTag("artist_open_ALL").performClick()
        ui.onNodeWithTag("artist_queue_count").assertTextEquals("3 трека")
        ui.onNodeWithTag("artist_queue_track_1_12_1").assertHasClickAction()
        ui.onNodeWithTag("artist_queue_track_1_12_1").performTouchInput { longClick() }
        ui.onNodeWithText("Скачать трек").assertIsDisplayed()
        InstrumentationRegistry.getInstrumentation().sendKeyDownUpSync(KeyEvent.KEYCODE_BACK)
        ui.onNodeWithTag("artist_queue_count").assertTextEquals("3 трека")
        screenshot("redesign-artist-tracks")
        ui.onNodeWithContentDescription("Назад").performClick()
        list.performScrollToNode(hasTestTag("artist_guest_12_5"))
        ui.onNodeWithTag("artist_guest_12_5").assertIsDisplayed()
        list.performScrollToNode(hasTestTag("artist_album_12_4"))
        screenshot("redesign-artist-releases")
        ui.onNodeWithTag("artist_album_12_4").performClick()
        ui.waitUntil(10_000){model.artists.value.albumTracks!=null&&!model.artists.value.busy}
        ui.onNodeWithTag("native_music_screen_list").performScrollToNode(hasTestTag("music_track_3_12_3"))
        ui.onNodeWithText("Ночной рейс").assertIsDisplayed()
        ui.onNodeWithTag("music_track_3_12_3").assertHasClickAction()
        ui.onNodeWithContentDescription("Скачать Ночной рейс (Remix), MAREVO",useUnmergedTree=true).assertExists()
        ui.onNodeWithContentDescription("Назад").performClick()
        ui.runOnIdle{assertNull(model.artists.value.album);assertNotNull(model.artists.value.selected)}
        list.performScrollToIndex(0)
        ui.onNodeWithContentDescription("Назад").performClick()
        ui.runOnIdle{assertNull(model.artists.value.selected)}
    }
}
