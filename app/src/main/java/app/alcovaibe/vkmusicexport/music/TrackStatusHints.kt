package app.alcovaibe.vkmusicexport.music

import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow

/** Exact VK identities in one login session. Missing URLs in list responses are not access verdicts. */
internal class TrackStatusHints {
    data class Key(val session: String,val id: String)
    private val mutable=MutableStateFlow<Map<Key,Boolean>>(emptyMap())
    val state=mutable.asStateFlow()
    @Synchronized fun record(session: String,id: String,unavailable: Boolean) {
        val key=Key(session,id)
        if((mutable.value[key]==true)==unavailable)return
        val next=LinkedHashMap(mutable.value)
        next.remove(key)
        if(unavailable)next[key]=true
        while(next.size>40_000)next.remove(next.keys.first())
        mutable.value=next
    }
    fun unavailable(session: String?,id: String)=session!=null&&mutable.value[Key(session,id)]==true
}
internal object MusicTrackStatus { val hints=TrackStatusHints() }

/** A local physical file can serve the same VK recording in any collection or account. */
internal object CollectionSavedTracks {
    fun index(files: List<SavedLibraryEntry>): Map<String,PublishedAudio> {
        val best=hashMapOf<String,SavedLibraryEntry>()
        for(entry in files) {
            if(!entry.playable)continue
            val old=best[entry.file.track.id]
            if(old==null||entry.present&&!old.present||entry.present==old.present&&entry.downloadedOrder>old.downloadedOrder)
                best[entry.file.track.id]=entry
        }
        return best.mapValues{it.value.file}
    }
    fun matching(track: NativeTrack,files: Map<String,PublishedAudio>): PublishedAudio? = files[track.id]?.takeIf {
        AudioCompleteness.matchesCatalogue(it.durationMs,track.duration,it.track.duration)
    }
}
