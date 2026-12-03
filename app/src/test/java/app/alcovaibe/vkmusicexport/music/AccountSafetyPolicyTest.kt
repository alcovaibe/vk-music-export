package app.alcovaibe.vkmusicexport.music

import org.junit.Assert.*
import org.junit.Test

class AccountSafetyPolicyTest {
    @Test fun rateLimitHonorsRetryAfterAndRequiresExplicitAcknowledgement() {
        var time=1_800_000_000_000L
        var persisted=AccountSafetyState()
        val policy=SafetyPolicy({time},persist={persisted=it})
        policy.stop(MusicError.RATE_LIMIT,"3600")
        assertEquals(time+3_600_000L,persisted.resumeAfter)
        assertFalse(policy.acknowledge())
        time+=3_600_000L
        val restored=SafetyPolicy({time},persisted)
        assertEquals(MusicError.RATE_LIMIT,assertThrows(SafetyBlocked::class.java){restored.admit(true)}.reason)
        assertTrue(restored.acknowledge())
        restored.admit(true)
    }

    @Test fun captchaStopsEveryKindOfRequestAndCannotBeReplacedByTimedLimit() {
        var time=1_800_000_000_000L
        val policy=SafetyPolicy({time})
        policy.stop(MusicError.CAPTCHA)
        policy.stop(MusicError.RATE_LIMIT)
        for(api in listOf(true,false)) {
            assertEquals(MusicError.CAPTCHA,assertThrows(SafetyBlocked::class.java){policy.admit(api)}.reason)
        }
        assertFalse(policy.acknowledge());time+=900_000
        assertTrue(policy.acknowledge())
        policy.admit(false)
    }

    @Test fun localBudgetCountsApiNotMediaAndFailsClosed() {
        val policy=SafetyPolicy({1_800_000_000_000L})
        repeat(500){policy.admit(false)}
        repeat(300){policy.admit(true)}
        assertEquals(MusicError.RATE_LIMIT,assertThrows(SafetyBlocked::class.java){policy.admit(true)}.reason)
        assertThrows(SafetyBlocked::class.java){policy.admit(false)}
    }

    @Test fun explicitAuthenticationChallengeIsNotAnOrdinaryTokenFailure() {
        val failure=assertThrows(DeviceAuthFailure::class.java){
            WebExchangeProtocol.response("""{"type":"captcha","error_code":14}""")
        }
        assertEquals(MusicError.CAPTCHA,failure.musicError)
        assertEquals(MusicError.VALIDATION,NativeProtocol.error(17))
        assertEquals(MusicError.RATE_LIMIT,NativeProtocol.error(29))
    }
}

class AccountSafetyRegressionTest {
    private var wall=1_800_000_000_000L
    private var mono=10_000L
    private var saved=AccountSafetyState()
    private fun policy(initial: AccountSafetyState=AccountSafetyState(),boot: String="boot")=
        SafetyPolicy({wall},initial,{mono},boot){saved=it}
    private fun client(policy: SafetyPolicy,code: Int,resources: ResourceCooldown=ResourceCooldown({wall},{mono}))=
        NetworkClients.api(policy,resources).newBuilder().addInterceptor{chain->
            okhttp3.Response.Builder().request(chain.request()).protocol(okhttp3.Protocol.HTTP_1_1)
                .code(code).message("Fixture").header("Retry-After","3600")
                .body(okhttp3.ResponseBody.create(null,byteArrayOf())).build()
        }.build()
    @Test fun cdn429StopsOnlyThatHostUntilMonotonicRetryAfter() {
        val policy=policy();val resources=ResourceCooldown({wall},{mono});val http=client(policy,429,resources)
        fun request(host: String)=http.newCall(okhttp3.Request.Builder().url("https://$host/test").build())
        request("sun9.userapi.com").execute().use{assertEquals(429,it.code)}
        assertNull(policy.state.value.reason)
        wall+=7_200_000
        assertThrows(SafetyBlocked::class.java){request("sun9.userapi.com").execute()}
        resources.check("audio.userapi.com")
        mono+=3_600_000;resources.check("sun9.userapi.com")
    }
    @Test fun api429PersistsAndDoesNotResumeOnClockChangesOrRestart() {
        val policy=policy();val http=client(policy,429)
        http.newCall(okhttp3.Request.Builder().url("https://api.vk.com/method/test").build()).execute().close()
        assertEquals(MusicError.RATE_LIMIT,saved.reason)
        wall+=86_400_000
        assertFalse(policy.acknowledge())
        val restored=policy(saved)
        assertThrows(SafetyBlocked::class.java){restored.admit(false)}
        assertFalse(restored.acknowledge())
        mono+=3_600_000;wall-=172_800_000
        assertThrows(SafetyBlocked::class.java){restored.admit(true)}
        assertTrue(restored.acknowledge());restored.admit(true)
    }
    @Test fun budgetSurvivesProcessAndRebootWithoutBeingResetByAcknowledgement() {
        val policy=policy();repeat(300){policy.admit(true)}
        assertEquals(300,saved.requests.size)
        val restored=policy(saved,"new_boot")
        assertThrows(SafetyBlocked::class.java){restored.admit(true)}
        assertFalse(restored.acknowledge())
        mono+=900_000;assertTrue(restored.acknowledge());restored.admit(true)
    }
    @Test fun persistenceFailureKeepsTheGateClosedAndReportsUnconfirmedDurability() {
        var fail=true
        val policy=SafetyPolicy({wall},elapsed={mono},persist={if(fail)throw java.io.IOException("fixture")else saved=it})
        assertThrows(SafetyBlocked::class.java){policy.admit(true)}
        assertEquals(MusicError.SAFETY_STORAGE,policy.state.value.reason);assertFalse(policy.state.value.storageOk)
        assertFalse(policy.acknowledge());assertThrows(SafetyBlocked::class.java){policy.admit(false)}
        fail=false;assertTrue(policy.acknowledge());assertTrue(policy.state.value.storageOk)
        fail=true;policy.stop(MusicError.CAPTCHA)
        assertEquals(MusicError.CAPTCHA,policy.state.value.reason);assertFalse(policy.state.value.storageOk)
        assertFalse(policy.acknowledge())
    }
    @Test fun pauseCancelsRegisteredCallsAndRejectsLateAdmissions() {
        val policy=policy();val http=client(policy,200)
        val call=http.newCall(okhttp3.Request.Builder().url("https://audio.userapi.com/test").build())
        policy.register(call,false);policy.stop(MusicError.VALIDATION)
        assertTrue(call.isCanceled());assertThrows(SafetyBlocked::class.java){policy.register(call,false)}
        assertEquals(MusicError.VALIDATION,saved.reason)
    }
    @Test fun unexpectedHtmlStopsLoginWithoutBeingClassifiedAsCaptchaOrRetried()=kotlinx.coroutines.runBlocking {
        val policy=policy();var requests=0
        val http=NetworkClients.api(policy,ResourceCooldown()).newBuilder().addInterceptor{chain->
            requests++
            okhttp3.Response.Builder().request(chain.request()).protocol(okhttp3.Protocol.HTTP_1_1).code(200).message("Fixture")
                .body(okhttp3.ResponseBody.create(null,"<html>maintenance</html>")).build()
        }.build()
        val auth=VkDeviceAuthClient(http,now={mono},observe={_,_->})
        try{auth.begin("fixture");fail()}catch(e: DeviceAuthFailure){assertEquals(DeviceAuthIssue.RESPONSE,e.issue)}
        assertEquals(MusicError.AUTH_UNCERTAIN,policy.state.value.reason);assertEquals(1,requests)
        try{auth.begin("fixture");fail()}catch(_: DeviceAuthFailure){}
        assertEquals(1,requests)
    }
    @Test fun challengeAndRateLimitOverlapNeverShortensEitherCooldown() {
        for(challengeFirst in listOf(false,true)) {
            val p=policy()
            if(challengeFirst)p.stop(MusicError.CAPTCHA)
            p.stop(MusicError.RATE_LIMIT,"3600")
            if(!challengeFirst)p.stop(MusicError.CAPTCHA)
            val restored=policy(saved)
            assertEquals(MusicError.CAPTCHA,restored.state.value.reason)
            assertFalse(restored.acknowledge())
            mono+=3_600_000;assertTrue(restored.acknowledge())
        }
    }

    @Test fun absoluteRetryAfterUsesServerDateEvenWhenTheDeviceClockIsWrong() {
        wall+=7*86_400_000
        val p=policy()
        p.stop(MusicError.RATE_LIMIT,"Thu, 03 Dec 2026 08:00:00 GMT",serverDate="Thu, 03 Dec 2026 07:00:00 GMT")
        assertFalse(p.acknowledge());mono+=3_599_999;assertFalse(p.acknowledge())
        mono++;assertTrue(p.acknowledge())
    }

    @Test fun acknowledgementDoesNotResurrectAnOperationAdmittedBeforeThePause() {
        val p=policy();val before=p.lease()
        p.stop(MusicError.CAPTCHA);assertTrue(p.acknowledge())
        assertThrows(SafetyBlocked::class.java){p.check(before)}
        p.check(p.lease())
        val resources=ResourceCooldown({wall},{mono})
        val call=client(p,200).newCall(okhttp3.Request.Builder().url("https://sun9.userapi.com/test").build())
        val old=resources.register("sun9.userapi.com",call)
        resources.stop("sun9.userapi.com","1");mono+=1000
        assertTrue(call.isCanceled())
        assertThrows(SafetyBlocked::class.java){resources.check("sun9.userapi.com",old)}
        resources.check("sun9.userapi.com")
    }

}
