package app.alcovaibe.vkmusicexport.music

import android.content.Context
import android.database.Cursor
import android.database.sqlite.SQLiteDatabase
import android.database.sqlite.SQLiteOpenHelper
import android.util.AtomicFile
import android.util.JsonReader
import android.util.JsonToken
import android.util.MalformedJsonException
import java.io.EOFException
import java.io.FilterInputStream
import java.io.InputStream
import java.io.InputStreamReader
import java.nio.charset.CharacterCodingException
import java.nio.charset.CodingErrorAction
import java.io.File
import java.util.UUID

internal data class DuplicateCacheLease(val owner: Long,val generation: String)

/** Separate derived-data DB: clearing receipts cannot delete the export library.
 * Callers serialize access; every durable change is an atomic transaction.
 */
internal class DuplicateReceiptStore(context: Context): SQLiteOpenHelper(context,
    File(context.noBackupFilesDir,"duplicate-scan.db").path,null,1) {
    private val directory=File(context.noBackupFilesDir,"duplicate-scan")
    private val legacy=AtomicFile(File(directory,"checks.json"))
    private var initialized=false
    private data class Header(val owner: Long,val generation: String,val snapshot: String,val created: Long,
        val size: Int,val sequence: Long,val legacyKeys: Boolean) {
        val lease get()=DuplicateCacheLease(owner,generation)
    }
    private data class Receipt(val key: String,val codec: String,val sha256: String)
    private data class Legacy(val owner: Long,val snapshot: String,val created: Long,val rows: List<Receipt>)
    init{setWriteAheadLoggingEnabled(true)}
    override fun onConfigure(db: SQLiteDatabase){db.execSQL("PRAGMA synchronous=FULL")}
    override fun onCreate(db: SQLiteDatabase) {
        db.execSQL("CREATE TABLE duplicate_state(singleton INTEGER PRIMARY KEY CHECK(singleton=1),owner INTEGER NOT NULL,generation TEXT NOT NULL,snapshot TEXT NOT NULL,created INTEGER NOT NULL,receipt_count INTEGER NOT NULL,next_ordinal INTEGER NOT NULL,legacy_keys INTEGER NOT NULL)")
        db.execSQL("CREATE TABLE duplicate_receipts(owner INTEGER NOT NULL,track_key TEXT NOT NULL,ordinal INTEGER NOT NULL,codec TEXT NOT NULL,sha256 TEXT NOT NULL,signature_version INTEGER NOT NULL,PRIMARY KEY(owner,track_key)) WITHOUT ROWID")
        db.execSQL("CREATE UNIQUE INDEX duplicate_receipt_order ON duplicate_receipts(owner,ordinal)")
        db.execSQL("CREATE TABLE duplicate_import(singleton INTEGER PRIMARY KEY CHECK(singleton=1),status TEXT NOT NULL)")
    }
    override fun onUpgrade(db: SQLiteDatabase,oldVersion: Int,newVersion: Int){error("Unsupported receipt schema")}
    private inline fun <T> atomic(block:(SQLiteDatabase)->T): T {
        val db=writableDatabase;db.beginTransaction();var failure: Throwable?=null
        try{val result=block(db);db.setTransactionSuccessful();return result}
        catch(e: Throwable){failure=e;throw e}
        finally{try{db.endTransaction()}catch(cleanup: Throwable){if(failure!=null)failure.addSuppressed(cleanup)else throw cleanup}}
    }
    private fun header(db: SQLiteDatabase): Header?=db.rawQuery(
        "SELECT owner,generation,snapshot,created,receipt_count,next_ordinal,legacy_keys FROM duplicate_state WHERE singleton=1",null).use{c->
        if(!c.moveToFirst())null else header(c)
    }
    private fun header(c: Cursor)=Header(c.getLong(0),c.getString(1),c.getString(2),c.getLong(3),c.getInt(4),c.getLong(5),c.getInt(6)==1).also {
            musicCheck(it.owner>0&&UUID_PATTERN.matches(it.generation)&&DuplicateReceiptKeys.hex.matches(it.snapshot)&&
                it.created>=0&&it.size in 0..DuplicateReceiptKeys.MAX_CHECKS&&it.sequence>=it.size&&c.getInt(6) in 0..1,MusicError.STORAGE)
    }
    private fun writeHeader(db: SQLiteDatabase,h: Header) {
        db.execSQL("INSERT OR REPLACE INTO duplicate_state(singleton,owner,generation,snapshot,created,receipt_count,next_ordinal,legacy_keys) VALUES(1,?,?,?,?,?,?,?)",
            arrayOf<Any>(h.owner,h.generation,h.snapshot,h.created,h.size,h.sequence,if(h.legacyKeys)1 else 0))
    }
    private fun importStatus(db: SQLiteDatabase)=db.rawQuery("SELECT status FROM duplicate_import WHERE singleton=1",null).use{if(it.moveToFirst())it.getString(0)else null}
    private fun parseLegacy(input: InputStream): Legacy?=try {
        // Bound bytes, not a decoded String/tree. IO errors still abort the
        // transaction for retry; malformed/oversized archives remain untouched.
        val bounded=object: FilterInputStream(input) {
            private var bytes=0L
            private fun counted(n: Int): Int {if(n>0){bytes+=n;require(bytes<=MAX_JSON)};return n}
            override fun read(): Int=super.read().also{if(it>=0)counted(1)}
            override fun read(buffer: ByteArray,offset: Int,length: Int)=counted(input.read(buffer,offset,length))
        }
        val decoder=Charsets.UTF_8.newDecoder().onMalformedInput(CodingErrorAction.REPORT)
            .onUnmappableCharacter(CodingErrorAction.REPORT)
        JsonReader(InputStreamReader(bounded,decoder)).use { reader ->
            var schema: Int?=null;var owner: Long?=null;var snapshot: String?=null;var created: Long?=null
            var rows: List<Receipt>?=null
            reader.beginObject()
            while(reader.hasNext())when(reader.nextName()) {
                "schema"->schema=reader.nextString().toInt()
                "owner"->owner=reader.nextString().toLong()
                "snapshot"->snapshot=reader.nextString()
                "created"->created=reader.nextString().toLong()
                "checks"->{
                    val checks=LinkedHashMap<String,Receipt>()
                    reader.beginObject()
                    while(reader.hasNext()) {
                        val key=reader.nextName()
                        var codec: String?=null;var sha: String?=null
                        reader.beginObject()
                        while(reader.hasNext())when(reader.nextName()) {
                            "codec"->codec=reader.nextString()
                            "sha256"->sha=reader.nextString()
                            else->reader.skipValue()
                        }
                        reader.endObject()
                        require(DuplicateReceiptKeys.hex.matches(key)&&codec in setOf("mp3","m4a")&&
                            sha!=null&&DuplicateReceiptKeys.hex.matches(sha))
                        checks[key]=Receipt(key,codec!!,sha!!)
                        require(checks.size<=DuplicateReceiptKeys.MAX_CHECKS)
                    }
                    reader.endObject();rows=checks.values.toList()
                }
                else->reader.skipValue()
            }
            reader.endObject()
            require(reader.peek()==JsonToken.END_DOCUMENT&&schema==2&&owner!=null&&owner!!>0&&created!=null&&created!!>=0&&
                snapshot!=null&&DuplicateReceiptKeys.hex.matches(snapshot!!)&&rows!=null)
            Legacy(owner!!,snapshot!!,created!!,rows!!)
        }
    }catch(_: MalformedJsonException){null}
     catch(_: EOFException){null}
     catch(_: CharacterCodingException){null}
     catch(_: IllegalArgumentException){null}
     catch(_: IllegalStateException){null}
    private fun ensureImported(db: SQLiteDatabase,now: Long) {
        if(importStatus(db)!=null)return
        var status="absent"
        if(legacy.baseFile.exists()||File(legacy.baseFile.path+".bak").exists()) {
            val old=legacy.openRead().use(::parseLegacy)
            status=when{old==null->"invalid";!DuplicateReceiptKeys.fresh(old.created,now)->"expired";else->"imported"}
            if(old!=null&&status=="imported") {
                old.rows.forEachIndexed{i,row->insert(db,old.owner,row.key,i.toLong(),DuplicateSignature(row.codec,row.sha256))}
                writeHeader(db,Header(old.owner,UUID.randomUUID().toString(),old.snapshot,old.created,old.rows.size,old.rows.size.toLong(),true))
            }
        }
        db.execSQL("INSERT INTO duplicate_import(singleton,status) VALUES(1,?)",arrayOf(status))
    }
    /** Commit precedes deletion. An interruption leaves an ignored old copy, never a partial import. */
    private fun initialize(now: Long) {
        if(!initialized) {
            atomic{db->ensureImported(db,now)}
            val status=importStatus(readableDatabase)
            if(status=="imported"||status=="expired"){legacy.delete();directory.delete()}
            initialized=true
        }
    }
    private inline fun <T> ready(now: Long,block:(SQLiteDatabase)->T): T {
        initialize(now);return atomic(block)
    }
    fun count(now: Long,lease: DuplicateCacheLease?): Int {
        initialize(now)
        val h=header(readableDatabase)
        return if(h!=null&&DuplicateReceiptKeys.fresh(h.created,now)&&(lease==null||h.lease==lease))h.size else 0
    }
    fun begin(owner: Long,tracks: List<NativeTrack>,now: Long): DuplicateCacheLease {
        musicCheck(owner>0&&now>=0,MusicError.STORAGE)
        val fingerprint=DuplicateReceiptKeys.snapshot(tracks)
        val result=ready(now){db->
            val old=header(db)
            if(old==null||old.owner!=owner||!DuplicateReceiptKeys.fresh(old.created,now)) {
                db.delete("duplicate_receipts",null,null)
                Header(owner,UUID.randomUUID().toString(),fingerprint,now,0,0,false).also{writeHeader(db,it)}.lease
            }else if(old.snapshot!=fingerprint||old.legacyKeys) {
                val keys=db.rawQuery("SELECT track_key FROM duplicate_receipts WHERE owner=?",arrayOf(owner.toString())).use{c->buildSet{while(c.moveToNext())add(c.getString(0))}}
                val allowed=HashSet<String>()
                for(track in tracks) {
                    val key=DuplicateReceiptKeys.key(track);allowed.add(key)
                    if(old.legacyKeys&&track.album!=null) {
                        val previous=DuplicateReceiptKeys.legacy(track)
                        if(previous!=key&&previous in keys) {
                            db.execSQL("UPDATE OR IGNORE duplicate_receipts SET track_key=? WHERE owner=? AND track_key=?",arrayOf<Any>(key,owner,previous))
                            db.delete("duplicate_receipts","owner=? AND track_key=?",arrayOf(owner.toString(),previous))
                        }
                    }
                }
                val remaining=db.rawQuery("SELECT track_key FROM duplicate_receipts WHERE owner=?",arrayOf(owner.toString())).use{c->buildList{while(c.moveToNext())add(c.getString(0))}}
                for(key in remaining)if(key !in allowed)db.delete("duplicate_receipts","owner=? AND track_key=?",arrayOf(owner.toString(),key))
                old.copy(generation=UUID.randomUUID().toString(),snapshot=fingerprint,size=remaining.count{it in allowed},legacyKeys=false).also{writeHeader(db,it)}.lease
            }else old.lease
        }
        directory.listFiles().orEmpty().filter{it.extension in setOf("mp3","m4a")}.forEach{it.delete()}
        directory.delete()
        return result
    }
    /** One SELECT has a consistent SQLite read snapshot of both generation and receipt.
     * No writer transaction is needed for a cache hit/miss, including across DB connections.
     */
    fun get(lease: DuplicateCacheLease,key: String,now: Long): DuplicateSignature? {
        initialize(now)
        var damaged=false
        val found=readableDatabase.rawQuery("SELECT s.owner,s.generation,s.snapshot,s.created,s.receipt_count,s.next_ordinal,s.legacy_keys,r.codec,r.sha256,r.signature_version FROM duplicate_state s LEFT JOIN duplicate_receipts r ON r.owner=s.owner AND r.track_key=? WHERE s.singleton=1 AND s.owner=? AND s.generation=?",
            arrayOf(key,lease.owner.toString(),lease.generation)).use{c->
            if(!c.moveToFirst())null else {
                val h=header(c)
                if(!DuplicateReceiptKeys.fresh(h.created,now)||c.isNull(7))null else signature(c,7).also{damaged=it==null}
            }
        }
        return if(damaged)readAndPrune(lease,key,now)else found
    }
    private fun signature(c: Cursor,offset: Int): DuplicateSignature? {
        val codec=c.getString(offset);val sha=c.getString(offset+1)
        return if(codec in setOf("mp3","m4a")&&DuplicateReceiptKeys.hex.matches(sha)&&c.getInt(offset+2)==2)DuplicateSignature(codec,sha)else null
    }
    /** Recheck under the write transaction so a repaired/replaced row is never deleted. */
    private fun readAndPrune(lease: DuplicateCacheLease,key: String,now: Long): DuplicateSignature?=ready(now){db->
        val h=header(db)
        if(h==null||h.lease!=lease||!DuplicateReceiptKeys.fresh(h.created,now))return@ready null
        val result=db.rawQuery("SELECT codec,sha256,signature_version FROM duplicate_receipts WHERE owner=? AND track_key=?",arrayOf(lease.owner.toString(),key)).use{c->
            if(!c.moveToFirst())return@ready null else {
                signature(c,0)
            }
        }
        if(result==null) {
            db.delete("duplicate_receipts","owner=? AND track_key=?",arrayOf(lease.owner.toString(),key))
            db.execSQL("UPDATE duplicate_state SET receipt_count=? WHERE singleton=1",arrayOf(maxOf(0,h.size-1)))
        }
        result
    }
    private fun insert(db: SQLiteDatabase,owner: Long,key: String,ordinal: Long,signature: DuplicateSignature) {
        db.execSQL("INSERT INTO duplicate_receipts(owner,track_key,ordinal,codec,sha256,signature_version) VALUES(?,?,?,?,?,2)",
            arrayOf<Any>(owner,key,ordinal,signature.codec,signature.sha256))
    }
    fun save(lease: DuplicateCacheLease,key: String,signature: DuplicateSignature,now: Long)=ready(now){db->
        val h=header(db)?:throw MusicFailure(MusicError.STORAGE)
        musicCheck(h.lease==lease&&DuplicateReceiptKeys.fresh(h.created,now),MusicError.STORAGE)
        val updated=db.compileStatement("UPDATE duplicate_receipts SET codec=?,sha256=?,signature_version=2 WHERE owner=? AND track_key=?").use{
            it.bindString(1,signature.codec);it.bindString(2,signature.sha256);it.bindLong(3,lease.owner);it.bindString(4,key);it.executeUpdateDelete()
        }
        if(updated==0) {
            musicCheck(h.sequence<Long.MAX_VALUE,MusicError.STORAGE)
            insert(db,h.owner,key,h.sequence,signature)
            val size=h.size+1
            if(size>DuplicateReceiptKeys.MAX_CHECKS)db.execSQL("DELETE FROM duplicate_receipts WHERE owner=? AND ordinal=(SELECT MIN(ordinal) FROM duplicate_receipts WHERE owner=?)",arrayOf<Any>(h.owner,h.owner))
            db.execSQL("UPDATE duplicate_state SET receipt_count=?,next_ordinal=? WHERE singleton=1",arrayOf<Any>(minOf(size,DuplicateReceiptKeys.MAX_CHECKS),h.sequence+1))
        }
    }
    fun clear() {
        atomic{db->db.delete("duplicate_receipts",null,null);db.delete("duplicate_state",null,null)
            db.execSQL("INSERT OR REPLACE INTO duplicate_import(singleton,status) VALUES(1,'absent')")}
        initialized=true;directory.deleteRecursively()
    }
    private companion object {
        const val MAX_JSON=8*1024*1024
        val UUID_PATTERN=Regex("[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}")
    }
}
