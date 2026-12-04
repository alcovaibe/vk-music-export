package app.alcovaibe.vkmusicexport.music

/** Diagnostic-only evidence. Never persist or report identities, cursors, titles, keys or raw payloads. */
internal class CatalogGapAudit(val fields: Map<String,Any?>,val contradictsAlbums: Boolean=false) {
    companion object {
        suspend fun inspect(base: NativeCatalog,albums: NativeCatalog?,owner: Long,personal: Boolean,probe: Boolean,
            guard: suspend()->Unit,fetch: suspend(Int,String?)->NativeCatalog): CatalogGapAudit? {
            val scan=base.pagination?:return null
            val missing=scan.expected-scan.positions
            if(missing<=0)return null
            val keys=base.lists.mapTo(hashSetOf()){it.key}
            val filtered=albums?.lists.orEmpty()
            val albumKeys=filtered.mapTo(hashSetOf()){it.key}
            var contradictsAlbums=false
            val evidence=linkedMapOf<String,Any?>(
                "expected" to scan.expected,"positions" to scan.positions,"received" to scan.received,
                "unique" to scan.unique,"gap" to missing,"stop_reason" to scan.reason.name,
                "deleted" to base.lists.count{it.deleted},
                "excluded_unfollowed" to base.lists.count{!it.deleted&&personal&&it.owner!=owner&&it.following==false},
                "empty" to base.lists.count{it.count==0},
                "original_reference" to base.lists.count{it.originalOwner!=null&&it.originalId!=null},
                "playlists" to base.lists.count{it.kind==PlaylistKind.PLAYLIST},
                "albums" to base.lists.count{it.kind==PlaylistKind.ALBUM},
                "unknown" to base.lists.count{it.kind==PlaylistKind.UNKNOWN},
                "album_filter_count" to albums?.count,"album_filter_complete" to albums?.complete,
                "album_filter_new" to filtered.count{it.key !in keys},
                "tail_status" to "NOT_REQUESTED")
            // Diagnostic-only: one offset read and at most two returned cursor continuations.
            // Never guess an ID, retry a failed read, or exceed the ordinary request safety gate.
            if(probe&&personal&&scan.reason==CatalogStopReason.EARLY_END&&missing in 1..NativeProtocol.LIMIT&&scan.positions in 1..1_000_000) {
                val seenCursors=hashSetOf<String>()
                val observed=linkedMapOf<String,NativePlaylist>()
                var offset=scan.positions
                var cursor: String?=null
                var pages=0
                var requests=0
                var received=0
                var firstEntries=0
                var firstNew=0
                var expected=scan.expected
                var countChanged=false
                var endReason="PAGE_LIMIT"
                var knownOnlyPages=0
                while(requests<3) {
                    guard()
                    requests++
                    val tail=try {fetch(offset,cursor).also{guard()}}
                    catch(e: MusicFailure){
                        if(e.code !in setOf(MusicError.METHOD,MusicError.DENIED,MusicError.RESPONSE,MusicError.INCOMPLETE,
                            MusicError.NETWORK,MusicError.TIMEOUT,MusicError.HTTP,MusicError.TLS,MusicError.TOO_LARGE))throw e
                        evidence["tail_status"]=e.code.name
                        endReason=e.code.name
                        break
                    }
                    pages++
                    if(pages==1){
                        firstEntries=tail.lists.size
                        firstNew=tail.lists.distinctBy{it.key}.count{it.key !in keys}
                    }
                    received+=tail.lists.size
                    expected=tail.count
                    countChanged=countChanged||tail.count!=scan.expected
                    contradictsAlbums=contradictsAlbums||tail.count!=scan.expected||tail.lists.any{
                        !it.deleted&&(!personal||it.owner==owner||it.following!=false)&&
                            (it.kind!=PlaylistKind.PLAYLIST||it.typeConflict)&&it.key !in albumKeys
                    }
                    val newKeys=tail.lists.count{it.key !in keys&&it.key !in observed}
                    knownOnlyPages=if(newKeys==0)knownOnlyPages+1 else 0
                    tail.lists.forEach{item->observed[item.key]=observed[item.key]?.reconciled(item)?:item}
                    evidence["tail_status"]="RECEIVED"
                    if(countChanged){endReason="COUNT_CHANGED";break}
                    val next=tail.nextFrom
                    if(next==null){cursor=null;endReason="CURSOR_END";break}
                    cursor=next
                    if(!seenCursors.add(next)){endReason="REPEATED_CURSOR";break}
                    if(knownOnlyPages>=2){endReason="KNOWN_ONLY";break}
                    // start_from is authoritative; offset is only a bounded diagnostic position.
                    offset=(offset+tail.lists.size).coerceAtMost(1_000_000)
                }
                val fresh=observed.values.filter{it.key !in keys}
                evidence["tail_pages"]=pages
                evidence["tail_requests"]=requests
                evidence["tail_stop_reason"]=endReason
                evidence["tail_first_entries"]=firstEntries
                evidence["tail_first_new"]=firstNew
                evidence["tail_expected"]=expected
                evidence["tail_count_changed"]=countChanged
                evidence["tail_entries"]=received
                evidence["tail_unique"]=observed.size
                evidence["tail_known"]=observed.size-fresh.size
                evidence["tail_new"]=fresh.size
                evidence["tail_new_deleted"]=fresh.count{it.deleted}
                evidence["tail_new_unfollowed"]=fresh.count{it.following==false}
                evidence["tail_new_empty"]=fresh.count{it.count==0}
                evidence["tail_new_playlists"]=fresh.count{it.kind==PlaylistKind.PLAYLIST}
                evidence["tail_new_albums"]=fresh.count{it.kind==PlaylistKind.ALBUM}
                evidence["tail_new_unknown"]=fresh.count{it.kind==PlaylistKind.UNKNOWN}
                evidence["tail_new_original_reference"]=fresh.count{it.originalOwner!=null&&it.originalId!=null}
                evidence["tail_has_cursor"]=cursor!=null
                evidence["tail_contradicts_albums"]=contradictsAlbums
            }
            guard()
            return CatalogGapAudit(evidence.toMap(),contradictsAlbums)
        }
    }
}
