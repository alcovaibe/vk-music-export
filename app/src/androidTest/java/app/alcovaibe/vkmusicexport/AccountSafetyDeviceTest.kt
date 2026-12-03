package app.alcovaibe.vkmusicexport

import androidx.activity.ComponentActivity
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.compose.ui.unit.Density
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import app.alcovaibe.vkmusicexport.music.*
import okhttp3.*
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.Assert.*
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import java.util.UUID

@RunWith(AndroidJUnit4::class)
class AccountSafetyDeviceTest {
    @Test fun cdnAndApi429UseIndependentStateAndPersistUntilExplicitResume() {
        val app=InstrumentationRegistry.getInstrumentation().targetContext
        val name="safety-fixture-${UUID.randomUUID()}"
        try {
            val policy=AccountSafetyManager.restore(app,name)
            var requests=0
            val client=NetworkClients.api(policy,ResourceCooldown()).newBuilder().addInterceptor{chain->
                requests++
                Response.Builder().request(chain.request()).protocol(Protocol.HTTP_1_1).code(429).message("Fixture")
                    .header("Retry-After","3600").body(byteArrayOf().toResponseBody()).build()
            }.build()
            client.newCall(Request.Builder().url("https://sun9.userapi.com/cover").build()).execute().close()
            assertNull(policy.state.value.reason)
            client.newCall(Request.Builder().url("https://api.vk.com/method/fixture").build()).execute().close()
            val restored=AccountSafetyManager.restore(app,name)
            assertEquals(MusicError.RATE_LIMIT,restored.state.value.reason)
            assertFalse(restored.acknowledge())
            assertThrows(SafetyBlocked::class.java){restored.admit(false)}
            assertEquals(2,requests)
            // Challenge acknowledgement is an explicit action and durably clears the stop.
            policy.stop(MusicError.CAPTCHA)
            val challenge=AccountSafetyManager.restore(app,name)
            assertEquals(MusicError.CAPTCHA,challenge.state.value.reason)
            assertTrue(challenge.acknowledge())
            assertNull(AccountSafetyManager.restore(app,name).state.value.reason)
        }finally{app.deleteSharedPreferences(name)}
    }
}

@RunWith(AndroidJUnit4::class)
class AccountSafetyUiDeviceTest {
    @get:Rule val ui=createAndroidComposeRule<ComponentActivity>()
    @Test fun largeFontPauseNoticeHasLiveStatusRecoveryActionAndFocusedCancel() {
        var showDialog by mutableStateOf(false);var acknowledged=0
        awaitTestWindowFocus(ui.activity)
        ui.setContent {
            val density=LocalDensity.current
            CompositionLocalProvider(LocalDensity provides Density(density.density,2f)) {
                MusicTheme {
                    LazyColumn(Modifier.fillMaxSize()) {item {
                        SafetyPauseNotice(AccountSafetyState(MusicError.AUTH_UNCERTAIN,storageOk=false)){showDialog=true}
                    }}
                    if(showDialog)SafetyResumeDialog(false,{acknowledged++;showDialog=false},{showDialog=false})
                }
            }
        }
        ui.onNodeWithText("Запросы к ВК приостановлены")
            .assert(SemanticsMatcher.expectValue(SemanticsProperties.LiveRegion,LiveRegionMode.Polite))
        ui.onNodeWithTag("downloads_safety_manage").performScrollTo().assertIsDisplayed().performClick()
        ui.onNodeWithText("Отмена").assertIsFocused().performClick()
        assertEquals(0,acknowledged)
        ui.onNodeWithTag("downloads_safety_manage").performClick()
        ui.onNodeWithText("Подтверждаю").performClick();assertEquals(1,acknowledged)
    }
}
