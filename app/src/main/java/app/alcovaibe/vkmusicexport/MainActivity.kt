package app.alcovaibe.vkmusicexport

import app.alcovaibe.vkmusicexport.diagnostics.*
import android.os.Bundle
import android.os.Build
import android.view.View
import android.content.Intent
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.viewModels
import android.view.WindowInsetsController
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.res.vectorResource
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.platform.LocalContext

class MainActivity : ComponentActivity() {
    private var diagnosticDownX=0f
    private var diagnosticDownY=0f
    override fun dispatchTouchEvent(event: android.view.MotionEvent): Boolean {
        when(event.actionMasked) {
            android.view.MotionEvent.ACTION_DOWN->{diagnosticDownX=event.x;diagnosticDownY=event.y}
            android.view.MotionEvent.ACTION_UP->{
                val slop=android.view.ViewConfiguration.get(this).scaledTouchSlop
                Diagnostics.interaction(if(kotlin.math.abs(event.x-diagnosticDownX)>slop||kotlin.math.abs(event.y-diagnosticDownY)>slop)"gesture" else "tap")
            }
        }
        return super.dispatchTouchEvent(event)
    }
    override fun dispatchKeyEvent(event: android.view.KeyEvent): Boolean {
        if(event.action==android.view.KeyEvent.ACTION_UP)when(event.keyCode) {
            android.view.KeyEvent.KEYCODE_BACK->Diagnostics.interaction("back")
            android.view.KeyEvent.KEYCODE_ENTER,android.view.KeyEvent.KEYCODE_DPAD_CENTER->Diagnostics.interaction("confirm")
            android.view.KeyEvent.KEYCODE_MEDIA_PLAY_PAUSE,android.view.KeyEvent.KEYCODE_MEDIA_NEXT,android.view.KeyEvent.KEYCODE_MEDIA_PREVIOUS->Diagnostics.interaction("media_key")
        }
        return super.dispatchKeyEvent(event)
    }
    private val updates: app.alcovaibe.vkmusicexport.updates.UpdateViewModel by viewModels()
    private val nativeMusic: app.alcovaibe.vkmusicexport.music.NativeMusicViewModel by viewModels()
    private fun openNotification(intent: Intent?) {
        if(intent?.getBooleanExtra(app.alcovaibe.vkmusicexport.music.AudioExportRuntime.OPEN_EXTRA,false)==true) {
            app.alcovaibe.vkmusicexport.music.PlaybackRuntime.expanded.value=false
            nativeMusic.showDownloads();intent.removeExtra(app.alcovaibe.vkmusicexport.music.AudioExportRuntime.OPEN_EXTRA)
        }
        if(intent?.getBooleanExtra(app.alcovaibe.vkmusicexport.music.PlaybackRuntime.OPEN_EXTRA,false)==true) {
            nativeMusic.dismissDownloads()
            app.alcovaibe.vkmusicexport.music.PlaybackRuntime.expanded.value=true
            intent.removeExtra(app.alcovaibe.vkmusicexport.music.PlaybackRuntime.OPEN_EXTRA)
        }
        intent?.getStringExtra(app.alcovaibe.vkmusicexport.music.MaintenanceRuntime.OPEN_EXTRA)?.let{stage->
            app.alcovaibe.vkmusicexport.music.PlaybackRuntime.expanded.value=false
            nativeMusic.openMaintenanceNotification(stage);intent.removeExtra(app.alcovaibe.vkmusicexport.music.MaintenanceRuntime.OPEN_EXTRA)
        }
        if(intent?.getBooleanExtra(app.alcovaibe.vkmusicexport.music.DuplicateCheckRuntime.OPEN_EXTRA,false)==true){
            app.alcovaibe.vkmusicexport.music.PlaybackRuntime.expanded.value=false
            nativeMusic.openDuplicateNotification();intent.removeExtra(app.alcovaibe.vkmusicexport.music.DuplicateCheckRuntime.OPEN_EXTRA)
        }
    }
    private fun openSharedMusic(intent: Intent) {
        val text = when (intent.action) {
            Intent.ACTION_VIEW -> intent.dataString
            Intent.ACTION_SEND -> if (intent.type == "text/plain") intent.getCharSequenceExtra(Intent.EXTRA_TEXT) else null
            else -> null
        }
        text?.let { nativeMusic.openMusicLink(it, chooseApp = intent.action == Intent.ACTION_VIEW) }
    }
    override fun onNewIntent(intent: Intent){
        super.onNewIntent(intent)
        // Notifications are one-shot navigation events; the saved route owns restoration.
        openNotification(intent)
        openSharedMusic(intent)
    }
    override fun onResume(){super.onResume();nativeMusic.setForeground(true)}
    override fun onPause(){nativeMusic.setForeground(false);super.onPause()}
    override fun onStop(){nativeMusic.stopInBackground();super.onStop()}
    override fun onSaveInstanceState(outState: Bundle) {
        val route = nativeMusic.musicLink.value
        route.link?.url?.let { outState.putString("open_vk_music_link", it) }
        outState.putBoolean("choose_vk_music_app", route.awaitingChoice)
        super.onSaveInstanceState(outState)
    }
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        openNotification(intent)
        if (savedInstanceState == null) openSharedMusic(intent)
        else if (nativeMusic.musicLink.value.request == 0L)
            savedInstanceState.getString("open_vk_music_link")?.let {
                nativeMusic.openMusicLink(it, chooseApp = savedInstanceState.getBoolean("choose_vk_music_app"))
            }
        enableEdgeToEdge()
        setContent {
            SideEffect {
                if(Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
                    val lightBars = WindowInsetsController.APPEARANCE_LIGHT_STATUS_BARS or
                        WindowInsetsController.APPEARANCE_LIGHT_NAVIGATION_BARS
                    window.insetsController?.setSystemBarsAppearance(lightBars, lightBars)
                }else{
                    @Suppress("DEPRECATION")
                    window.decorView.systemUiVisibility = window.decorView.systemUiVisibility or
                        View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR or View.SYSTEM_UI_FLAG_LIGHT_NAVIGATION_BAR
                }
            }
            MusicTheme { MusicApp(updates.controller,nativeMusic) }
        }
    }
}

@Composable
internal fun MusicTheme(content: @Composable () -> Unit) {
    val colors = lightColorScheme(
        primary=Color(0xFF786859),onPrimary=Color.White,
        primaryContainer=Color(0xFFE9DFD3),onPrimaryContainer=Color(0xFF30271F),
        secondary=Color(0xFF756758),secondaryContainer=Color(0xFFE9E0D5),onSecondaryContainer=Color(0xFF382C21),
        tertiary=Color(0xFF327943),tertiaryContainer=Color(0xFFE5EBD9),onTertiaryContainer=Color(0xFF233B26),
        background=Color(0xFFF7F4EE),surface=Color.White,onBackground=Color(0xFF20211F),onSurface=Color(0xFF20211F),
        surfaceVariant=Color(0xFFEEEAE3),onSurfaceVariant=Color(0xFF62645D),outline=Color(0xFF89877F),outlineVariant=Color(0xFFD6CFC4),
        surfaceContainer=Color(0xFFF1EDE6),surfaceContainerLow=Color(0xFFFAF7F2),surfaceContainerHigh=Color(0xFFECE7DF),surfaceContainerHighest=Color(0xFFE8E3DB),
        error=Color(0xFFAD3229),errorContainer=Color(0xFFFFDAD6)
    )
    MaterialTheme(colorScheme = colors, shapes = Shapes(
        small = RoundedCornerShape(12.dp), medium = RoundedCornerShape(20.dp), large = RoundedCornerShape(28.dp)
    ), content = content)
}

@Composable
private fun MusicApp(updates: app.alcovaibe.vkmusicexport.updates.UpdateController,nativeMusic: app.alcovaibe.vkmusicexport.music.NativeMusicViewModel) {
    var updatesRequested by rememberSaveable{mutableStateOf(false)}
    val downloadsOpen by nativeMusic.downloadsOpen.collectAsState()
    val queueAccount by nativeMusic.queueAccount.collectAsState()
    val context=LocalContext.current
    app.alcovaibe.vkmusicexport.updates.HomeUpdateLifecycle(updates,!downloadsOpen)
    app.alcovaibe.vkmusicexport.music.NativeMusicPanel(nativeMusic,true,
        onDismiss={(context as? android.app.Activity)?.finish()},onUpdates={updatesRequested=true})
    app.alcovaibe.vkmusicexport.updates.UpdatePanel(updates,showSheet=!downloadsOpen,showButton=false,requested=updatesRequested,onDismiss={updatesRequested=false})
    queueAccount?.let{owner->AlertDialog(onDismissRequest=nativeMusic::dismissQueueAccount,
        title={Text("Привязать старую очередь?")},
        text={Text("В старой версии аккаунт очереди не сохранялся. Сейчас проверен аккаунт ВК $owner. Подтверди, что эта очередь принадлежит ему. Готовые файлы сохранятся.")},
        confirmButton={TextButton(onClick=nativeMusic::confirmQueueAccount){Text("Привязать и продолжить")}},
        dismissButton={TextButton(onClick=nativeMusic::dismissQueueAccount){Text("Отмена")}})}
}
