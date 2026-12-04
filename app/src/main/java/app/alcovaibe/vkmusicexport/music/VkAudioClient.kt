package app.alcovaibe.vkmusicexport.music

import app.alcovaibe.vkmusicexport.diagnostics.Diagnostics
import kotlinx.coroutines.*
import kotlinx.serialization.json.*
import okhttp3.*
import java.io.ByteArrayOutputStream
import java.io.IOException
import java.nio.ByteBuffer
import java.nio.charset.CodingErrorAction
import java.util.concurrent.TimeUnit
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock

internal enum class CapabilityStatus { SUPPORTED, EXPERIMENTAL, UNAVAILABLE }

internal data class ApiCapabilities(
    val library: CapabilityStatus = CapabilityStatus.UNAVAILABLE,
    val catalog: CapabilityStatus = CapabilityStatus.UNAVAILABLE,
    val playlists: CapabilityStatus = CapabilityStatus.UNAVAILABLE,
    val friends: CapabilityStatus = CapabilityStatus.UNAVAILABLE,
    val artists: CapabilityStatus = CapabilityStatus.UNAVAILABLE,
    val artwork: CapabilityStatus = CapabilityStatus.UNAVAILABLE,
    val directAudioStream: CapabilityStatus = CapabilityStatus.UNAVAILABLE,
    val search: CapabilityStatus = CapabilityStatus.UNAVAILABLE
)

/** Music provider contract; authentication is supplied independently by DeviceAuthApi. */
internal interface MusicApi {
    val capabilities: ApiCapabilities get() = ApiCapabilities()
    suspend fun accountOwner(access: MusicAccess): Long = library(access).owner
    suspend fun friendsPage(access: MusicAccess,offset: Int): FriendsPage = throw MusicFailure(MusicError.METHOD)
    suspend fun friendProfile(access: MusicAccess,id: Long): MusicFriend = throw MusicFailure(MusicError.METHOD)
    /** Only access is being checked, not the size or content of the friend's library. */
    suspend fun probeFriendAudio(access: MusicAccess,owner: Long) {
        libraryPage(access,owner,0)
    }
    suspend fun setArtistFollowed(access: MusicAccess, owner: Long, artistId: String, followed: Boolean): Unit =
        throw MusicFailure(MusicError.METHOD)
    suspend fun followedArtists(access: MusicAccess,owner: Long): List<MusicArtist> = throw MusicFailure(MusicError.METHOD)
    suspend fun followedArtists(access: MusicAccess,owner: Long,progress:(List<MusicArtist>,Int)->Unit): List<MusicArtist> = followedArtists(access,owner).also{progress(it,1)}
    suspend fun artistDetails(access: MusicAccess,artist: MusicArtist): MusicArtistDetails = throw MusicFailure(MusicError.METHOD)
    suspend fun artistDetails(access: MusicAccess, artist: MusicArtist, progress: (MusicArtistDetails) -> Unit): MusicArtistDetails =
        artistDetails(access, artist)
    fun previewArtwork(track: NativeTrack): String? = null
    suspend fun library(access: MusicAccess): NativeProbe
    suspend fun catalog(access: MusicAccess, owner: Long): NativeCatalog
    suspend fun playlistDetails(access: MusicAccess,list: NativePlaylist): NativePlaylist? = null
    suspend fun albumCatalogPage(access: MusicAccess,owner: Long,offset: Int): NativeCatalog? = null
    suspend fun catalogPage(access: MusicAccess,owner: Long,offset: Int,startFrom: String?): NativeCatalog {
        musicCheck(startFrom==null,MusicError.INCOMPLETE);return catalogPage(access,owner,offset)
    }
    suspend fun albumCatalogPage(access: MusicAccess,owner: Long,offset: Int,startFrom: String?): NativeCatalog? {
        musicCheck(startFrom==null,MusicError.INCOMPLETE);return albumCatalogPage(access,owner,offset)
    }
    suspend fun playlist(access: MusicAccess, list: NativePlaylist): NativePage
    suspend fun changeCollection(access: MusicAccess, list: NativePlaylist, change: CollectionChange): Unit =
        throw MusicFailure(MusicError.METHOD)
    suspend fun addLibraryTrack(access: MusicAccess, owner: Long, track: NativeTrack, beforeSend: suspend () -> Unit = {}): Long =
        throw MusicFailure(MusicError.METHOD)
    suspend fun linkedTrack(access: MusicAccess, link: VkMusicLink.Track): NativeTrack? =
        metadata(access, link.trackId)?.copy(accessKey = link.accessKey)
    suspend fun removeLibraryTrack(access: MusicAccess,owner: Long,track: NativeTrack): Unit = throw MusicFailure(MusicError.METHOD)
    suspend fun artwork(access: MusicAccess,track: NativeTrack): String? = null
    suspend fun artworkCandidates(access: MusicAccess,track: NativeTrack): List<ArtworkCandidate> =
        artwork(access,track)?.let{listOf(ArtworkCandidate(it,ArtworkOrigin.UNSPECIFIED))}?:emptyList()
    suspend fun searchArtwork(access: MusicAccess,query: String,offset: Int): ArtworkMatches=throw MusicFailure(MusicError.METHOD)
    suspend fun artworkRecord(access: MusicAccess,id: String): ArtworkMatch?=throw MusicFailure(MusicError.METHOD)
    suspend fun searchMusic(access: MusicAccess,query: String,offset: Int): MetadataMatches = throw MusicFailure(MusicError.METHOD)
    suspend fun searchMetadata(access: MusicAccess,query: String,offset: Int): MetadataMatches = searchArtwork(access,query,offset).let{MetadataMatches(it.matches.map{match->match.track},it.count,it.offset,it.byLink)}
    suspend fun metadata(access: MusicAccess,id: String): NativeTrack?=throw MusicFailure(MusicError.METHOD)
    suspend fun resolve(access: MusicAccess,track: NativeTrack): ResolvedAudio {
        musicCheck(!track.restricted&&track.duration>0,MusicError.UNAVAILABLE)
        return ResolvedAudio(track,media(access,track))
    }
    suspend fun resolveFresh(access: MusicAccess, track: NativeTrack): ResolvedAudio = resolve(access, track)
    suspend fun media(access: MusicAccess, track: NativeTrack): String
    suspend fun libraryPage(access: MusicAccess,owner: Long,offset: Int): NativePage {
        musicCheck(offset==0,MusicError.INCOMPLETE);return library(access).library
    }
    suspend fun catalogPage(access: MusicAccess,owner: Long,offset: Int): NativeCatalog {
        musicCheck(offset==0,MusicError.INCOMPLETE);return catalog(access,owner)
    }
    suspend fun playlistPage(access: MusicAccess,list: NativePlaylist,offset: Int): NativePage {
        musicCheck(offset==0,MusicError.INCOMPLETE);return playlist(access,list)
    }
}

private object MusicApiPacer {
    private val mutex=Mutex();private var last=0L
    suspend fun awaitSlot()=mutex.withLock {
        val now=System.nanoTime();val wait=1_000_000_000L-(now-last)
        if(wait>0)delay((wait+999_999)/1_000_000)
        last=System.nanoTime()
    }
}

internal class VkAudioClient(private val client: OkHttpClient = NetworkClients.api(),private val sessions: MusicSessionManager?=null,
    private val observe:(String,Map<String,Any?>)->Unit={t,f->Diagnostics.event(t,f)}) : MusicApi {
    private val safety=client.safetyPolicy()
    // Internal VK methods remain experimental even after a successful login.
    override val capabilities=ApiCapabilities(CapabilityStatus.EXPERIMENTAL,CapabilityStatus.EXPERIMENTAL,
        CapabilityStatus.EXPERIMENTAL,CapabilityStatus.EXPERIMENTAL,CapabilityStatus.EXPERIMENTAL,
        CapabilityStatus.EXPERIMENTAL,CapabilityStatus.EXPERIMENTAL,CapabilityStatus.EXPERIMENTAL)
    override suspend fun searchMusic(access: MusicAccess,query: String,offset: Int): MetadataMatches {
        val text=MusicSearchQuery.text(query)
        musicCheck(offset>=0&&offset<MusicSearchQuery.MAX_RESULTS,MusicError.RESPONSE)
        val response = searchResponse(access, text, offset)
        val page = NativeProtocol.page(response)
        val items = (response as JsonObject)["items"] as JsonArray
        val tracks = page.tracks.mapIndexed { index, track ->
            track.copy(audioOrigin = AudioOrigin.Search(text, offset),
                creditedArtists = (items[index] as? JsonObject)?.let(MusicArtists::creditedArtists).orEmpty())
        }
        rememberStreams(access, items, tracks)
        return MetadataMatches(tracks, page.count, offset)
    }
    private suspend fun searchResponse(access: MusicAccess, text: String, offset: Int) =
        request(access, "audio.search", mapOf("q" to text,
            "count" to MusicSearchQuery.PAGE_SIZE.toString(), "offset" to offset.toString(),
            "auto_complete" to "0", "search_own" to "0", "sort" to "2"))
    private val mutationClient=client.newBuilder().retryOnConnectionFailure(false).followRedirects(false).followSslRedirects(false)
        .authenticator(Authenticator.NONE).proxyAuthenticator(Authenticator.NONE).build()
    private val previews=object: java.util.LinkedHashMap<String,String>(128,.75f,true) {
        override fun removeEldestEntry(eldest: MutableMap.MutableEntry<String,String>?)=size>2000
    }
    override suspend fun accountOwner(access: MusicAccess): Long = NativeProtocol.owner(request(access,"users.get"))
    override suspend fun friendsPage(access: MusicAccess,offset: Int): FriendsPage {
        musicCheck(offset in 0..20000)
        return FriendMusicProtocol.page(request(access,"friends.get",mapOf("count" to NativeProtocol.LIMIT.toString(),"offset" to offset.toString(),
            "order" to "name","fields" to "photo_200,domain,screen_name")))
    }
    override suspend fun friendProfile(access: MusicAccess,id: Long): MusicFriend {
        musicCheck(id>0)
        return FriendMusicProtocol.profile(request(access,"users.get",mapOf("user_ids" to id.toString(),"fields" to "photo_200,domain,screen_name")),id)
    }
    override suspend fun probeFriendAudio(access: MusicAccess,owner: Long) {
        musicCheck(owner>0)
        val response=request(access,"audio.get",mapOf("owner_id" to owner.toString(),
            "count" to "1","offset" to "0")) as? JsonObject?:throw MusicFailure(MusicError.RESPONSE)
        val count=(response["count"] as? JsonPrimitive)?.intOrNull?:throw MusicFailure(MusicError.RESPONSE)
        val items=response["items"] as? JsonArray?:throw MusicFailure(MusicError.RESPONSE)
        musicCheck(count>=0&&items.size<=1&&items.size<=count)
        // A successful response containing zero tracks still confirms API access.
    }
    override fun previewArtwork(track: NativeTrack): String? = synchronized(previews){previews[track.id]}
    private fun rememberPreviews(value: JsonElement) {
        val o=value as? kotlinx.serialization.json.JsonObject?:return
        for(key in listOf("items","audios"))for(item in (o[key] as? kotlinx.serialization.json.JsonArray).orEmpty()) {
            val row=item as? kotlinx.serialization.json.JsonObject?:continue
            val id=(row["owner_id"] as? kotlinx.serialization.json.JsonPrimitive)?.content+"_"+(row["id"] as? kotlinx.serialization.json.JsonPrimitive)?.content
            MusicArtists.photo(row["thumb"]?:((row["album"] as? kotlinx.serialization.json.JsonObject)?.get("thumb")))?.let{url->
                synchronized(previews){previews[id]=url}
            }
        }
    }
    override suspend fun setArtistFollowed(access: MusicAccess, owner: Long, artistId: String, followed: Boolean) {
        musicCheck(artistId.isNotBlank() && artistId.length <= 500, MusicError.RESPONSE)
        musicCheck(NativeProtocol.owner(requestRaw(access, "users.get", emptyMap())) == owner, MusicError.ACCOUNT_CHANGED)
        val method = if (followed) "audio.followArtist" else "audio.unfollowArtist"
        val result = requestRaw(access, method, mapOf("artist_id" to artistId, "ref" to "audio_player"))
        musicCheck(result is JsonPrimitive && !result.isString && result.intOrNull == 1, MusicError.RESPONSE)
    }
    override suspend fun followedArtists(access: MusicAccess,owner: Long)=followedArtists(access,owner){_,_->}
    override suspend fun followedArtists(
        access: MusicAccess,
        owner: Long,
        progress: (List<MusicArtist>, Int) -> Unit,
    ): List<MusicArtist> {
        musicCheck(owner > 0 && (access.accountId == null || access.accountId == owner), MusicError.ACCOUNT_CHANGED)
        val method = NativeProtocol.FOLLOWED_ARTISTS
        var requests = 0
        suspend fun fetch(limit: Int): JsonElement = MusicPagination.retryTransientPage(
            retryAlso = MusicArtists::isFollowedServerFailure,
        ) {
            requests++
            artistRequest(access, method, mapOf("limit" to limit.toString()))
        }

        val first = try {
            fetch(MusicArtists.FOLLOWED_LIMIT)
        } catch (failure: ArtistLoadingFailure) {
            if (failure.code != MusicError.METHOD) throw failure
            return try {
                MusicArtists.subscriptions(owner, { artists, _ -> progress(artists, requests) }) { catalogMethod, fields ->
                    val params = fields.filterKeys { it != "current_user" }.toMutableMap()
                    params["lang"] = "ru"
                    if (catalogMethod == "catalog.getAudio") {
                        params["need_blocks"] = "1"
                        if (fields["current_user"] != "1") params["owner_id"] = owner.toString()
                    }
                    artistRequest(access, catalogMethod, params).also { requests++ }
                }
            } catch (catalogFailure: ArtistLoadingFailure) {
                if (catalogFailure.reason == ArtistFailureReason.SUBSCRIPTIONS_NOT_FOUND ||
                    catalogFailure.code in setOf(MusicError.METHOD, MusicError.DENIED)) throw failure
                throw catalogFailure
            }
        }
        return MusicArtists.followed(first, { artists -> progress(artists, requests) }, ::fetch)
    }
    private suspend fun artistRequest(access: MusicAccess, method: String, fields: Map<String, String>): JsonElement {
        val current = sessions?.continueRead(access) ?: access
        try {
            return request(current, method, fields).also {
                observe("artist_catalog_shape", mapOf("method" to method, "shape" to ArtistCatalogShape.describe(it)))
            }
        } catch (failure: MusicFailure) {
            val code = if (method == NativeProtocol.FOLLOWED_ARTISTS && failure.remoteCode == 8)
                MusicError.METHOD else failure.code
            throw ArtistLoadingFailure(ArtistFailureReason.REQUEST, code, method, failure = failure)
        }
    }
    override suspend fun artistDetails(access: MusicAccess, artist: MusicArtist) = artistDetails(access, artist) {}

    override suspend fun artistDetails(
        access: MusicAccess,
        artist: MusicArtist,
        progress: (MusicArtistDetails) -> Unit,
    ): MusicArtistDetails {
        suspend fun getCatalogue(method: String, fields: Map<String, String>) =
            MusicPagination.retryTransientPage(retryAlso = MusicArtists::isFollowedServerFailure) {
                artistRequest(access, method, fields + mapOf("lang" to "ru", "extended" to "1"))
            }

        val catalogue = try {
            val initial = getCatalogue("catalog.getAudioArtist", mapOf("artist_id" to artist.id, "need_blocks" to "1"))
            MusicArtists.artistCatalogue(initial, artist, ::getCatalogue)
        } catch (failure: MusicFailure) {
            if (failure.blocksArtistRead()) throw failure
            MusicArtistDetails(artist, NativePage(emptyList(), 0), emptyList(), complete = false)
        }
        val tracks = mutableListOf<NativeTrack>()
        val albumsByTrack = mutableMapOf<String, MusicAlbum>()
        val appearances = catalogue.appearances.toMutableList()
        var complete = catalogue.complete

        suspend fun snapshot(finished: Boolean): MusicArtistDetails = withContext(Dispatchers.Default) {
            val popular = catalogue.popular?.map { track ->
                albumsByTrack[track.id]?.let { track.copy(album = it) } ?: track
            }
            catalogue.copy(
                tracks = artistDiscography(tracks + popular.orEmpty()),
                popular = popular,
                appearances = appearances.toList(),
                complete = finished && complete,
            )
        }

        // Keep pages already received if an optional endpoint fails further into its result.
        suspend fun readTracks(fetch: suspend (Int) -> NativePage): List<NativeTrack> {
            var received: List<NativeTrack> = emptyList()
            try {
                received = MusicPagination.tracks(fetch, partial = { received = it.tracks }).tracks
            } catch (failure: MusicFailure) {
                if (failure.blocksArtistRead()) throw failure
                complete = false
            }
            return received
        }

        progress(snapshot(finished = false))
        tracks += readTracks { offset ->
            val result = artistRequest(access, "audio.getAudiosByArtist", mapOf("artist_id" to artist.id,
                "count" to NativeProtocol.LIMIT.toString(), "offset" to offset.toString()))
            decoded("audio.getAudiosByArtist", offset) { NativeProtocol.page(result) }
        }
        val knownArtistTracks = (tracks + catalogue.popular.orEmpty()).mapTo(hashSetOf(), NativeTrack::id)
        progress(snapshot(finished = false))

        suspend fun releaseTracks(release: MusicArtistRelease, guest: Boolean): List<NativeTrack> {
            val credited = mutableSetOf<String>()
            val page = readTracks { offset ->
                val result = playlistResponse(sessions?.continueRead(access) ?: access, release.playlist, offset, extended = guest)
                if (guest) credited += MusicArtists.creditedTracks(result, artist)
                trackPage(result, offset).also{rememberStreams(access,(result as JsonObject)["items"] as JsonArray,it.tracks)}
            }
            return page.filter { !guest || it.id in knownArtistTracks || it.id in credited }.map { track ->
                albumsByTrack.putIfAbsent(track.id, release.trackAlbum)
                track.copy(album = release.trackAlbum)
            }
        }

        var lastUpdate = System.nanoTime()
        suspend fun publishProgress() {
            if (System.nanoTime() - lastUpdate < 1_000_000_000L) return
            progress(snapshot(finished = false))
            lastUpdate = System.nanoTime()
        }
        for (release in catalogue.releases) {
            tracks += releaseTracks(release, guest = false)
            publishProgress()
        }
        for ((index, release) in catalogue.appearances.withIndex()) {
            val guestTracks = releaseTracks(release, guest = true)
            tracks += guestTracks
            appearances[index] = release.copy(featuredTracks = guestTracks.map { it.displayTitle }.distinct())
            publishProgress()
        }
        // The feed may omit release metadata or refer to another edition of the same recording.
        for (index in tracks.indices) {
            val track = tracks[index]
            albumsByTrack[track.id]?.let { tracks[index] = track.copy(album = it) }
        }
        return snapshot(finished = true)
    }
    private suspend fun request(access: MusicAccess, method: String, fields: Map<String,String> = emptyMap()): JsonElement {
        return sessions?.request(access){requestRaw(it,method,fields)}?:requestRaw(access,method,fields)
    }
    private suspend fun requestRaw(access: MusicAccess,method: String,fields: Map<String,String>): JsonElement = withContext(Dispatchers.IO) {
        musicCheck(NativeProtocol.validAccess(access.token,access.agent),MusicError.INVALID_ACCESS)
        musicCheck(method in NativeProtocol.methods && fields.keys.none { it in setOf("access_token","v","method") })
        val form = FormBody.Builder().add("access_token",access.token).add("v","5.199")
        fields.forEach { (k,v) -> form.add(k,v) }
        val req = Request.Builder().url("https://api.vk.com/method/$method")
            .header("User-Agent",access.agent).post(form.build()).build()
        val step = when {
            method in ArtistLoadingFailure.METHODS -> "artists"
            method == "users.get" -> "identity"
            method == "audio.get" -> "tracks"
            method in setOf("audio.getPlaylists", "audio.getPlaylistById") -> "catalog"
            method == "audio.delete" -> "library_remove"
            method in setOf("audio.followArtist", "audio.unfollowArtist") -> "artists"
            method == "audio.add" -> "library_add"
            method == "audio.search" -> "cover_search"
            else -> "resolve_media"
        }
        val startFields = mutableMapOf<String, Any?>(
            "stage" to step, "method" to method, "phase" to "start", "transport" to "native_https_api",
        )
        if (method == NativeProtocol.FOLLOWED_ARTISTS) startFields["limit"] = fields["limit"]?.toIntOrNull()
        observe("native_music_request", startFields)
        return@withContext try {
            val safetyLease=safety?.lease()
            MusicApiPacer.awaitSlot()
            if(safetyLease!=null)safety?.check(safetyLease)
            val response = (if(method in NativeProtocol.collectionWrites || method in setOf("audio.add", "audio.delete", "audio.followArtist", "audio.unfollowArtist"))mutationClient else client).newCall(req).readBounded(1_048_576)
            observe("native_music_request",mapOf("stage" to step,"method" to method,"phase" to "response","http_status" to response.status,"bytes" to response.bytes.size))
            if(response.status==429)throw MusicFailure(MusicError.RATE_LIMIT,httpStatus=response.status)
            // A private friend's section or a denied search is not proof that the account token expired.
            val scopedRead=method=="friends.get"||method=="users.get"&&fields["user_ids"]!=null||
                method in setOf("audio.get","audio.getPlaylists","audio.getPlaylistById")&&fields["owner_id"]?.toLongOrNull()?.let{it!=access.accountId}==true
            if(response.status==403&&(scopedRead||method in ArtistLoadingFailure.METHODS||method in setOf("audio.search","audio.getById","audio.add"))) {
                val explicit=runCatching{NativeProtocol.envelope(strictUtf8(response.bytes))}.exceptionOrNull() as? MusicFailure
                if(explicit?.remoteCode!=null)throw explicit
                throw MusicFailure(MusicError.DENIED,httpStatus=response.status)
            }
            if(response.status in setOf(401,403)) {
                val explicit=runCatching{NativeProtocol.envelope(strictUtf8(response.bytes))}.exceptionOrNull() as? MusicFailure
                if(explicit?.remoteCode!=null)throw explicit
                throw MusicFailure(if(response.status==401)MusicError.ACCESS else MusicError.DENIED,httpStatus=response.status)
            }
            if(response.status!=200)throw MusicFailure(MusicError.HTTP,httpStatus=response.status)
            withContext(Dispatchers.Default){NativeProtocol.envelope(strictUtf8(response.bytes)).also(::rememberPreviews)}
        } catch(e: CancellationException){throw e}
          catch(e: MusicFailure){safety?.stop(e.code);observe("native_music_failure",mapOf("stage" to step,"method" to method,"code" to e.code.name,"vk_code" to e.remoteCode,"kind" to e.kind?.name));throw e}
          catch(e: Exception){
              currentCoroutineContext().ensureActive()
              val failure=if(e is IOException)networkFailure(e) else MusicFailure(MusicError.RESPONSE,kind=MusicFailureKind.OTHER)
              observe("native_music_failure",mapOf("stage" to step,"method" to method,"code" to failure.code.name,"kind" to failure.kind?.name))
              throw failure
          }
    }
    override suspend fun library(access: MusicAccess): NativeProbe {
        val owner = NativeProtocol.owner(request(access,"users.get"))
        val page = libraryPage(access,owner,0)
        return NativeProbe(owner,page)
    }
    override suspend fun libraryPage(access: MusicAccess,owner: Long,offset: Int): NativePage {
        musicCheck(offset in 0..1_000_000)
        val response=request(access,"audio.get",mapOf("owner_id" to owner.toString(),"count" to NativeProtocol.LIMIT.toString(),"offset" to offset.toString()))
        return trackPage(response,offset).also{rememberStreams(access,(response as JsonObject)["items"] as JsonArray,it.tracks)}
    }
    override suspend fun catalog(access: MusicAccess, owner: Long)=catalogPage(access,owner,0)
    override suspend fun catalogPage(access: MusicAccess,owner: Long,offset: Int)=catalogPage(access,owner,offset,null)
    override suspend fun albumCatalogPage(access: MusicAccess,owner: Long,offset: Int)=albumCatalogPage(access,owner,offset,null)
    override suspend fun catalogPage(access: MusicAccess,owner: Long,offset: Int,startFrom: String?)=catalogPageFiltered(access,owner,offset,startFrom,false)
    override suspend fun albumCatalogPage(access: MusicAccess,owner: Long,offset: Int,startFrom: String?)=catalogPageFiltered(access,owner,offset,startFrom,true)
    private suspend fun catalogPageFiltered(access: MusicAccess,owner: Long,offset: Int,startFrom: String?,albums: Boolean): NativeCatalog {
        musicCheck(offset in 0..1_000_000)
        val fields=mutableMapOf("owner_id" to owner.toString(),"count" to NativeProtocol.LIMIT.toString())
        // The full list is the default; some clients ignore an explicit filters=all.
        if(albums)fields["filters"]="albums"
        if(startFrom!=null)fields["start_from"]=startFrom else fields["offset"]=offset.toString()
        val response=request(access,"audio.getPlaylists",fields)
        return decoded("audio.getPlaylists",offset){NativeProtocol.catalog(response)}.also{page->
            observe("native_catalog_page",mapOf("filter" to if(albums)"albums" else "all","offset" to offset,
                "cursor_requested" to (startFrom!=null),"cursor_field" to ((response as? kotlinx.serialization.json.JsonObject)?.containsKey("next_from")==true),
                "has_next_cursor" to (page.nextFrom!=null),"next_offset" to page.nextOffset,"entries" to page.lists.size,"expected_count" to page.count,
                "playlists" to page.lists.count{it.kind==PlaylistKind.PLAYLIST},"albums" to page.lists.count{it.kind==PlaylistKind.ALBUM},
                "untyped" to page.lists.count{it.kind==PlaylistKind.UNKNOWN},
                "deleted" to page.lists.count{it.deleted},"not_followed" to page.lists.count{it.following==false},
                "following_unknown" to page.lists.count{it.following==null},"empty" to page.lists.count{it.count==0},
                "original_reference" to page.lists.count{it.originalOwner!=null&&it.originalId!=null},
                "type_conflict" to page.lists.count{it.typeConflict},
                "response_field_count" to ((response as? JsonObject)?.size),
                "other_array_fields" to ((response as? JsonObject)?.count{(key,value)->key!="items"&&value is JsonArray}),
                "other_array_entries" to ((response as? JsonObject)?.filter{(key,value)->key!="items"&&value is JsonArray}?.values?.sumOf{(it as JsonArray).size})))
        }
    }
    override suspend fun playlistDetails(access: MusicAccess,list: NativePlaylist): NativePlaylist {
        val fields=mutableMapOf("owner_id" to list.owner.toString(),"playlist_id" to list.id.toString())
        list.accessKey?.let{fields["access_key"]=it}
        val response=request(access,"audio.getPlaylistById",fields)
        val detail=decoded("audio.getPlaylistById",0){NativeProtocol.playlistDetails(response)}
        musicCheck(detail.key==list.key,MusicError.RESPONSE)
        observe("native_catalog_type",mapOf("resolved" to (detail.kind!=PlaylistKind.UNKNOWN),"kind" to detail.kind.name))
        return detail
    }
    private fun <T> decoded(method: String,offset: Int,read:()->T): T = try{read()}catch(e: NativeDataFailure) {
        val failure=e.atOffset(offset)
        observe("native_music_parse_failure",mapOf("method" to method,"offset" to offset,"field" to failure.field,"position" to failure.position))
        throw failure
    }catch(e: MusicFailure) {
        if(e.code!=MusicError.RESPONSE)throw e
        observe("native_music_parse_failure",mapOf("method" to method,"offset" to offset,"field" to "response"))
        throw NativeDataFailure("response")
    }
    private fun trackPage(response: JsonElement,offset: Int)=decoded("audio.get",offset){NativeProtocol.page(response){field,index->
        observe("native_music_record_metadata",mapOf("incomplete" to (field!="album"),"method" to "audio.get","offset" to offset,"field" to field,"position" to offset+index))
    }}
    override suspend fun playlist(access: MusicAccess,list: NativePlaylist)=playlistPage(access,list,0)
    override suspend fun playlistPage(access: MusicAccess,list: NativePlaylist,offset: Int): NativePage {
        val response = playlistResponse(access, list, offset)
        val page = trackPage(response, offset)
        rememberStreams(access, (response as JsonObject)["items"] as JsonArray, page.tracks)
        return page
    }

    private suspend fun playlistResponse(access: MusicAccess, list: NativePlaylist, offset: Int, extended: Boolean = false): JsonElement {
        musicCheck(offset in 0..1_000_000)
        val params = mutableMapOf("owner_id" to list.owner.toString(),"playlist_id" to list.id.toString(),"count" to NativeProtocol.LIMIT.toString(),"offset" to offset.toString())
        list.accessKey?.let {params["access_key"]=it}
        if (extended) params["extended"] = "1"
        return request(access,"audio.get",params)
    }
    override suspend fun changeCollection(access: MusicAccess, list: NativePlaylist, change: CollectionChange) {
        musicCheck(list.owner > 0 && list.id > 0 &&
            NativeProtocol.owner(requestRaw(access, "users.get", emptyMap())) == list.owner, MusicError.ACCOUNT_CHANGED)
        val fields = mutableMapOf("owner_id" to list.owner.toString(), "playlist_id" to list.id.toString())
        val method = when (change) {
            is CollectionChange.Add, is CollectionChange.Remove -> {
                val tracks = if (change is CollectionChange.Add) change.tracks else (change as CollectionChange.Remove).tracks
                musicCheck(tracks.isNotEmpty(), MusicError.RESPONSE)
                fields["audio_ids"] = tracks.joinToString(",") { track ->
                    val link = VkMusicLinks.track(track.id, track.accessKey) ?: throw MusicFailure(MusicError.RESPONSE)
                    if (change is CollectionChange.Add) link.audioReference else link.trackId
                }
                if (change is CollectionChange.Add) "audio.addToPlaylist" else "audio.removeFromPlaylist"
            }
            is CollectionChange.Move -> {
                val raw = requestRaw(access, "audio.getPlaylistById", fields) as? JsonObject ?: throw MusicFailure(MusicError.RESPONSE)
                musicCheck(NativeProtocol.playlistDetails(raw).key == list.key, MusicError.RESPONSE)
                val track = VkMusicLinks.track(change.track.id) ?: throw MusicFailure(MusicError.RESPONSE)
                fields["title"] = raw.getValue("title").jsonPrimitive.content
                fields["description"] = raw["description"]?.jsonPrimitive?.contentOrNull.orEmpty()
                fields["reorder_actions"] = "[[${track.owner},${track.id},${change.position}]]"
                "execute.savePlaylist"
            }
            CollectionChange.Delete -> "audio.deletePlaylist"
        }
        val response = requestRaw(access, method, fields)
        if (change == CollectionChange.Delete) LibraryRemovalProtocol.success(response)
        else musicCheck(response !is JsonNull && (response !is JsonPrimitive || response.content !in setOf("0","false")), MusicError.RESPONSE)
    }

    override suspend fun addLibraryTrack(access: MusicAccess, owner: Long, track: NativeTrack, beforeSend: suspend () -> Unit): Long {
        val source = VkMusicLinks.track(track.id, track.accessKey) ?: throw MusicFailure(MusicError.RESPONSE)
        musicCheck(owner > 0 && (access.accountId == null || access.accountId == owner), MusicError.ACCOUNT_CHANGED)
        val fields = mutableMapOf("owner_id" to source.owner.toString(), "audio_id" to source.id.toString())
        source.accessKey?.let { fields["access_key"] = it }
        // Authorize the exact token used for the write. A transport failure must not replay audio.add.
        musicCheck(NativeProtocol.owner(requestRaw(access, "users.get", emptyMap())) == owner, MusicError.ACCOUNT_CHANGED)
        beforeSend()
        val response = requestRaw(access, "audio.add", fields) as? JsonPrimitive
        return response?.takeUnless { it.isString }?.longOrNull?.takeIf { it > 0 }
            ?: throw MusicFailure(MusicError.RESPONSE)
    }
    override suspend fun removeLibraryTrack(access: MusicAccess,owner: Long,track: NativeTrack) {
        val id=LibraryRemovalProtocol.audioId(owner,track)
        // Bind the exact supplied token to the confirmed account. Never replay a mutation via sessions.request.
        musicCheck(NativeProtocol.owner(requestRaw(access,"users.get",emptyMap()))==owner,MusicError.ACCESS)
        LibraryRemovalProtocol.success(requestRaw(access,"audio.delete",mapOf("owner_id" to owner.toString(),"audio_id" to id.toString())))
    }
    override suspend fun searchArtwork(access: MusicAccess,query: String,offset: Int): ArtworkMatches {
        val text=ArtworkQuery.text(query)
        musicCheck(!ArtworkQuery.isLink(text)&&offset>=0&&offset<ArtworkQuery.MAX_RESULTS&&offset%ArtworkQuery.PAGE_SIZE==0,MusicError.RESPONSE)
        return NativeProtocol.artworkSearch(request(access,"audio.search",mapOf("q" to text,"count" to ArtworkQuery.PAGE_SIZE.toString(),
            "offset" to offset.toString(),"auto_complete" to "0","search_own" to "0","sort" to "2")),offset)
    }
    override suspend fun artworkRecord(access: MusicAccess,id: String): ArtworkMatch? {
        musicCheck(Regex("-?[1-9][0-9]*_[1-9][0-9]*").matches(id),MusicError.RESPONSE)
        return NativeProtocol.artworkRecord(request(access,"audio.getById",mapOf("audios" to id)),id)
    }
    override suspend fun searchMetadata(access: MusicAccess,query: String,offset: Int): MetadataMatches {
        val text=ArtworkQuery.text(query)
        musicCheck(!ArtworkQuery.isLink(text)&&offset>=0&&offset<ArtworkQuery.MAX_RESULTS&&offset%ArtworkQuery.PAGE_SIZE==0,MusicError.RESPONSE)
        return NativeProtocol.metadataSearch(request(access,"audio.search",mapOf("q" to text,"count" to ArtworkQuery.PAGE_SIZE.toString(),
            "offset" to offset.toString(),"auto_complete" to "0","search_own" to "0","sort" to "2")),offset)
    }
    override suspend fun metadata(access: MusicAccess,id: String): NativeTrack? {
        musicCheck(Regex("-?[1-9][0-9]*_[1-9][0-9]*").matches(id),MusicError.RESPONSE)
        return NativeProtocol.metadataRecord(request(access,"audio.getById",mapOf("audios" to id)),id)
    }
    private data class CoverHint(val token: String,val result: Result<List<ArtworkCandidate>>)
    private val coverHints=object: LinkedHashMap<String,CoverHint>(4,.75f,true){override fun removeEldestEntry(eldest: MutableMap.MutableEntry<String,CoverHint>?)=size>8}
    override suspend fun artwork(access: MusicAccess,track: NativeTrack): String? = artworkCandidates(access,track).firstOrNull()?.url
    override suspend fun artworkCandidates(access: MusicAccess,track: NativeTrack): List<ArtworkCandidate> {
        synchronized(coverHints){coverHints.remove(track.id)?.takeIf{it.token==access.credentialId}?.let{return it.result.getOrThrow()}}
        val link = VkMusicLinks.track(track.id, track.accessKey) ?: throw MusicFailure(MusicError.RESPONSE)
        return NativeProtocol.artworkCandidates(audioRecord(access, link), track)
    }
    override suspend fun linkedTrack(access: MusicAccess, link: VkMusicLink.Track): NativeTrack? {
        val response = audioRecord(access, link)
        val track = NativeProtocol.metadataRecord(response, link.trackId) ?: return null
        val shared = track.copy(accessKey = link.accessKey ?: track.accessKey)
        val rows = response as JsonArray
        rememberStreams(access, rows, listOf(shared))
        rememberPreviews(buildJsonObject { put("items", rows) })
        return shared
    }

    private suspend fun audioRecord(access: MusicAccess, link: VkMusicLink.Track): JsonElement {
        if (link.accessKey != null) {
            try {
                val response = request(access, "audio.getById", mapOf("audios" to link.audioReference))
                if ((response as? JsonArray)?.isEmpty() != true) return response
            } catch (e: MusicFailure) {
                // Some VK clients accept only the two-part ID for public audio.
                if (e.remoteCode != 100) throw e
            }
        }
        return request(access, "audio.getById", mapOf("audios" to link.trackId))
    }

    private fun rememberStreams(access: MusicAccess, rows: JsonArray, tracks: List<NativeTrack>) {
        rows.zip(tracks).forEach { (row, track) ->
            if(track.restricted||track.metadataError!=null||track.duration<=0) {
                VkStreamHints.forget(access,track)
                MusicTrackStatus.hints.record(access.readSessionId,track.id,true)
            }
            if (row is JsonObject && track.metadataError == null && track.duration > 0 && !track.restricted) {
                try {
                    VkStreamHints.remember(access, track, NativeProtocol.resolveMediaRow(row, track))
                    MusicTrackStatus.hints.record(access.readSessionId,track.id,false)
                }
                catch (_: MusicFailure) { /* A missing or unusable URL leaves on-demand resolution available. */ }
            }
        }
    }

    override suspend fun media(access: MusicAccess,track: NativeTrack): String=resolve(access,track).url
    override suspend fun resolve(access: MusicAccess, track: NativeTrack): ResolvedAudio =
        VkStreamHints.read(access, track)?.also{MusicTrackStatus.hints.record(access.readSessionId,track.id,false)} ?: resolveFresh(access, track)

    override suspend fun resolveFresh(access: MusicAccess, track: NativeTrack): ResolvedAudio {
        try {
            return resolveFreshRecord(access,track).also {
                VkStreamHints.remember(access,track,it)
                MusicTrackStatus.hints.record(access.readSessionId,track.id,false)
            }
        }catch(e: MusicFailure) {
            if(e.code==MusicError.UNAVAILABLE||e.code==MusicError.DENIED) {
                VkStreamHints.forget(access,track)
                MusicTrackStatus.hints.record(access.readSessionId,track.id,true)
            }
            throw e
        }
    }

    private suspend fun resolveFreshRecord(access: MusicAccess, track: NativeTrack): ResolvedAudio {
        val link = VkMusicLinks.track(track.id, track.accessKey) ?: throw MusicFailure(MusicError.RESPONSE)
        return try {
            val response = audioRecord(access, link)
            val resolved = NativeProtocol.resolveMedia(response, track)
            rememberCover(access, track, response)
            resolved
        } catch (failure: MusicFailure) {
            if (failure is TrackUnavailable && failure.issue == TrackAccessIssue.RESTRICTED) throw failure
            if (track.audioOrigin == null || failure.code !in setOf(
                    MusicError.UNAVAILABLE, MusicError.METHOD, MusicError.MEDIA_URL))
                throw if (failure.code == MusicError.DENIED) TrackUnavailable(TrackAccessIssue.DENIED, failure.remoteCode) else failure
            refreshFromOrigin(access, track, track.audioOrigin)
        }
    }

    private fun rememberCover(access: MusicAccess, track: NativeTrack, record: JsonElement) {
        val cover = runCatching { NativeProtocol.artworkCandidates(record, track) }
        synchronized(coverHints) { coverHints[track.id] = CoverHint(access.credentialId, cover) }
    }

    private suspend fun refreshFromOrigin(access: MusicAccess, track: NativeTrack, origin: AudioOrigin): ResolvedAudio {
        val response = when (origin) {
            is AudioOrigin.Search -> searchResponse(access, MusicSearchQuery.text(origin.query), origin.offset)
            is AudioOrigin.Collection -> playlistResponse(access,
                NativePlaylist(origin.owner, origin.id, "", 0, origin.accessKey, null, null, null), origin.offset)
        }
        val row = streamRow(response, track) ?: if (origin is AudioOrigin.Search) {
            val text = MusicSearchQuery.text("${track.artist} ${track.displayTitle}".take(300))
            if (text == origin.query && origin.offset == 0) null
            else streamRow(searchResponse(access, text, 0), track)
        } else null
        val record = row ?: throw TrackUnavailable(TrackAccessIssue.NOT_RETURNED)
        val resolved = NativeProtocol.resolveMediaRow(record, track)
        rememberCover(access, track, JsonArray(listOf(record)))
        VkStreamHints.remember(access, track, resolved)
        return resolved
    }

    private fun streamRow(response: JsonElement, track: NativeTrack): JsonObject? {
        val page = NativeProtocol.page(response)
        val index = page.tracks.indexOfFirst { it.id == track.id && it.duration == track.duration && !it.restricted && it.metadataError == null }
        return if (index >= 0) ((response as JsonObject)["items"] as JsonArray)[index] as? JsonObject else null
    }
}

internal object NetworkClients {
    internal val resources=ResourceCooldown()
    fun api(policy: SafetyPolicy?=AccountSafetyManager.policy,resources: ResourceCooldown=NetworkClients.resources) = OkHttpClient.Builder().cookieJar(CookieJar.NO_COOKIES).followRedirects(false).followSslRedirects(false)
        .authenticator(Authenticator.NONE).proxyAuthenticator(Authenticator.NONE).cache(null)
        .retryOnConnectionFailure(false).addInterceptor(SafetyInterceptor(policy,resources))
        .connectTimeout(10,TimeUnit.SECONDS).readTimeout(25,TimeUnit.SECONDS).callTimeout(35,TimeUnit.SECONDS).build()
    fun media(policy: SafetyPolicy?=AccountSafetyManager.policy,resources: ResourceCooldown=NetworkClients.resources) = api(policy,resources).newBuilder().callTimeout(0,TimeUnit.MILLISECONDS).build()
}
internal data class BoundedResponse(val status: Int,val bytes: ByteArray,val location: String?,val mediaType: String? = null,
    val charset: String? = null)
internal fun strictUtf8(bytes: ByteArray): String = try {
    Charsets.UTF_8.newDecoder().onMalformedInput(CodingErrorAction.REPORT).onUnmappableCharacter(CodingErrorAction.REPORT)
        .decode(ByteBuffer.wrap(bytes)).toString().removePrefix("\uFEFF")
}catch(_: Exception){throw MusicFailure(MusicError.RESPONSE)}

/** Blocking stream IO belongs to Dispatchers.IO; cancellation closes the actual socket too. */
internal suspend fun <T> Call.withResponse(block: suspend (Response)->T): T = withContext(Dispatchers.IO) {
    val call=this@withResponse
    val watcher=launch(start=CoroutineStart.UNDISPATCHED) {try{awaitCancellation()}finally{call.cancel()}}
    try {call.execute().use {currentCoroutineContext().ensureActive();block(it)}}
    finally {watcher.cancel()}
}
internal suspend fun Call.readBounded(max: Int): BoundedResponse = withResponse { r ->
    val body=r.body ?: throw MusicFailure(MusicError.RESPONSE)
    musicCheck(body.contentLength()<=max,MusicError.TOO_LARGE)
    val out=ByteArrayOutputStream();val buffer=ByteArray(16384)
    body.byteStream().use { input ->
        while(true){currentCoroutineContext().ensureActive();val n=input.read(buffer);if(n<0)break
            musicCheck(out.size()+n<=max,MusicError.TOO_LARGE);out.write(buffer,0,n)}
    }
    musicCheck(body.contentLength()<0 || out.size().toLong()==body.contentLength(),MusicError.INCOMPLETE)
    BoundedResponse(r.code,out.toByteArray(),r.header("Location"),body.contentType()?.let{it.type+"/"+it.subtype},
        body.contentType()?.charset()?.name())
}
