package app.alcovaibe.vkmusicexport.music

import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.Json
import kotlinx.serialization.encodeToString
import okhttp3.*
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.Assert.*
import org.junit.Test

class LibraryTrackRemovalTest {
    private val track=NativeTrack("12_34","CI","Artist",1)
    private val access=MusicAccess("vk1.a."+"SYNTHETIC".repeat(12),"CI/1")
    private fun record(path: String=ExportLayout.ROOT+"Моя музыка/")=PublishedAudio("key",track,"content://media/external_primary/audio/media/1","CI.mp3",path,"mp3","audio/mpeg",1000,10,"a".repeat(64))
    @Test fun userSelectedReplacementNeverAuthorizesVkRemovalAfterSharingOrMoving() {
        val replacement=record().copy(source=ExportSource(12,"library","my"),catalogueVerified=false)
        assertFalse(LibraryRemovalProtocol.libraryCopy(12,track,replacement))
        val moved=replacement.copy(relativePath=ExportLayout.ROOT+"Альбомы/CI/",recoveredLocation=true)
        assertFalse(LibraryRemovalProtocol.libraryCopy(12,track,moved))
        assertFalse(Json.decodeFromString<PublishedAudio>(Json.encodeToString(moved)).catalogueVerified)
        // Old manual imports without a provenance field are conservative on upgrade.
        val legacy=Json.encodeToString(record(ExportLayout.ROOT+"Восстановленные/"))
        assertFalse(legacy.contains("catalogueVerified"))
        assertFalse(Json.decodeFromString<PublishedAudio>(legacy).catalogueVerified)
    }
    @Test fun foreignAccountAndUnsupportedTrackIdsAreRejected()=runBlocking<Unit> {
        assertThrows(MusicFailure::class.java){LibraryRemovalProtocol.audioId(13,track)}
        assertThrows(MusicFailure::class.java){LibraryRemovalProtocol.audioId(12,track.copy(id="-12_34"))}
    }
    @Test fun clientBindsExactAccountAndSendsOnePostWithoutPlaylistOrTokenInUrl()=runBlocking<Unit> {
        val requests=mutableListOf<Request>()
        val client=NetworkClients.api(SafetyPolicy(System::currentTimeMillis),ResourceCooldown()).newBuilder().addInterceptor{chain->
            val req=chain.request();requests.add(req)
            val body=if(req.url.encodedPath.endsWith("users.get"))"""{"response":[{"id":12}]}""" else """{"response":1}"""
            Response.Builder().request(req).protocol(Protocol.HTTP_1_1).code(200).message("Synthetic").body(body.toResponseBody("application/json".toMediaType())).build()
        }.build()
        VkAudioClient(client){_,_->}.removeLibraryTrack(access,12,track)
        assertEquals(listOf("users.get","audio.delete"),requests.map{it.url.encodedPath.substringAfterLast('/')})
        val req=requests.last();assertEquals("POST",req.method);assertNull(req.url.query)
        val body=req.body as FormBody;val fields=(0 until body.size).associate{body.name(it) to body.value(it)}
        assertEquals(setOf("access_token","v","owner_id","audio_id"),fields.keys)
        assertEquals("12",fields["owner_id"]);assertEquals("34",fields["audio_id"])
        requests.clear()
        val wrong=NetworkClients.api(SafetyPolicy(System::currentTimeMillis),ResourceCooldown()).newBuilder().addInterceptor{chain->
            requests.add(chain.request())
            Response.Builder().request(chain.request()).protocol(Protocol.HTTP_1_1).code(200).message("Synthetic")
                .body("""{"response":[{"id":13}]}""".toResponseBody("application/json".toMediaType())).build()
        }.build()
        try{VkAudioClient(wrong){_,_->}.removeLibraryTrack(access,12,track);fail("account mismatch")}
        catch(e: MusicFailure){assertEquals(MusicError.ACCESS,e.code)}
        assertEquals(1,requests.size)
    }
    @Test fun removingPlaylistMembersOnlyTargetsTheirCollection() = runBlocking {
        val requests = mutableListOf<Request>()
        val client = NetworkClients.api(SafetyPolicy(System::currentTimeMillis),ResourceCooldown()).newBuilder().addInterceptor { chain ->
            val req = chain.request()
            requests.add(req)
            val result = if (req.url.encodedPath.endsWith("users.get")) """[{"id":12}]""" else "1"
            Response.Builder().request(req).protocol(Protocol.HTTP_1_1).code(200).message("Fixture")
                .body("""{"response":$result}""".toResponseBody("application/json".toMediaType())).build()
        }.build()
        val list = NativePlaylist(12, 7, "Music", 2, null, null, null, 0)
        val api = VkAudioClient(client) { _, _ -> }
        api.changeCollection(access, list, CollectionChange.Remove(listOf(track, track.copy(id="99_42"))))
        assertEquals(listOf("users.get","audio.removeFromPlaylist"),requests.map { it.url.encodedPath.substringAfterLast('/') })
        val form = requests.last().body as FormBody
        val fields = (0 until form.size).associate { form.name(it) to form.value(it) }
        assertEquals("7", fields["playlist_id"])
        assertEquals("12_34,99_42", fields["audio_ids"])
    }

    @Test fun accessFailureIsNotRetriedAndOnlyIntegerOneMeansConfirmedSuccess()=runBlocking<Unit> {
        val methods=mutableListOf<String>()
        val client=NetworkClients.api(SafetyPolicy(System::currentTimeMillis),ResourceCooldown()).newBuilder().addInterceptor{chain->
            val req=chain.request();methods.add(req.url.encodedPath.substringAfterLast('/'))
            val body=if(methods.last()=="users.get")"""{"response":[{"id":12}]}""" else """{"error":{"error_code":5}}"""
            Response.Builder().request(req).protocol(Protocol.HTTP_1_1).code(200).message("Synthetic").body(body.toResponseBody("application/json".toMediaType())).build()
        }.build()
        try{VkAudioClient(client){_,_->}.removeLibraryTrack(access,12,track);fail("must reject")}
        catch(e: MusicFailure){assertEquals(MusicError.ACCESS,e.code)}
        assertEquals(listOf("users.get","audio.delete"),methods)
        for(raw in listOf("0","true","\"1\"","null","{}"))assertThrows(MusicFailure::class.java){LibraryRemovalProtocol.success(Json.parseToJsonElement(raw))}
        LibraryRemovalProtocol.success(Json.parseToJsonElement("1"))
    }
}
