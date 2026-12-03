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

internal fun retryDelay(raw: String?, wall: Long, fallback: Long): Long {
    val seconds=raw?.trim()?.toLongOrNull()?.takeIf{it>=0}
    if(seconds!=null)return seconds.coerceAtMost(Long.MAX_VALUE/1000)*1000
    return runCatching {
        (ZonedDateTime.parse(raw.orEmpty(),DateTimeFormatter.RFC_1123_DATE_TIME).toInstant().toEpochMilli()-wall)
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
    @Synchronized fun register(call: Call,api: Boolean){admit(api);calls.add(call)}
    @Synchronized fun release(call: Call){calls.remove(call)}
    @Synchronized fun stop(reason: MusicError,retryAfter: String?=null,initiator: Call?=null) {
        if(!reason.requiresSafetyStop())return
        val old=mutable.value
        val retained=old.reason in setOf(MusicError.CAPTCHA,MusicError.VALIDATION,MusicError.AUTH_UNCERTAIN,MusicError.SAFETY_STORAGE)
        if(reason==MusicError.RATE_LIMIT&&!retained)resumeElapsed=maxOf(resumeElapsed,
            deadline(elapsed(),maxOf(900_000,retryDelay(retryAfter,now(),900_000))))
        val next=if(retained)old else AccountSafetyState(reason,
            if(reason==MusicError.RATE_LIMIT)deadline(now(),(resumeElapsed-elapsed()).coerceAtLeast(0))else 0)
        mutable.value=next.copy(storageOk=old.storageOk)
        calls.toList().filter{it!==initiator}.forEach{it.cancel()}
        save(mutable.value)
    }
    /** Never probe automatically or discard the rolling budget on acknowledgement. */
    @Synchronized fun acknowledge(): Boolean {
        if(mutable.value.reason==MusicError.RATE_LIMIT&&elapsed()<resumeElapsed)return false
        return save(AccountSafetyState())
    }
}

/** Resource backoff is independent of the persistent account gate. No API credentials are stored. */
@Serializable internal data class ResourcePause(val remaining: Long,val savedElapsed: Long,val boot: String)
internal class ResourceCooldown(private val wall: ()->Long=System::currentTimeMillis,
    private val elapsed: ()->Long={System.nanoTime()/1_000_000}) {
    private val deadlines=mutableMapOf<String,Long>()
    private val calls=mutableMapOf<Call,String>()
    private var persist: (Map<String,ResourcePause>)->Unit={}
    private var boot=""
    @Volatile var storageOk=true;private set
    @Synchronized fun initialize(context: Context) {
        val prefs=context.getSharedPreferences("resource_safety",Context.MODE_PRIVATE)
        boot=runCatching{Settings.Global.getInt(context.contentResolver,Settings.Global.BOOT_COUNT).toString()}.getOrElse{java.util.UUID.randomUUID().toString()}
        val saved=runCatching{Json.decodeFromString<Map<String,ResourcePause>>(prefs.getString("state","{}")!!)}.getOrDefault(emptyMap())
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
    @Synchronized fun register(host: String,call: Call){check(host);calls[call]=host}
    @Synchronized fun release(call: Call){calls.remove(call)}
    @Synchronized fun check(host: String) {
        val until=deadlines[host]?:return
        if(elapsed()<until)throw SafetyBlocked(MusicError.RATE_LIMIT)
        deadlines.remove(host)
    }
    @Synchronized fun stop(host: String,retryAfter: String?,initiator: Call?=null) {
        deadlines[host]=maxOf(deadlines[host]?:0,deadline(elapsed(),retryDelay(retryAfter,wall(),60_000)))
        calls.filter{it.value==host&&it.key!==initiator}.keys.toList().forEach{it.cancel()}
        save()
    }
}

internal class SafetyInterceptor(val policy: SafetyPolicy?,private val resources: ResourceCooldown): Interceptor {
    override fun intercept(chain: Interceptor.Chain): Response {
    val call=chain.call();val request=chain.request();val host=request.url.host
    val api=host in setOf("api.vk.com","login.vk.com","login.vk.ru","id.vk.com","id.vk.ru","vk.com","vk.ru")
    policy?.register(call,api)
    try {
        if(!api)resources.register(host,call)
        val response=chain.proceed(request)
        if(response.code==429) {
            if(api)policy?.stop(MusicError.RATE_LIMIT,response.header("Retry-After"),call)
            else resources.stop(host,response.header("Retry-After"),call)
            policy?.release(call);resources.release(call)
            return response
        }else {
            try{policy?.check();if(!api)resources.check(host)}catch(e: IOException){response.close();throw e}
            val body=response.body
            return if(body==null){policy?.release(call);resources.release(call);response}else response.newBuilder().body(object: ResponseBody(){
                private val guarded=object: ForwardingSource(body.source()) {
                    override fun read(sink: Buffer,byteCount: Long): Long {
                        policy?.check();if(!api)resources.check(host)
                        return try{super.read(sink,byteCount)}catch(e: IOException){policy?.check();throw e}
                    }
                    override fun close(){try{super.close()}finally{policy?.release(call);resources.release(call)}}
                }.buffer()
                override fun contentType()=body.contentType()
                override fun contentLength()=body.contentLength()
                override fun source()=guarded
            }).build()
        }
    }catch(e: IOException){policy?.release(call);resources.release(call);policy?.check();throw e}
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
        if(policy==null){NetworkClients.resources.initialize(context);policy=restore(context)}
    }
    internal fun restore(context: Context,name: String="account_safety"): SafetyPolicy {
        val prefs=context.applicationContext.getSharedPreferences(name,Context.MODE_PRIVATE)
        val initial=try {
            prefs.getString("state",null)?.let{Json.decodeFromString<AccountSafetyState>(it)}?:run {
                val raw=prefs.getString("reason",null)
                val reason=raw?.let{MusicError.entries.firstOrNull{e->e.name==it&&e.requiresSafetyStop()}?:MusicError.SAFETY_STORAGE}
                AccountSafetyState(reason,prefs.getLong("resume_after",0))
            }
        }catch(_: Exception){AccountSafetyState(MusicError.SAFETY_STORAGE,storageOk=false)}
        val boot=runCatching{Settings.Global.getInt(context.contentResolver,Settings.Global.BOOT_COUNT).toString()}.getOrElse{java.util.UUID.randomUUID().toString()}
        return SafetyPolicy(System::currentTimeMillis,initial,SystemClock::elapsedRealtime,boot) {value->
            kotlin.check(prefs.edit().putString("state",Json.encodeToString(value)).remove("reason").remove("resume_after").commit())
        }
    }
    fun stop(reason: MusicError,retryAfter: String?=null){policy?.stop(reason,retryAfter)}

    fun acknowledge()=policy?.acknowledge()?:false
    fun check(){policy?.check()}
    fun interceptor()=SafetyInterceptor(policy,NetworkClients.resources)
}
