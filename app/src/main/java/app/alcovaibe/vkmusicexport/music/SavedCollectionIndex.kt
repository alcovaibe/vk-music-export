package app.alcovaibe.vkmusicexport.music

/** Local source membership, not a VK catalogue. No remote access or current-login requirement. */
internal enum class SavedCategory(val title: String) {
    MUSIC("Моя музыка"),ALBUMS("Альбомы"),PLAYLISTS("Плейлисты")
}
internal data class SavedCollection(val id: String,val title: String,val kind: SavedCategory,
    val rows: List<PublishedAudio>,val expected: Int?) {
    fun entries(physical: Map<String,SavedLibraryEntry>): List<SavedLibraryEntry> = rows.map { row ->
        val hint=physical[row.uri]
        SavedLibraryEntry(row,hint?.availability?:SavedAvailability.UNKNOWN,hint?.downloadedOrder?:0L)
    }
}
internal data class SavedCollectionIndex(val groups: List<SavedCollection>,val myUris: Set<String>) {
    companion object {
        fun read(store: AudioExportStore): SavedCollectionIndex {
            val snapshots=LocalCatalogSnapshots(store)
            return build(store.savedFiles(),snapshots::savedDescriptor)
        }
        fun build(rows: List<PublishedAudio>,descriptor:(Long,String)->LocalCatalogSnapshot?): SavedCollectionIndex {
            val groups=mutableListOf<SavedCollection>()
            val groupedKeys=hashSetOf<String>()
            for((source,members) in rows.filter{it.source!=null}.groupBy{it.source!!}) {
                val snapshot=if(source.kind=="catalog"&&source.account>0)
                    try{descriptor(source.account,source.id)}catch(e: MusicFailure){
                        if(e.code!=MusicError.STORAGE)throw e
                        null
                    }
                    else null
                val album=if(source.kind=="library_album")
                    members.firstNotNullOfOrNull{it.track.album?.takeIf{album->album.id==source.id}} else null
                val kind=when {
                    snapshot?.kind==PlaylistKind.ALBUM||album!=null->SavedCategory.ALBUMS
                    snapshot?.kind==PlaylistKind.PLAYLIST->SavedCategory.PLAYLISTS
                    else->null
                }?:continue
                val byKey=members.associateBy{it.taskKey}
                val order=snapshot?.order.orEmpty().distinct()
                val known=order.toHashSet()
                val ordered=order.mapNotNull{byKey[it]}+members.filter{it.taskKey !in known}
                groups.add(SavedCollection(source.key,snapshot?.title?:album!!.title,kind,ordered,snapshot?.count))
                groupedKeys.addAll(members.map{it.taskKey})
            }
            // Unclassified, legacy, recovered and friend files remain accessible.
            val my=rows.filter{it.taskKey !in groupedKeys}.mapTo(hashSetOf()){it.uri}
            return SavedCollectionIndex(groups,my)
        }
    }
}
internal fun savedCollectionPlayback(rows: List<SavedLibraryEntry>,title: String): List<PlaybackEntry> =
    rows.filter{it.playable}.map{PlaybackEntry(it.file.track,title,saved=it.file)}
