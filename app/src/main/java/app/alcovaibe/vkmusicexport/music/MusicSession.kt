package app.alcovaibe.vkmusicexport.music

import android.content.Context
import app.alcovaibe.vkmusicexport.diagnostics.Diagnostics
import kotlinx.coroutines.*
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.serialization.json.*
import okhttp3.*
import okhttp3.HttpUrl.Companion.toHttpUrl

/** Native pairing material only; never Chrome's profile. Encrypted with the musical credential. */
internal class WebRenewal(val parent: String,val owner: Long,val cookies: List<String>) {
    override fun toString()="WebRenewal([redacted])"
}
internal enum class SessionStatus { UNKNOWN, VALID, RENEWING, RETRY, LOGIN_REQUIRED }
internal data class MusicSessionState(val expiresAtMs: Long?=null,val renewable: Boolean=false,
    val lastVerifiedAtMs: Long?=null,val status: SessionStatus=SessionStatus.UNKNOWN,val accountId: Long?=null)

internal object MusicCredentialCodec {
    // Zero/missing is unknown, never a promise of perpetual access. VK web expires can be an epoch or duration.
    fun expiry(data: JsonObject,now: Long): Long? {
        val key=when {"expires_in" in data->"expires_in";"expires" in data->"expires";else->return null}
        val p=data[key] as? JsonPrimitive?:throw MusicFailure(MusicError.RESPONSE)
        val seconds=p.longOrNull
        musicCheck(!p.isString&&seconds!=null&&seconds>=0)
        if(seconds==0L)return null
        return try {
            val value=seconds!!
            if(key=="expires"&&value>=1_000_000_000L)Math.multiplyExact(value,1000)
            else {musicCheck(value<=315_576_000L);Math.addExact(now,Math.multiplyExact(value,1000))}
        }catch(_: ArithmeticException){throw MusicFailure(MusicError.RESPONSE)}
    }
    fun encode(a: MusicAccess): String=buildJsonObject {
        put("token",a.token);put("agent",a.agent);put("credential_id",a.credentialId)
        put("read_session_id",a.readSessionId)
        a.accountId?.let{put("account_id",it)}
        a.expiresAtMs?.let{put("expires_at_ms",it)};a.lastVerifiedAtMs?.let{put("verified_at_ms",it)}
        put("renewal_blocked",a.renewalBlocked);put("access_rejected",a.rejected)
        a.renewal?.let{g->putJsonObject("web_renewal") {
            put("parent",g.parent);put("owner",g.owner);putJsonArray("cookies"){g.cookies.forEach{add(it)}}
        }}
    }.toString()
    fun decode(raw: String): MusicAccess {
        val o=Json.parseToJsonElement(raw).jsonObject
        fun time(key: String): Long?=o[key]?.let {
            val p=it as? JsonPrimitive;val n=p?.longOrNull
            musicCheck(p!=null&&!p.isString&&n!=null&&n>0,MusicError.STORAGE);n
        }
        val grant=o["web_renewal"]?.jsonObject?.let {
            val parent=it.getValue("parent").jsonPrimitive.content
            val owner=it.getValue("owner").jsonPrimitive.long
            val cookies=it.getValue("cookies").jsonArray.map{v->v.jsonPrimitive.content}
            musicCheck(NativeProtocol.validAccess(parent,NativeProtocol.DEFAULT_AGENT)&&owner>0&&cookies.size<=32&&
                cookies.sumOf{c->c.length}<=20000,MusicError.STORAGE)
            WebRenewal(parent,owner,cookies)
        }
        val credentialId=o["credential_id"]?.jsonPrimitive?.content?:"legacy"
        val readSessionId=o["read_session_id"]?.let {
            val p=it as? JsonPrimitive;musicCheck(p?.isString==true,MusicError.STORAGE);p!!.content
        }?:credentialId
        musicCheck(readSessionId.length in 1..128&&readSessionId.all{it.code in 33..126},MusicError.STORAGE)
        val a=MusicAccess(o.getValue("token").jsonPrimitive.content,o.getValue("agent").jsonPrimitive.content,
            time("expires_at_ms"),grant,time("verified_at_ms"),o["renewal_blocked"]?.jsonPrimitive?.boolean?:false,
            credentialId,persisted=true,rejected=o["access_rejected"]?.jsonPrimitive?.boolean?:false,
            accountId=time("account_id")?:grant?.owner,readSessionId=readSessionId)
        musicCheck(NativeProtocol.validAccess(a.token,a.agent),MusicError.INVALID_ACCESS)
        return a
    }
}

internal interface MusicCredentialStore {
    fun read(): MusicAccess?
    fun replace(expected: MusicAccess,next: MusicAccess): Boolean
}
internal interface MusicRenewer { suspend fun renew(access: MusicAccess): MusicAccess }
internal class MusicReadChanged: MusicFailure(MusicError.ACCESS)
/** Identity only, never a token. Verified renewal preserves it; independent login does not. */
internal data class MusicReadIdentity(val readSessionId: String,val accountId: Long?) {
    constructor(access: MusicAccess):this(access.readSessionId,access.accountId)
    fun require(access: MusicAccess) {
        if(access.readSessionId!=readSessionId||accountId?.let{it!=access.accountId}==true)throw MusicReadChanged()
    }
    override fun toString()="MusicReadIdentity([redacted])"
}

/** Reissues through the very same fixed web_token exchange used during pairing. No guessed OAuth grant. */
internal class VkMusicRenewer(private val base: OkHttpClient=NetworkClients.api(),
    private val wall: ()->Long=System::currentTimeMillis): MusicRenewer {
    private val safety=base.safetyPolicy()
    override suspend fun renew(access: MusicAccess): MusicAccess = withContext(Dispatchers.IO) {
        val grant=access.renewal?:throw MusicFailure(MusicError.ACCESS)
        val jar=PairingCookieJar()
        val url="https://login.vk.com/?act=web_token".toHttpUrl()
        grant.cookies.forEach{raw->Cookie.parse(url,raw)?.let{jar.saveFromResponse(url,listOf(it))}}
        val client=base.newBuilder().cookieJar(jar).cache(null).followRedirects(false).followSslRedirects(false).build()
        try {
            val form=FormBody.Builder().add("version","1").add("app_id",WebExchangeProtocol.WEB_TOKEN_CLIENT)
                .add("access_token",grant.parent).build()
            val request=Request.Builder().url(url).post(form).header("User-Agent",access.agent)
                .header("Origin","https://id.vk.com").header("Referer","https://id.vk.com/").header("Accept","application/json").build()
            val r=client.newCall(request).readBounded(1_048_576)
            if(r.status==429)throw MusicFailure(MusicError.RATE_LIMIT)
            if(r.status!=200) {
                val explicit=runCatching{WebExchangeProtocol.response(WebExchangeProtocol.body(r))}.exceptionOrNull() as? DeviceAuthFailure
                if(explicit?.musicError?.requiresSafetyStop()==true)throw MusicFailure(checkNotNull(explicit.musicError),explicit.remoteCode)
                if(r.status in setOf(401,403))throw MusicFailure(MusicError.ACCESS)
                throw MusicFailure(MusicError.AUTH_UNCERTAIN)
            }
            musicCheck(!jar.limited,MusicError.RESPONSE)
            val fresh=try{WebExchangeProtocol.access(WebExchangeProtocol.response(WebExchangeProtocol.body(r)),wall())}
                catch(e: DeviceAuthFailure){throw MusicFailure(e.musicError ?: if(e.issue==DeviceAuthIssue.TOKEN_EXCHANGE||e.issue==DeviceAuthIssue.PARTIAL)MusicError.ACCESS else MusicError.RESPONSE,e.remoteCode)}
            musicCheck(fresh.renewalOwner==grant.owner,MusicError.ACCESS)
            return@withContext fresh.withSession(renewal=WebRenewal(grant.parent,grant.owner,jar.snapshot()))
        }catch(e: CancellationException){throw e}
         catch(e: MusicFailure){safety?.stop(e.code);if(e.code in setOf(MusicError.HTTP,MusicError.RESPONSE))safety?.stop(MusicError.AUTH_UNCERTAIN);throw e}
         catch(e: java.io.IOException){throw networkFailure(e)}
        finally{jar.clear()}
    }
}

/** Process-wide lock coalesces UI and UIDT refreshes. CAS prevents sign-out/replacement from resurrecting access. */
internal class MusicSessionManager(private val store: MusicCredentialStore,private val renewer: MusicRenewer,
    private val verify: suspend(MusicAccess)->NativeProbe,private val wall: ()->Long=System::currentTimeMillis,
    private val io: CoroutineDispatcher=Dispatchers.IO,private val event: (String)->Unit={}) {
    private val mutex=Mutex()
    private val mutable=MutableStateFlow(MusicSessionState());val state=mutable.asStateFlow()
    private var attemptedId: String?=null;private var attemptedAt=0L
    private var lastFailure: MusicFailure?=null
    private fun requireSameRead(supplied: MusicAccess,current: MusicAccess) {
        MusicReadIdentity(supplied).require(current)
        if(current.credentialId!=supplied.credentialId&&current.token!=supplied.token) {
            musicCheck(supplied.renewal?.owner!=null&&supplied.renewal.owner==current.renewal?.owner,MusicError.ACCESS)
        }
    }
    // A verified renewal retains the read session; a new login receives a new one.
    // Unlike a bounded chain of old credential IDs this works across any number of short-lived tokens.
    suspend fun continueRead(supplied: MusicAccess): MusicAccess=mutex.withLock {
        val stored=withContext(io){store.read()}?:throw MusicFailure(MusicError.ACCESS)
        requireSameRead(supplied,stored)
        val current=resolve(false,null,supplied)
        requireSameRead(supplied,current)
        current
    }
    private fun publish(a: MusicAccess?,status: SessionStatus?=null) {
        mutable.value=MusicSessionState(a?.expiresAtMs,a?.renewal!=null&&!a.renewalBlocked,a?.lastVerifiedAtMs,
            status?:when{a==null->SessionStatus.UNKNOWN;a.rejected->SessionStatus.LOGIN_REQUIRED;a.expiresAtMs?.let{it<=wall()}==true->SessionStatus.LOGIN_REQUIRED;
                a.lastVerifiedAtMs!=null->SessionStatus.VALID;else->SessionStatus.UNKNOWN},a?.accountId)
    }
    suspend fun reload(){publish(withContext(io){store.read()})}
    suspend fun current(): MusicAccess=mutex.withLock {resolve(false,null)}
    private suspend fun resolve(force: Boolean,failed: MusicAccess?,expected: MusicAccess?=failed): MusicAccess {
        val old=withContext(io){store.read()}?:run{publish(null);throw MusicFailure(MusicError.ACCESS)}
        // Vault writes use an independent lock. Check every read, including the
        // recursive path when another request has already rotated the token.
        expected?.let{requireSameRead(it,old)}
        // Another request already refreshed the rejected token. Use that result, never refresh twice.
        if(force&&failed!=null&&old.credentialId!=failed.credentialId) {
            if(old.readSessionId!=failed.readSessionId)throw MusicReadChanged()
            musicCheck(failed.renewal?.owner!=null&&failed.renewal.owner==old.renewal?.owner,MusicError.ACCESS)
            return resolve(false,null,expected)
        }
        if(old.rejected){publish(old,SessionStatus.LOGIN_REQUIRED);throw MusicFailure(MusicError.ACCESS)}
        val now=wall();val expired=old.expiresAtMs?.let{it<=now}==true
        val lifetime=old.lastVerifiedAtMs?.let{verified->old.expiresAtMs?.minus(verified)}?.takeIf{it>0}
        val window=lifetime?.let{(it/5).coerceIn(1,300_000)}?:300_000
        val due=force||old.expiresAtMs?.let{it-now<=window}==true
        if(!due){publish(old);return old}
        if(old.renewal==null||old.renewalBlocked){
            val value=if(force)old.withSession(rejected=true) else old
            if(force)withContext(io){store.replace(old,value)}
            publish(value,if(expired||force)SessionStatus.LOGIN_REQUIRED else null)
            if(expired||force)throw MusicFailure(MusicError.ACCESS);return old
        }
        val retryDelay=old.expiresAtMs?.let{((it-attemptedAt)/2).coerceIn(1_000,300_000)}?:300_000
        if(attemptedId==old.credentialId&&now>=attemptedAt&&now-attemptedAt<retryDelay){
            publish(old,SessionStatus.RETRY)
            if(expired||force||lastFailure?.code?.requiresSafetyStop()==true)throw lastFailure?:MusicFailure(MusicError.ACCESS);return old
        }
        attemptedId=old.credentialId;attemptedAt=now
        publish(old,SessionStatus.RENEWING);event("started")
        try {
            val fresh=renewer.renew(old)
            musicCheck(fresh.token!=old.token||(fresh.expiresAtMs?:0)>(old.expiresAtMs?:0),MusicError.ACCESS)
            val probe=verify(fresh)
            musicCheck(probe.owner==old.renewal.owner,MusicError.ACCESS)
            val next=fresh.withSession(verifiedAt=wall(),accountId=probe.owner,readSessionId=old.readSessionId)
            currentCoroutineContext().ensureActive()
            if(!withContext(io){store.replace(old,next)})throw MusicFailure(MusicError.ACCESS)
            publish(next);event("verified");return next
        }catch(e: CancellationException){publish(old);throw e}
         catch(e: Exception){
            val failure=e as? MusicFailure?:MusicFailure(MusicError.RESPONSE)
            // An unusable expired credential must pause the queue, never fail every track as a parser error.
            val retryFailure=if(failure.code in setOf(MusicError.NETWORK,MusicError.HTTP,MusicError.RATE_LIMIT,
                MusicError.TLS,MusicError.TIMEOUT,MusicError.STORAGE,MusicError.CAPTCHA,MusicError.VALIDATION))failure else MusicFailure(MusicError.ACCESS)
            lastFailure=retryFailure
            val blocked=failure.code==MusicError.ACCESS||failure.code==MusicError.DENIED
            if(blocked)withContext(io){store.replace(old,old.withSession(blocked=true,rejected=force))}
            val remaining=withContext(io){store.read()}
            if(remaining==null||remaining.credentialId!=old.credentialId){publish(remaining);throw MusicFailure(MusicError.ACCESS)}
            publish(remaining,if(blocked)SessionStatus.LOGIN_REQUIRED else SessionStatus.RETRY)
            event(if(blocked)"reconnect_required" else "retry_later")
            if(expired||force||failure.code.requiresSafetyStop())throw retryFailure
            return remaining
        }
    }
    suspend fun <T> request(supplied: MusicAccess,block: suspend(MusicAccess)->T): T {
        // A new candidate is verified on its own, even when the old encrypted envelope is corrupt.
        if(!supplied.persisted) {
            val saved=withContext(io){runCatching{store.read()}.getOrNull()}
            if(saved==null||saved.credentialId!=supplied.credentialId)return block(supplied)
        }
        // Resolve under the same read boundary as long-running operations. A
        // matching token alone never authorizes a new independent login.
        val access=continueRead(supplied)
        try{return block(access)}catch(e: MusicFailure) {
            if(e.code!=MusicError.ACCESS||e.remoteCode!=null&&e.remoteCode!=5)throw e
            val renewed=mutex.withLock{resolve(true,access).also{requireSameRead(supplied,it)}}
            try{return block(renewed)}catch(second: MusicFailure) {
                if(second.code==MusicError.ACCESS&&(second.remoteCode==null||second.remoteCode==5)) {
                    val rejected=renewed.withSession(blocked=true,rejected=true)
                    withContext(io){store.replace(renewed,rejected)}
                    publish(withContext(io){store.read()})
                }
                throw second
            } // Exactly one retry, including a second ACCESS response.
        }
    }
}

internal object MusicSessions {
    private var instance: MusicSessionManager?=null
    @Synchronized fun get(context: Context): MusicSessionManager=instance?:MusicSessionManager(
        MusicAccessStore(context.applicationContext),VkMusicRenewer(),{VkAudioClient().library(it)},
        event={Diagnostics.event("native_access_renewal",mapOf("stage" to it))}).also{instance=it}
}
