package app.alcovaibe.vkmusicexport.music

import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.Json
import org.junit.Assert.*
import org.junit.Test

class MusicCatalogTest {
    private fun list(id: Long,kind: PlaylistKind)=NativePlaylist(12,id,"Collection $id",1,null,null,null,null,kind)
    @Test fun completePaginationFindsAlbumsBeyondTheFirstHundredBeforeFiltering()=runBlocking {
        val input=(1L..100L).map{list(it,PlaylistKind.PLAYLIST)}+list(101,PlaylistKind.ALBUM)+list(102,PlaylistKind.UNKNOWN)
        val offsets=mutableListOf<Int>()
        val catalog=MusicPagination.catalog({offset->offsets.add(offset);NativeCatalog(input.drop(offset).take(100),input.size)})
        assertEquals(listOf(0,100),offsets);assertTrue(catalog.complete)
        assertEquals(100,MusicCatalog.lists(catalog,CatalogSection.PLAYLISTS).size)
        assertEquals(listOf(input[100]),MusicCatalog.lists(catalog,CatalogSection.ALBUMS))
        assertEquals(listOf(input[101]),MusicCatalog.lists(catalog,CatalogSection.UNKNOWN))
    }
    @Test fun numericTypesAreResolvedByServerAlbumMembershipWithoutMisclassifyingPlaylists()=runBlocking {
        val raw=NativeProtocol.catalog(Json.parseToJsonElement("""{"count":4,"items":[
            {"owner_id":12,"id":1,"title":"Плейлист 28.10.2026","count":1,"type":0},
            {"owner_id":-9,"id":2,"title":"I AM","count":1,"type":1,"is_following":1},
            {"owner_id":-9,"id":3,"title":"Removed","count":1,"type":1,"is_following":false},
            {"owner_id":12,"id":4,"title":"Deleted own","count":1,"type":0,"is_deleted":true}]}"""))
        val api=object: MusicApi {
            override suspend fun library(access: MusicAccess)=error("unused")
            override suspend fun catalog(access: MusicAccess,owner: Long)=raw
            override suspend fun albumCatalogPage(access: MusicAccess,owner: Long,offset: Int)=NativeCatalog(listOf(raw.lists[1],raw.lists[2]),2)
            override suspend fun playlist(access: MusicAccess,list: NativePlaylist)=error("unused")
            override suspend fun media(access: MusicAccess,track: NativeTrack)=error("unused")
        }
        val catalog=MusicCatalog.load(api,MusicAccess("synthetic","CI/1"),12)
        assertEquals(2,catalog.lists.size);assertTrue(catalog.complete)
        assertEquals(listOf("I AM"),MusicCatalog.lists(catalog,CatalogSection.ALBUMS).map{it.title})
        assertEquals(listOf("Плейлист 28.10.2026"),MusicCatalog.lists(catalog,CatalogSection.PLAYLISTS).map{it.title})
        assertTrue(MusicCatalog.lists(catalog,CatalogSection.UNKNOWN).isEmpty())
    }
    @Test fun untypedCollectionCanBeDownloadedWithoutManualChoiceAndLibraryAlbumGroupsRemainExplicit() {
        val track=NativeTrack("12_1","Song","Artist",1,album=MusicAlbum("album:9","Release"))
        val page=NativePage(listOf(track),1);val unknown=list(7,PlaylistKind.UNKNOWN)
        assertTrue(ExportLayout.relative(ExportLayout.playlist(page,unknown).single()).contains("/Подборки/"))
        assertEquals(1,ExportLayout.library(page,albums=false).size)
        assertEquals(2,ExportLayout.library(page,albums=true).size)
    }
    @Test fun repeatedPositionsRetainRicherTypesWithoutFalseIncompleteWarningsButStuckPagesDo()=runBlocking {
        val a=list(1,PlaylistKind.PLAYLIST);val b=list(2,PlaylistKind.UNKNOWN);val c=list(3,PlaylistKind.PLAYLIST)
        val typedB=list(2,PlaylistKind.ALBUM)
        val offsets=mutableListOf<Int>()
        val result=MusicPagination.catalog({offset->offsets.add(offset);NativeCatalog(if(offset==0)listOf(a,b)else listOf(typedB,c),4)})
        assertEquals(listOf(0,2),offsets);assertEquals(listOf(a.key,b.key,c.key),result.lists.map{it.key});assertTrue(result.complete)
        assertEquals(listOf(PlaylistKind.PLAYLIST,PlaylistKind.ALBUM,PlaylistKind.PLAYLIST),result.lists.map{it.kind})
        assertFalse(MusicPagination.catalog({NativeCatalog(listOf(a,b),4)}).complete)
        assertFalse(MusicPagination.catalog({offset->NativeCatalog(if(offset==0)listOf(a)else emptyList(),4)}).complete)
        val enriched=MusicPagination.catalog({offset->NativeCatalog(listOf(if(offset==0)b else typedB),3)})
        assertFalse(enriched.complete);assertEquals(PlaylistKind.ALBUM,enriched.lists.single().kind)
    }
    @Test fun unsupportedAlbumFilterLeavesUntypedCollectionsDownloadableWithoutManualClassification()=runBlocking {
        val unknown=list(7,PlaylistKind.UNKNOWN)
        val api=object: MusicApi {
            override suspend fun library(access: MusicAccess)=error("unused")
            override suspend fun catalog(access: MusicAccess,owner: Long)=NativeCatalog(listOf(unknown),1)
            override suspend fun albumCatalogPage(access: MusicAccess,owner: Long,offset: Int): NativeCatalog=throw MusicFailure(MusicError.METHOD)
            override suspend fun playlist(access: MusicAccess,list: NativePlaylist)=error("unused")
            override suspend fun media(access: MusicAccess,track: NativeTrack)=error("unused")
        }
        val catalog=MusicCatalog.load(api,MusicAccess("synthetic","CI/1"),12)
        assertTrue(catalog.complete)
        assertEquals(listOf(unknown),MusicCatalog.lists(catalog,CatalogSection.UNKNOWN))
    }

    @Test fun laterMalformedOptionalAlbumPageKeepsCompleteBaseCatalogButBlocksAlbumBulkDownload()=runBlocking {
        val playlist=list(1,PlaylistKind.PLAYLIST);val album=list(2,PlaylistKind.ALBUM)
        val api=object: MusicApi {
            override suspend fun library(access: MusicAccess)=error("unused")
            override suspend fun catalog(access: MusicAccess,owner: Long)=NativeCatalog(listOf(playlist,album),2)
            override suspend fun albumCatalogPage(access: MusicAccess,owner: Long,offset: Int): NativeCatalog =
                NativeCatalog(listOf(album),3,nextFrom="synthetic-cursor",cursorBased=true)
            override suspend fun albumCatalogPage(access: MusicAccess,owner: Long,offset: Int,startFrom: String?): NativeCatalog? =
                throw MusicFailure(MusicError.RESPONSE)
            override suspend fun playlistDetails(access: MusicAccess,list: NativePlaylist)=list
            override suspend fun playlist(access: MusicAccess,list: NativePlaylist)=error("unused")
            override suspend fun media(access: MusicAccess,track: NativeTrack)=error("unused")
        }

        val catalog=MusicCatalog.load(api,MusicAccess("synthetic","CI/1"),12)

        assertTrue(catalog.baseComplete)
        assertTrue(catalog.completeFor(PlaylistKind.PLAYLIST))
        assertFalse(catalog.completeFor(PlaylistKind.ALBUM))
        assertTrue(catalog.optionalAlbumsIncomplete)
        assertEquals(listOf(playlist,album),catalog.lists)
    }

    @Test fun cursorGapAuditSeparatesAlbumCoverageAndNeverTrustsDiagnosticTail()=runBlocking {
        val playlists=(1L..303L).map{list(it,PlaylistKind.PLAYLIST)}
        val albums=(304L..324L).map{list(it,PlaylistKind.ALBUM)}
        val entries=playlists+albums
        val calls=mutableListOf<Pair<Int,String?>>()
        val api=object: MusicApi {
            override suspend fun library(access: MusicAccess)=error("unused")
            override suspend fun catalog(access: MusicAccess,owner: Long)=error("unused")
            override suspend fun catalogPage(access: MusicAccess,owner: Long,offset: Int,startFrom: String?): NativeCatalog {
                calls.add(offset to startFrom)
                if(offset==324)return NativeCatalog(listOf(list(999,PlaylistKind.PLAYLIST)),341)
                val page=entries.drop(offset).take(100)
                return NativeCatalog(page,341,nextFrom=if(offset+page.size<324)"cursor-$offset" else null,cursorBased=true)
            }
            override suspend fun albumCatalogPage(access: MusicAccess,owner: Long,offset: Int)=NativeCatalog(albums,21)
            override suspend fun playlist(access: MusicAccess,list: NativePlaylist)=error("unused")
            override suspend fun media(access: MusicAccess,track: NativeTrack)=error("unused")
        }
        val catalog=MusicCatalog.load(api,MusicAccess("synthetic","CI/1"),12,inspectGap=true)
        assertEquals(324,catalog.lists.size)
        assertFalse(catalog.complete)
        assertFalse(catalog.completeFor(PlaylistKind.PLAYLIST))
        assertTrue(catalog.completeFor(PlaylistKind.ALBUM))
        assertEquals(17,catalog.gapAudit!!.fields["gap"])
        assertEquals(1,catalog.gapAudit!!.fields["tail_new"])
        assertEquals(324 to null,calls.last())
        assertEquals(5,calls.size)
        assertFalse(catalog.lists.any{it.id==999L})
    }

    @Test fun gapAuditFlagsUnknownAlbumAndDoesNotRetrySafetyFailure()=runBlocking {
        val base=NativeCatalog(listOf(list(1,PlaylistKind.PLAYLIST)),18,false,
            pagination=CatalogPaginationStats(1,1,1,1,18,CatalogStopReason.EARLY_END,0))
        val albums=NativeCatalog(emptyList(),0)
        val audit=CatalogGapAudit.inspect(base,albums,12,true,true,{}){_,_->
            NativeCatalog(listOf(list(2,PlaylistKind.ALBUM)),18)
        }
        assertTrue(audit!!.contradictsAlbums)
        assertEquals(1,audit.fields["tail_new_albums"])
        var calls=0
        try {
            CatalogGapAudit.inspect(base,albums,12,true,true,{}){_,_->calls++;throw MusicFailure(MusicError.RATE_LIMIT)}
            fail("Expected safety stop")
        }catch(e: MusicFailure){assertEquals(MusicError.RATE_LIMIT,e.code)}
        assertEquals(1,calls)
    }

    @Test fun gapAuditFollowsReturnedCursorWithoutAddingDuplicateObjectsOrLooping()=runBlocking {
        val known=list(1,PlaylistKind.PLAYLIST)
        val base=NativeCatalog(listOf(known),18,false,
            pagination=CatalogPaginationStats(1,1,1,1,18,CatalogStopReason.EARLY_END,0))
        val calls=mutableListOf<Pair<Int,String?>>()
        val audit=CatalogGapAudit.inspect(base,null,12,true,true,{}){offset,cursor->
            calls.add(offset to cursor)
            if(cursor==null)NativeCatalog(listOf(known),18,nextFrom="synthetic-next")
            else NativeCatalog(listOf(known,list(2,PlaylistKind.PLAYLIST)),18,nextFrom="synthetic-next")
        }!!
        assertEquals(listOf(1 to null,2 to "synthetic-next"),calls)
        assertEquals(2,audit.fields["tail_pages"])
        assertEquals(1,audit.fields["tail_new"])
        assertEquals(1,audit.fields["tail_known"])
        assertEquals("REPEATED_CURSOR",audit.fields["tail_stop_reason"])
        assertFalse(audit.fields.values.contains("synthetic-next"))
    }

    @Test fun gapAuditStopsAfterTwoKnownOnlyPages()=runBlocking {
        val known=list(1,PlaylistKind.PLAYLIST)
        val base=NativeCatalog(listOf(known),18,false,
            pagination=CatalogPaginationStats(1,1,1,1,18,CatalogStopReason.EARLY_END,0))
        var calls=0
        val audit=CatalogGapAudit.inspect(base,null,12,true,true,{}){_,_->
            calls++;NativeCatalog(listOf(known),18,nextFrom="synthetic-$calls")
        }!!
        assertEquals(2,calls)
        assertEquals("KNOWN_ONLY",audit.fields["tail_stop_reason"])
        assertEquals(0,audit.fields["tail_new"])
    }

    @org.junit.Test fun downloadedCollectionsRemainInMainCatalogUnlessPendingFilterIsExplicit() {
        val album=NativePlaylist(12,7,"Album",1,null,null,null,1)
        val state=NativeMusicState(catalog=NativeCatalog(listOf(album),1),catalogSection=CatalogSection.ALBUMS,
            hiddenCatalog=setOf(album.key))
        org.junit.Assert.assertEquals(listOf(album.key),MusicCatalog.visible(state).map{it.key})
        org.junit.Assert.assertTrue(MusicCatalog.visible(state,onlyPending=true).isEmpty())
    }
}
