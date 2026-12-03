package app.alcovaibe.vkmusicexport.music

import org.junit.Assert.*
import org.junit.Test
import kotlinx.coroutines.runBlocking
import okhttp3.Response
import okhttp3.Protocol
import okhttp3.ResponseBody.Companion.toResponseBody

class CollectionTrackStatusTest {
    private val track=NativeTrack("12_1","Song","Artist",180)
    private fun file(key: String,account: Long?=12,duration: Long=180000)=PublishedAudio(
        key,track,"content://media/external_primary/audio/media/$key","song.mp3",ExportLayout.ROOT+"Album/",
        "mp3","audio/mpeg",duration,100,"a".repeat(64),source=account?.let{ExportSource(it,"catalog","album")})

    @Test fun indexedCopyAppearsBeforeProviderCheckAndSurvivesDifferentAccountAndLegacySource() {
        for(account in listOf(null,12L,99L)) {
            val copy=file("1",account)
            val index=CollectionSavedTracks.index(listOf(SavedLibraryEntry(copy)))
            assertEquals(copy,CollectionSavedTracks.matching(track,index))
            assertEquals(copy,CollectionSavedTracks.matching(track.copy(restricted=true),index))
            assertNull(CollectionSavedTracks.matching(track.copy(id="12_2"),index))
        }
    }
    @Test fun missingChangedOrIncompleteCopiesNeverProduceDownloadedMark() {
        val copy=file("1")
        for(availability in listOf(SavedAvailability.MISSING,SavedAvailability.CHANGED))
            assertNull(CollectionSavedTracks.matching(track,CollectionSavedTracks.index(listOf(SavedLibraryEntry(copy,availability)))))
        assertNull(CollectionSavedTracks.matching(track,CollectionSavedTracks.index(listOf(SavedLibraryEntry(file("1",duration=1000))))))
    }
    @Test fun readyCopyWinsAndUiSortingDoesNotChooseAnOlderCopy() {
        val old=SavedLibraryEntry(file("1"),SavedAvailability.READY,1)
        val recent=SavedLibraryEntry(file("2"),SavedAvailability.READY,2)
        val unchecked=SavedLibraryEntry(file("3"),SavedAvailability.UNKNOWN,3)
        for(rows in listOf(listOf(old,recent,unchecked),listOf(unchecked,recent,old)))
            assertEquals(recent.file,CollectionSavedTracks.matching(track,CollectionSavedTracks.index(rows)))
    }
    @Test fun accessFailurePropagatesByExactIdWithinTheLoginAndSuccessfulResolutionClearsIt() {
        val hints=TrackStatusHints()
        hints.record("login1",track.id,true)
        assertTrue(hints.unavailable("login1",track.id))
        assertFalse(hints.unavailable("login2",track.id))
        assertFalse(hints.unavailable("login1","12_2"))
        hints.record("login1",track.id,false)
        assertFalse(hints.unavailable("login1",track.id))
        assertTrue(hints.state.value.isEmpty())
    }
    @Test fun listRestrictionsAndFinalResolveFailuresPropagateButMissingListUrlsAndNetworkErrorsDoNot()=runBlocking {
        val access=MusicAccess("SYNTHETIC".repeat(12),"CI/1")
        var body="""{"response":{"count":1,"items":[{"owner_id":12,"id":1,"title":"Song","artist":"Artist","duration":180,"is_restricted":true}]}}"""
        val client=NetworkClients.api(SafetyPolicy(System::currentTimeMillis),ResourceCooldown()).newBuilder().addInterceptor { chain ->
            Response.Builder().request(chain.request()).protocol(Protocol.HTTP_1_1).code(200).message("OK")
                .body(body.toResponseBody()).build()
        }.build()
        val api=VkAudioClient(client,observe={_,_->})
        api.libraryPage(access,12,0)
        assertTrue(MusicTrackStatus.hints.unavailable(access.readSessionId,track.id))
        body="""{"response":[{"owner_id":12,"id":1,"title":"Song","artist":"Artist","duration":180,"url":"https://audio.vkuseraudio.net/song.mp3"}]}"""
        api.resolveFresh(access,track)
        assertFalse(MusicTrackStatus.hints.unavailable(access.readSessionId,track.id))
        body="""{"response":{"count":1,"items":[{"owner_id":12,"id":1,"title":"Song","artist":"Artist","duration":180}]}}"""
        api.libraryPage(access,12,0)
        assertFalse(MusicTrackStatus.hints.unavailable(access.readSessionId,track.id))
        body="""{"response":[]}"""
        try{api.resolveFresh(access,track);fail("An omitted exact ID must fail")}catch(_: TrackUnavailable){}
        assertTrue(MusicTrackStatus.hints.unavailable(access.readSessionId,track.id))
        MusicTrackStatus.hints.record(access.readSessionId,track.id,false)
        body="""{"error":{"error_code":6,"error_msg":"Too many requests"}}"""
        try{api.resolve(access,track);fail("Rate limit expected; failed resolution must discard the cached stream")}catch(e: MusicFailure){assertEquals(MusicError.RATE_LIMIT,e.code)}
        assertFalse(MusicTrackStatus.hints.unavailable(access.readSessionId,track.id))
    }

}
