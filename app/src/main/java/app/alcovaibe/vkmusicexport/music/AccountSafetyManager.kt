package app.alcovaibe.vkmusicexport.music

import android.content.Context
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow
import okhttp3.Interceptor
import java.io.IOException
import java.time.ZonedDateTime
import java.time.format.DateTimeFormatter

internal data class AccountSafetyState(val reason: MusicError? = null, val resumeAfter: Long = 0)
internal class SafetyBlocked(val reason: MusicError): IOException("VK_SAFETY_BLOCKED")
internal fun MusicError.requiresSafetyStop() = this in setOf(MusicError.RATE_LIMIT, MusicError.CAPTCHA, MusicError.VALIDATION)

/** Local conservative policy; not a VK-approved quota. */
internal class SafetyPolicy(private val now: () -> Long, initial: AccountSafetyState = AccountSafetyState(),
    private val persist: (AccountSafetyState) -> Unit = {}) {
    private val mutable = MutableStateFlow(initial)
    val state = mutable.asStateFlow()
    private val requests = ArrayDeque<Long>()

    @Synchronized fun admit(countApi: Boolean) {
        mutable.value.reason?.let { throw SafetyBlocked(it) }
        if (!countApi) return
        val time = now()
        while (requests.isNotEmpty() && time - requests.first() >= 600_000L) requests.removeFirst()
        if (requests.size >= 300) {
            stop(MusicError.RATE_LIMIT)
            throw SafetyBlocked(MusicError.RATE_LIMIT)
        }
        requests.addLast(time)
    }

    @Synchronized fun stop(reason: MusicError, retryAfter: String? = null) {
        if (!reason.requiresSafetyStop()) return
        val old = mutable.value
        if (old.reason == MusicError.CAPTCHA || old.reason == MusicError.VALIDATION) return
        val next = if (reason == MusicError.RATE_LIMIT) {
            val time = now()
            val seconds = retryAfter?.trim()?.toLongOrNull()?.takeIf { it >= 0 }
            val deadline = if (seconds != null) {
                val maxSeconds = (Long.MAX_VALUE - time.coerceAtLeast(0)) / 1000
                time + seconds.coerceAtMost(maxSeconds) * 1000
            } else runCatching {
                ZonedDateTime.parse(retryAfter.orEmpty(), DateTimeFormatter.RFC_1123_DATE_TIME).toInstant().toEpochMilli()
            }.getOrDefault(0)
            AccountSafetyState(reason, maxOf(old.resumeAfter, time + 900_000L, deadline))
        } else AccountSafetyState(reason)
        mutable.value = next
        persist(next)
    }

    /** Explicit user action only; no automatic probe at expiry. */
    @Synchronized fun acknowledge(): Boolean {
        val old = mutable.value
        if (old.reason == null) return true
        if (old.reason == MusicError.RATE_LIMIT && now() < old.resumeAfter) return false
        val next = AccountSafetyState()
        persist(next)
        mutable.value = next
        return true
    }
}

/** Device-wide gate covers unknown-account pairing and token renewal. */
internal object AccountSafetyManager {
    private val empty = MutableStateFlow(AccountSafetyState())
    @Volatile private var policy: SafetyPolicy? = null
    val state get() = policy?.state ?: empty.asStateFlow()

    @Synchronized fun initialize(context: Context) {
        if (policy != null) return
        val prefs = context.applicationContext.getSharedPreferences("account_safety", Context.MODE_PRIVATE)
        val reason = prefs.getString("reason", null)?.let { raw ->
            MusicError.entries.firstOrNull { it.name == raw && it.requiresSafetyStop() }
        }
        policy = SafetyPolicy(System::currentTimeMillis, AccountSafetyState(reason, prefs.getLong("resume_after", 0))) { value ->
            val editor = prefs.edit().putLong("resume_after", value.resumeAfter)
            if (value.reason == null) editor.remove("reason") else editor.putString("reason", value.reason.name)
            kotlin.check(editor.commit()) { "VK_SAFETY_STORAGE" }
        }
    }

    fun stop(reason: MusicError, retryAfter: String? = null) { policy?.stop(reason, retryAfter) }
    fun acknowledge() = policy?.acknowledge() ?: true
    fun check() { policy?.admit(false) }
    fun interceptor() = Interceptor { chain ->
        val host = chain.request().url.host
        val api = host == "api.vk.com" || host == "login.vk.com" || host == "id.vk.com"
        policy?.admit(api)
        // No transport replay: the shared client disables retryOnConnectionFailure.
        val response = chain.proceed(chain.request())
        if (response.code == 429) {
            try { stop(MusicError.RATE_LIMIT, response.header("Retry-After")) }
            catch (e: Exception) { response.close(); throw IOException("VK_SAFETY_STORAGE", e) }
        }
        response
    }
}
