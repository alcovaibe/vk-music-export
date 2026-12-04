package app.alcovaibe.vkmusicexport.music

/** Diagnostic-only evidence. Never persist or report identities, cursors, titles, keys or raw payloads. */
internal class CatalogGapAudit(val fields: Map<String,Any?>,val contradictsAlbums: Boolean=false) {
    companion object {
        suspend fun inspect(base: NativeCatalog,albums: NativeCatalog?,owner: Long,personal: Boolean,probe: Boolean,
            guard: suspend()->Unit,fetch: suspend(Int)->NativeCatalog): CatalogGapAudit? {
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
            // One ordinary offset read only, in a foreground personal scan. Do not retry,
            // enumerate guessed IDs, or promote diagnostic responses to authoritative data.
            if(probe&&personal&&scan.reason==CatalogStopReason.EARLY_END&&missing in 1..NativeProtocol.LIMIT&&scan.positions in 1..1_000_000) {
                guard()
                val tail=try {fetch(scan.positions).also{guard()}}
                catch(e: MusicFailure){
                    if(e.code !in setOf(MusicError.METHOD,MusicError.DENIED,MusicError.RESPONSE,MusicError.INCOMPLETE,
                        MusicError.NETWORK,MusicError.TIMEOUT,MusicError.HTTP,MusicError.TLS,MusicError.TOO_LARGE))throw e
                    evidence["tail_status"]=e.code.name
                    null
                }
                if(tail!=null){
                    val fresh=tail.lists.distinctBy{it.key}.filter{it.key !in keys}
                    evidence["tail_status"]="RECEIVED"
                    evidence["tail_expected"]=tail.count
                    evidence["tail_count_changed"]=tail.count!=scan.expected
                    evidence["tail_entries"]=tail.lists.size
                    evidence["tail_new"]=fresh.size
                    evidence["tail_new_deleted"]=fresh.count{it.deleted}
                    evidence["tail_new_unfollowed"]=fresh.count{it.following==false}
                    evidence["tail_new_empty"]=fresh.count{it.count==0}
                    evidence["tail_new_playlists"]=fresh.count{it.kind==PlaylistKind.PLAYLIST}
                    evidence["tail_new_albums"]=fresh.count{it.kind==PlaylistKind.ALBUM}
                    evidence["tail_new_unknown"]=fresh.count{it.kind==PlaylistKind.UNKNOWN}
                    evidence["tail_has_cursor"]=tail.nextFrom!=null
                    contradictsAlbums=tail.count!=scan.expected||tail.lists.any{
                        !it.deleted&&it.following!=false&&it.kind!=PlaylistKind.PLAYLIST&&it.key !in albumKeys
                    }
                    evidence["tail_contradicts_albums"]=contradictsAlbums
                }
            }
            guard()
            return CatalogGapAudit(evidence.toMap(),contradictsAlbums)
        }
    }
}
