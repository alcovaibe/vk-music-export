package app.alcovaibe.vkmusicexport.music

import android.content.Context
import android.os.SystemClock
import android.provider.Settings
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.serialization.Serializable
import kotlinx.serialization.encodeToString
import kotlinx.serialization.json.Json
import okhttp3.*
import okio.Buffer
import okio.ForwardingSource
import okio.buffer
import java.io.IOException
import java.time.ZonedDateTime
import java.time.format.DateTimeFormatter

@Serializable internal data class AccountSafetyState(val reason: MusicError? = null, val resumeAfter: Long = 0,
    val storageOk: Boolean = true, val remainingMs: Long = 0, val savedElapsed: Long = 0,
    val boot: String = "", val requests: List<Long> = emptyList())
internal class SafetyBlocked(val reason: MusicError): IOException("VK_SAFETY_BLOCKED")
internal fun MusicError.requiresSafetyStop() = this in setOf(MusicError.RATE_LIMIT, MusicError.CAPTCHA,
    MusicError.VALIDATION, MusicError.AUTH_UNCERTAIN, MusicError.SAFETY_STORAGE)

internal fun retryDelay(raw: String?, wall: Long, fallback: Long,serverDate: String?=null): Long {
    val seconds=raw?.trim()?.toLongOrNull()?.takeIf{it>=0}
    if(seconds!=null)return seconds.coerceAtMost(Long.MAX_VALUE/1000)*1000
    val reference=runCatching{ZonedDateTime.parse(serverDate.orEmpty(),DateTimeFormatter.RFC_1123_DATE_TIME).toInstant().toEpochMilli()}.getOrDefault(wall)
    return runCatching {
        Math.subtractExact(ZonedDateTime.parse(raw.orEmpty(),DateTimeFormatter.RFC_1123_DATE_TIME).toInstant().toEpochMilli(),reference)
            .coerceAtLeast(0)
    }.getOrDefault(fallback)
}
private fun deadline(now: Long,delay: Long)=now.coerceAtLeast(0)+delay.coerceAtMost(Long.MAX_VALUE-now.coerceAtLeast(0))

/** Conservative local policy. Wall-clock changes cannot shorten a cooldown in this boot. */
internal class SafetyPolicy(private val now: () -> Long, initial: AccountSafetyState = AccountSafetyState(),
    private val elapsed: () -> Long = now, private val boot: String = "test",
    private val persist: (AccountSafetyState) -> Unit = {}) {
    private val mutable = MutableStateFlow(initial)
    val state = mutable.asStateFlow()
    private val requests = ArrayDeque<Long>()
    private val calls=mutableSetOf<Call>()
    private var resumeElapsed=0L
    private var generation=0L
    private var lastReason=initial.reason?:MusicError.AUTH_UNCERTAIN
    init {
        val mono=elapsed()
        val sameBoot=initial.boot==boot&&mono>=initial.savedElapsed
        val remaining=if(initial.remainingMs>0) {
            if(sameBoot)(initial.remainingMs-(mono-initial.savedElapsed)).coerceAtLeast(0)else initial.remainingMs
        }else if(initial.reason==MusicError.RATE_LIMIT)(initial.resumeAfter-now()).coerceAtLeast(900_000)else 0
        resumeElapsed=deadline(mono,remaining)
        // After reboot all saved admissions are conservatively treated as recent.
        requests.addAll(if(sameBoot)initial.requests else initial.requests.map{mono})
    }
    private fun snapshot(value: AccountSafetyState)=value.copy(remainingMs=(resumeElapsed-elapsed()).coerceAtLeast(0),
        savedElapsed=elapsed(),boot=boot,requests=requests.toList())
    private fun save(value: AccountSafetyState): Boolean {
        val next=snapshot(value).copy(storageOk=true)
        return try{persist(next);mutable.value=next;true}catch(_: Exception){
            mutable.value=next.copy(reason=next.reason?:MusicError.SAFETY_STORAGE,storageOk=false)
            generation++;lastReason=mutable.value.reason?:MusicError.SAFETY_STORAGE
            calls.toList().forEach{it.cancel()};false
        }
    }
    @Synchronized fun admit(countApi: Boolean) {
        check()
        if(!countApi)return
        val time=elapsed()
        while(requests.isNotEmpty()&&time>=requests.first()&&time-requests.first()>=600_000)requests.removeFirst()
        if(requests.size>=300) {stop(MusicError.RATE_LIMIT);throw SafetyBlocked(MusicError.RATE_LIMIT)}
        requests.addLast(time)
        if(!save(mutable.value))throw SafetyBlocked(MusicError.SAFETY_STORAGE)
    }
    @Synchronized fun check(){mutable.value.reason?.let{throw SafetyBlocked(it)}}
    @Synchronized fun lease(): Long {check();return generation}
    @Synchronized fun check(lease: Long) {
        if(lease!=generation)throw SafetyBlocked(mutable.value.reason?:lastReason)
        check()
    }
    @Synchronized fun register(call: Call,api: Boolean): Long {admit(api);calls.add(call);return generation}
    @Synchronized fun release(call: Call){calls.remove(call)}
    @Synchronized fun stop(reason: MusicError,retryAfter: String?=null,initiator: Call?=null,serverDate: String?=null) {
        if(!reason.requiresSafetyStop())return
        generation++;lastReason=reason
        val old=mutable.value
        val retained=old.reason in setOf(MusicError.CAPTCHA,MusicError.VALIDATION,MusicError.AUTH_UNCERTAIN,MusicError.SAFETY_STORAGE)
        if(reason==MusicError.RATE_LIMIT)resumeElapsed=maxOf(resumeElapsed,
            deadline(elapsed(),maxOf(900_000,retryDelay(retryAfter,now(),900_000,serverDate))))
        val until=if(resumeElapsed>elapsed())deadline(now(),resumeElapsed-elapsed())else 0
        val next=if(retained)old.copy(resumeAfter=until)else AccountSafetyState(reason,until)
        mutable.value=next.copy(storageOk=old.storageOk)
        calls.toList().filter{it!==initiator}.forEach{it.cancel()}
        save(mutable.value)
    }
    /** Never probe automatically or discard the rolling budget on acknowledgement. */
    @Synchronized fun canAcknowledge()=elapsed()>=resumeElapsed
    @Synchronized fun acknowledge(): Boolean {
        if(!canAcknowledge())return false
        return save(AccountSafetyState())
    }
}

/** Resource backoff is independent of the persistent account gate. No API credentials are stored. */
@Serializable internal data class ResourcePause(val remaining: Long,val savedElapsed: Long,val boot: String)
internal class ResourceCooldown(private val wall: ()->Long=System::currentTimeMillis,
    private val elapsed: ()->Long={System.nanoTime()/1_000_000}) {
    private val deadlines=mutableMapOf<String,Long>()
    private val calls=mutableMapOf<Call,String>()
    private val generations=mutableMapOf<String,Long>()
    private var persist: (Map<String,ResourcePause>)->Unit={}
    private var boot=""
    @Volatile var storageOk=true;private set
    @Synchronized fun initialize(context: Context,name: String="resource_safety") {
        val prefs=context.getSharedPreferences(name,Context.MODE_PRIVATE)
        boot=runCatching{Settings.Global.getInt(context.contentResolver,Settings.Global.BOOT_COUNT).toString()}.getOrElse{java.util.UUID.randomUUID().toString()}
        val loaded=runCatching{Json.decodeFromString<Map<String,ResourcePause>>(prefs.getString("state","{}")!!).also{rows->
            require(rows.size<=1000&&rows.all{it.key.length in 1..253&&it.value.remaining>=0&&it.value.savedElapsed>=0})
        }}
        storageOk=loaded.isSuccess
        val saved=loaded.getOrDefault(emptyMap())
        val mono=elapsed()
        for((host,row)in saved) {
            val remaining=if(row.boot==boot&&mono>=row.savedElapsed)(row.remaining-(mono-row.savedElapsed)).coerceAtLeast(0)else row.remaining
            if(remaining>0)deadlines[host]=deadline(mono,remaining)
        }
        persist={rows->kotlin.check(prefs.edit().putString("state",Json.encodeToString(rows)).commit())}
    }
    private fun save() {
        val mono=elapsed()
        val values=deadlines.filterValues{it>mono}.mapValues{ResourcePause(it.value-mono,mono,boot)}
        storageOk=try{persist(values);true}catch(_: Exception){false}
    }
    @Synchronized fun retryPersistence(): Boolean {save();return storageOk}
    @Synchronized fun register(host: String,call: Call): Long {check(host);calls[call]=host;return generations[host]?:0}
    @Synchronized fun release(call: Call){calls.remove(call)}
    @Synchronized fun check(host: String,lease: Long?=null) {
        if(lease!=null&&lease!=(generations[host]?:0L))throw SafetyBlocked(MusicError.RATE_LIMIT)
        val until=deadlines[host]?:return
        if(elapsed()<until)throw SafetyBlocked(MusicError.RATE_LIMIT)
        deadlines.remove(host)
    }
    @Synchronized fun stop(host: String,retryAfter: String?,initiator: Call?=null,serverDate: String?=null) {
        generations[host]=(generations[host]?:0L)+1
        deadlines[host]=maxOf(deadlines[host]?:0,deadline(elapsed(),retryDelay(retryAfter,wall(),60_000,serverDate)))
        calls.filter{it.value==host&&it.key!==initiator}.keys.toList().forEach{it.cancel()}
        save()
    }
}

internal class SafetyInterceptor(val policy: SafetyPolicy?,private val resources: ResourceCooldown): Interceptor {
    override fun intercept(chain: Interceptor.Chain): Response {
    val call=chain.call();val request=chain.request();val host=request.url.host
    val api=host in setOf("api.vk.com","login.vk.com","login.vk.ru","id.vk.com","id.vk.ru","vk.com","vk.ru")
    val epoch=policy?.register(call,api)
    var resourceEpoch: Long?=null
    fun check(){if(epoch!=null)policy?.check(epoch);if(!api)resources.check(host,resourceEpoch)}
    try {
        if(!api)resourceEpoch=resources.register(host,call)
        val response=chain.proceed(request)
        if(response.code==429) {
            if(api)policy?.stop(MusicError.RATE_LIMIT,response.header("Retry-After"),call,response.header("Date"))
            else resources.stop(host,response.header("Retry-After"),call,response.header("Date"))
            policy?.release(call);resources.release(call)
            return response
        }else {
            try{check()}catch(e: IOException){response.close();throw e}
            val body=response.body
            return if(body==null){policy?.release(call);resources.release(call);response}else response.newBuilder().body(object: ResponseBody(){
                private val guarded=object: ForwardingSource(body.source()) {
                    override fun read(sink: Buffer,byteCount: Long): Long {
                        check()
                        return try{super.read(sink,byteCount)}catch(e: IOException){check();throw e}
                    }
                    override fun close(){try{super.close()}finally{policy?.release(call);resources.release(call)}}
                }.buffer()
                override fun contentType()=body.contentType()
                override fun contentLength()=body.contentLength()
                override fun source()=guarded
            }).build()
        }
    }catch(e: IOException){policy?.release(call);resources.release(call);check();throw e}
     catch(e: Exception){policy?.release(call);resources.release(call);throw e}
    }
}
internal fun SafetyPolicy.uncertainAuth(issue: DeviceAuthIssue) {
    if(issue in setOf(DeviceAuthIssue.HTTP,DeviceAuthIssue.RESPONSE,DeviceAuthIssue.TOKEN_EXCHANGE,DeviceAuthIssue.PARTIAL))stop(MusicError.AUTH_UNCERTAIN)
}
internal fun OkHttpClient.safetyPolicy()=interceptors.filterIsInstance<SafetyInterceptor>().firstOrNull()?.policy

/** Device-wide gate also covers pairing before the owner is known. */
internal object AccountSafetyManager {
    private val empty=MutableStateFlow(AccountSafetyState())
    @Volatile internal var policy: SafetyPolicy?=null;private set
    val state get()=policy?.state?:empty.asStateFlow()
    @Synchronized fun initialize(context: Context) {
        if(policy==null){
            NetworkClients.resources.initialize(context)
            policy=restore(context,forceStorageStop=!NetworkClients.resources.storageOk)
        }
    }
    internal fun restore(context: Context,name: String="account_safety",forceStorageStop: Boolean=false): SafetyPolicy {
        val prefs=context.applicationContext.getSharedPreferences(name,Context.MODE_PRIVATE)
        val initial=try {
            prefs.getString("state",null)?.let{Json.decodeFromString<AccountSafetyState>(it).also{value->
                require((value.reason==null||value.reason.requiresSafetyStop())&&value.remainingMs>=0&&value.savedElapsed>=0&&
                    value.requests.size<=300&&value.requests.all{t->t in 0..value.savedElapsed})
            }}?:run {
                val raw=prefs.getString("reason",null)
                val reason=raw?.let{MusicError.entries.firstOrNull{e->e.name==it&&e.requiresSafetyStop()}?:MusicError.SAFETY_STORAGE}
                AccountSafetyState(reason,prefs.getLong("resume_after",0))
            }
        }catch(_: Exception){AccountSafetyState(MusicError.SAFETY_STORAGE,storageOk=false)}
        val boot=runCatching{Settings.Global.getInt(context.contentResolver,Settings.Global.BOOT_COUNT).toString()}.getOrElse{java.util.UUID.randomUUID().toString()}
        val loaded=if(forceStorageStop)initial.copy(reason=MusicError.SAFETY_STORAGE,storageOk=false)else initial
        return SafetyPolicy(System::currentTimeMillis,loaded,SystemClock::elapsedRealtime,boot) {value->
            kotlin.check(prefs.edit().putString("state",Json.encodeToString(value)).remove("reason").remove("resume_after").commit())
        }
    }
    fun stop(reason: MusicError,retryAfter: String?=null){policy?.stop(reason,retryAfter)}

    fun canAcknowledge()=policy?.canAcknowledge()?:false
    fun acknowledge()=NetworkClients.resources.retryPersistence()&&(policy?.acknowledge()?:false)
    fun check(){policy?.check()}
    fun interceptor()=SafetyInterceptor(policy,NetworkClients.resources)
}
