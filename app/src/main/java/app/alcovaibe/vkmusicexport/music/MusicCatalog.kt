package app.alcovaibe.vkmusicexport.music

internal enum class CatalogSection(val title: String,val kind: PlaylistKind?) {
    LIBRARY("Моя музыка",null),PLAYLISTS("Плейлисты",PlaylistKind.PLAYLIST),
    ALBUMS("Альбомы",PlaylistKind.ALBUM),UNKNOWN("Подборки",PlaylistKind.UNKNOWN);
    companion object {
        fun forKind(kind: PlaylistKind)=entries.first{it.kind==kind}
    }
}

internal object MusicCatalog {
    /** The same server classification is used for the viewer and friends. */
    suspend fun load(api: MusicApi,access: MusicAccess,owner: Long,guard: suspend()->Unit={},personal: Boolean=true,partial:(NativeCatalog)->Unit={},
        onPagination:(String,NativeCatalog)->Unit={_,_->},inspectGap: Boolean=false,progress:(Int,Int)->Unit={_,_->}): NativeCatalog {
        fun eligible(list: NativePlaylist)=!list.deleted&&(!personal||list.owner==owner||list.following!=false)
        val all=MusicPagination.catalogCursor({offset,cursor->guard();api.catalogPage(access,owner,offset,cursor).also{guard()}},progress,{part->partial(part.copy(lists=part.lists.filter(::eligible)))})
        guard()
        onPagination("all",all)
        var firstAlbumRetries=0
        var albumScanIncomplete=false
        val first=try{MusicPagination.retryTransientPage(onRetry={firstAlbumRetries++}) {
            guard();api.albumCatalogPage(access,owner,0).also{guard()}
        }}catch(e: MusicFailure){
            when(e.code) {
                MusicError.METHOD,MusicError.DENIED -> null
                // The unfiltered response is authoritative for playlists. A malformed
                // optional album-filter response must not replace a complete catalog
                // with a stale snapshot; keep album completeness explicitly unverified.
                MusicError.RESPONSE,MusicError.INCOMPLETE -> {albumScanIncomplete=true;null}
                else -> throw e
            }
        }
        val albums=try{first?.let{page->
                MusicPagination.catalogCursor({offset,cursor->
                    guard()
                    (if(offset==0&&cursor==null)page else api.albumCatalogPage(access,owner,offset,cursor)
                        ?:throw MusicFailure(MusicError.INCOMPLETE)).also{guard()}
                }).let{result->result.copy(pagination=result.pagination?.let{stats->
                    stats.copy(retries=stats.retries+firstAlbumRetries)
                })}
            }
        }catch(e: MusicFailure){
            if(e.code in setOf(MusicError.RESPONSE,MusicError.INCOMPLETE)) {
                albumScanIncomplete=true
                null
            } else throw e
        }
        albums?.let{onPagination("albums",it)}
        val merged=linkedMapOf<String,NativePlaylist>()
        (all.lists+albums?.lists.orEmpty()).forEach{list->merged[list.key]=merged[list.key]?.reconciled(list)?:list}
        // A filter response may be ignored by VK. Never let it overrule explicit item metadata.
        val filterConfirmed=all.complete&&albums?.complete==true&&albums.lists.none{it.kind==PlaylistKind.PLAYLIST}&&
            albums.lists.map{it.key}.toSet()!=all.lists.map{it.key}.toSet()
        val albumKeys=if(filterConfirmed)albums!!.lists.flatMap{listOf(it.key)+listOfNotNull(it.originalOwner?.let{o->it.originalId?.let{i->"playlist:$o:$i"}})}.toSet() else emptySet()
        val current=merged.values.filter(::eligible).map{list->
            val original=list.originalOwner?.let{o->list.originalId?.let{i->"playlist:$o:$i"}}
            if(list.kind!=PlaylistKind.UNKNOWN)list
            else if(!list.typeConflict&&filterConfirmed)list.classified(if(list.key in albumKeys||original in albumKeys)PlaylistKind.ALBUM else PlaylistKind.PLAYLIST)
            else {
                guard()
                val detail=try{api.playlistDetails(access,list).also{guard()}}catch(e: MusicFailure){
                    if(e.code in setOf(MusicError.ACCESS,MusicError.INVALID_ACCESS,MusicError.ACCOUNT_CHANGED,MusicError.CAPTCHA,MusicError.VALIDATION,MusicError.RATE_LIMIT))throw e
                    null
                }
                if(detail==null||detail.kind==PlaylistKind.UNKNOWN)list else {
                    musicCheck(detail.key==list.key)
                    NativePlaylist(list.owner,list.id,detail.title,detail.count,detail.accessKey?:list.accessKey,
                        detail.originalOwner?:list.originalOwner,detail.originalId?:list.originalId,detail.nativeType,detail.kind,
                        detail.following?:list.following,detail.deleted||list.deleted,detail.photo?:list.photo)
                }
            }
        }
        guard()
        val explicitAlbumKeys=all.lists.filter{it.kind==PlaylistKind.ALBUM}.mapTo(hashSetOf()){it.key}
        val albumFilterKeys=albums?.lists.orEmpty().mapTo(hashSetOf()){it.key}
        val baseScan=all.pagination
        val cleanCursorEnd=baseScan?.reason==CatalogStopReason.EARLY_END&&
            baseScan.positions==baseScan.received&&baseScan.received==baseScan.unique
        val gapAudit=CatalogGapAudit.inspect(all,albums,owner,personal,inspectGap,guard){offset,cursor->api.catalogPage(access,owner,offset,cursor)}
        val confirmedAlbumCoverage=personal&&cleanCursorEnd&&albums?.complete==true&&albums.lists.size==albums.count&&
            albums.lists.all{it.kind==PlaylistKind.ALBUM&&!it.typeConflict}&&
            gapAudit?.contradictsAlbums!=true&&
            all.lists.none{it.kind==PlaylistKind.UNKNOWN||it.typeConflict}&&albumFilterKeys.containsAll(explicitAlbumKeys)&&
            current.none{it.kind==PlaylistKind.UNKNOWN||it.typeConflict}&&
            all.lists.any{it.kind==PlaylistKind.PLAYLIST}
        // An incomplete optional album filter does not invalidate a complete unfiltered
        // response when EVERY album already received from that filter occurs in the base list.
        // If it exposes extra entries, retain the warning for albums and category downloads.
        val baseKeys=all.lists.mapTo(hashSetOf()){it.key}
        val missingFromBase=albums?.lists?.any{it.key !in baseKeys}==true ||
            (albums!=null&&albums.count>all.count)
        val optionalAlbumsIncomplete=albumScanIncomplete||(albums?.complete==false&&missingFromBase)
        return NativeCatalog(current,maxOf(all.count,merged.size),
            all.complete&&!optionalAlbumsIncomplete,baseComplete=all.complete,
            optionalAlbumsIncomplete=optionalAlbumsIncomplete,
            pagination=all.pagination,albumsPagination=albums?.pagination,
            albumCoverageConfirmed=confirmedAlbumCoverage,gapAudit=gapAudit)
    }

    fun visible(state: NativeMusicState,section: CatalogSection=state.catalogSection,onlyPending: Boolean=false)=
        lists(state.catalog,section).filter{!onlyPending||it.key !in state.hiddenCatalog}

    fun lists(catalog: NativeCatalog?,section: CatalogSection): List<NativePlaylist> =
        catalog?.lists.orEmpty().filter{it.kind==section.kind}
}
