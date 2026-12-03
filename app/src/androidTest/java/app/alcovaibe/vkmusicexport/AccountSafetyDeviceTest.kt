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
        val resourceName="$name-media"
        var mono=10_000L
        try {
            val policy=AccountSafetyManager.restore(app,name)
            val resources=ResourceCooldown(elapsed={mono}).apply{initialize(app,resourceName)}
            var requests=0
            val client=NetworkClients.api(policy,resources).newBuilder().addInterceptor{chain->
                requests++
                Response.Builder().request(chain.request()).protocol(Protocol.HTTP_1_1).code(429).message("Fixture")
                    .header("Retry-After","3600").body(byteArrayOf().toResponseBody()).build()
            }.build()
            client.newCall(Request.Builder().url("https://sun9.userapi.com/cover").build()).execute().close()
            assertNull(policy.state.value.reason)
            val mediaRestored=ResourceCooldown(elapsed={mono}).apply{initialize(app,resourceName)}
            assertThrows(SafetyBlocked::class.java){mediaRestored.check("sun9.userapi.com")}
            mediaRestored.check("audio.userapi.com")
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
            assertFalse(challenge.acknowledge()) // The earlier Retry-After still applies.
            app.getSharedPreferences(name,android.content.Context.MODE_PRIVATE).edit().clear().commit()
            val fresh=AccountSafetyManager.restore(app,name);fresh.stop(MusicError.CAPTCHA)
            assertTrue(AccountSafetyManager.restore(app,name).acknowledge())
            assertNull(AccountSafetyManager.restore(app,name).state.value.reason)
            assertThrows(SafetyBlocked::class.java){mediaRestored.check("sun9.userapi.com")}
            mono+=3_600_000;mediaRestored.check("sun9.userapi.com")
        }finally{app.deleteSharedPreferences(name);app.deleteSharedPreferences(resourceName)}
    }
    @Test fun mainThreadCallersNeverPersistSafetyStateOnTheUiThread()=kotlinx.coroutines.runBlocking<Unit>(kotlinx.coroutines.Dispatchers.IO) {
        var writes=0
        val policy=SafetyPolicy(System::currentTimeMillis,persist={
            assertNotEquals(android.os.Looper.getMainLooper(),android.os.Looper.myLooper());writes++
        })
        fun fixture(body: String)=NetworkClients.api(policy,ResourceCooldown()).newBuilder().addInterceptor{chain->
            Response.Builder().request(chain.request()).protocol(Protocol.HTTP_1_1).code(200).message("Fixture").body(body.toResponseBody()).build()
        }.build()
        val access=MusicAccess("a".repeat(64),"Fixture/1")
        kotlinx.coroutines.withContext(kotlinx.coroutines.Dispatchers.Main) {
            try{VkAudioClient(fixture("""{"error":{"error_code":14}}"""),observe={_,_->}).accountOwner(access);fail()}
            catch(e: MusicFailure){assertEquals(MusicError.CAPTCHA,e.code)}
        }
        assertTrue(policy.acknowledge())
        kotlinx.coroutines.withContext(kotlinx.coroutines.Dispatchers.Main) {
            try{VkDeviceAuthClient(fixture("<html>maintenance</html>"),observe={_,_->}).begin("fixture");fail()}
            catch(e: DeviceAuthFailure){assertEquals(DeviceAuthIssue.RESPONSE,e.issue)}
        }
        assertEquals(MusicError.AUTH_UNCERTAIN,policy.state.value.reason);assertTrue(writes>=4)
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
        ui.waitUntil(5_000){ui.onNodeWithText("Отмена").fetchSemanticsNode().config.getOrElse(SemanticsProperties.Focused){false}}
        ui.onNodeWithText("Отмена").assertIsFocused().performClick()
        assertEquals(0,acknowledged)
        ui.onNodeWithTag("downloads_safety_manage").performClick()
        ui.onNodeWithText("Подтверждаю").performClick();assertEquals(1,acknowledged)
    }
}
