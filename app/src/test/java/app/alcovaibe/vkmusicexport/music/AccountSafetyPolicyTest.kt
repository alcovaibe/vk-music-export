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
        val policy=SafetyPolicy({1_800_000_000_000L})
        policy.stop(MusicError.CAPTCHA)
        policy.stop(MusicError.RATE_LIMIT)
        for(api in listOf(true,false)) {
            assertEquals(MusicError.CAPTCHA,assertThrows(SafetyBlocked::class.java){policy.admit(api)}.reason)
        }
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
