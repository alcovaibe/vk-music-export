package app.alcovaibe.vkmusicexport.music

import android.graphics.BitmapFactory
import androidx.activity.compose.BackHandler
import androidx.compose.animation.core.animate
import androidx.compose.animation.core.tween
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Add
import androidx.compose.material.icons.filled.Check
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.Share
import androidx.compose.foundation.ScrollState
import androidx.compose.foundation.gestures.awaitEachGesture
import androidx.compose.foundation.gestures.awaitFirstDown
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.*
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.graphics.vector.addPathNodes
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.input.pointer.PointerEventPass
import androidx.compose.ui.input.pointer.PointerType
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.input.pointer.positionChange
import androidx.compose.ui.input.pointer.util.VelocityTracker
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.platform.LocalViewConfiguration
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlinx.coroutines.Job
import kotlinx.coroutines.launch
import kotlin.math.abs

private fun playerIcon(name: String,path: String,filled: Boolean=false)=ImageVector.Builder(name,24.dp,24.dp,24f,24f).apply {
    addPath(addPathNodes(path),fill=if(filled)SolidColor(Color.Black)else null,
        stroke=if(filled)null else SolidColor(Color.Black),strokeLineWidth=1.8f)
}.build()
internal val PlayerPlayIcon=playerIcon("PlayMusic","M7 4 L21 12 L7 20 Z",true)
internal val PlayerNextIcon=playerIcon("NextMusic","M5 4 L17 12 L5 20 Z M18 4 H21 V20 H18 Z",true)
internal val PlayerPreviousIcon=playerIcon("PreviousMusic","M19 4 L7 12 L19 20 Z M3 4 H6 V20 H3 Z",true)
internal val PlayerShuffleIcon=playerIcon("ShuffleMusic","M3 5 H6 L18 19 H22 M18 15 L22 19 L18 23 M3 19 H6 L10 14 M14 10 L18 5 H22 M18 1 L22 5 L18 9")
internal val PlayerRepeatIcon=playerIcon("RepeatMusic","M4 11 V7 H21 M17 3 L21 7 L17 11 M20 13 V17 H3 M7 13 L3 17 L7 21")
internal val PlayerCollapseIcon=playerIcon("CollapsePlayer","M4 8 L12 16 L20 8")
internal val PlayerOnlineIcon=playerIcon("OnlineMusic","M2 8 Q12 -1 22 8 M5 12 Q12 5 19 12 M8 16 Q12 12 16 16 M11 20 H13")
internal val PlayerOfflineIcon=playerIcon("OfflineMusic","M5 2 H14 L20 8 V22 H5 Z M14 2 V8 H20 M9 16 L11 18 L16 13")

internal fun playbackTime(ms: Long): String {
    val seconds=ms.coerceAtLeast(0)/1000
    return if(seconds>=3600)"${seconds/3600}:${(seconds/60%60).toString().padStart(2,'0')}:${(seconds%60).toString().padStart(2,'0')}"
        else "${seconds/60}:${(seconds%60).toString().padStart(2,'0')}"
}
internal fun playbackSpokenTime(ms: Long): String {
    val seconds=ms.coerceAtLeast(0)/1000
    return if(seconds>=3600)"${seconds/3600} ч. ${seconds/60%60} мин. ${seconds%60} сек."
        else "${seconds/60} мин. ${seconds%60} сек."
}
@Composable
private fun PlayerArtwork(state: PlaybackState,modifier: Modifier) {
    val image=remember(state.artwork){state.artwork?.let{BitmapFactory.decodeByteArray(it,0,it.size)?.asImageBitmap()}}
    Surface(modifier=modifier,shape=RoundedCornerShape(22.dp),color=MaterialTheme.colorScheme.secondaryContainer) {
        Box(contentAlignment=Alignment.Center) {
            if(image!=null)Image(image,null,Modifier.fillMaxSize(),contentScale=ContentScale.Crop)
            else Icon(LibraryNoteIcon,null,Modifier.fillMaxSize(.3f),tint=MaterialTheme.colorScheme.primary.copy(alpha=.55f))
        }
    }
}
@Composable
internal fun PlaybackMiniPlayer(state: PlaybackState,onOpen:()->Unit) {
    val entry=state.current?:return;val context=LocalContext.current
    Surface(shape=RoundedCornerShape(16.dp),color=MaterialTheme.colorScheme.secondaryContainer,
        modifier=Modifier.fillMaxWidth().padding(horizontal=12.dp,vertical=5.dp).testTag("music_mini_player").clickable(onClickLabel="Открыть плеер",onClick=onOpen)) {
        Row(Modifier.padding(start=8.dp,end=4.dp,top=7.dp,bottom=7.dp),verticalAlignment=Alignment.CenterVertically,horizontalArrangement=Arrangement.spacedBy(10.dp)) {
            PlayerArtwork(state,Modifier.size(42.dp))
            Column(Modifier.weight(1f)) {
                Text(entry.track.displayTitle,style=MaterialTheme.typography.labelLarge,maxLines=1,overflow=TextOverflow.Ellipsis)
                Text(entry.track.artist,style=MaterialTheme.typography.bodySmall,maxLines=1,overflow=TextOverflow.Ellipsis)
            }
            if(state.buffering&&state.playWhenReady)CircularProgressIndicator(Modifier.size(20.dp),strokeWidth=2.dp)
            IconButton(onClick={PlaybackRuntime.toggle(context)},modifier=Modifier.testTag("mini_player_toggle")) {
                Icon(if(state.playWhenReady&&state.error==null)FriendPauseIcon else PlayerPlayIcon,if(state.playWhenReady&&state.error==null)"Пауза" else "Продолжить")
            }
            IconButton(onClick=if(state.playWhenReady)PlaybackRuntime::next else PlaybackRuntime::stop,
                enabled=!state.playWhenReady||state.next,modifier=Modifier.testTag("mini_player_next_or_close")) {
                Icon(if(state.playWhenReady)PlayerNextIcon else Icons.Default.Close,
                    if(state.playWhenReady)"Следующий трек" else "Закрыть мини-плеер")
            }
        }
    }
}

// Observe before children, but consume only an intentional downward, single-finger drag.
// Ordinary scrolling, taps and horizontal seeking keep their normal event handling.
@Composable
private fun Modifier.swipeDownToCollapse(scroll: ScrollState,onDismiss:()->Unit): Modifier {
    val dismiss by rememberUpdatedState(onDismiss)
    val scope=rememberCoroutineScope()
    val density=LocalDensity.current
    val slop=LocalViewConfiguration.current.touchSlop
    val threshold=with(density){80.dp.toPx()}
    val flickDistance=with(density){24.dp.toPx()}
    val flickVelocity=with(density){900.dp.toPx()}
    var offset by remember{mutableFloatStateOf(0f)}
    var settling by remember{mutableStateOf<Job?>(null)}
    var dismissing by remember{mutableStateOf(false)}
    return pointerInput(scroll,slop,threshold) {
        awaitEachGesture {
            val down=awaitFirstDown(requireUnconsumed=false,pass=PointerEventPass.Initial)
            var eligible=!dismissing&&scroll.value==0&&down.type==PointerType.Touch
            var dragging=false
            var released=false
            val velocity=VelocityTracker().apply{addPosition(down.uptimeMillis,down.position)}
            try {
                do {
                    val event=awaitPointerEvent(PointerEventPass.Initial)
                    val change=event.changes.firstOrNull{it.id==down.id}
                    if(change==null||event.changes.any{it.id!=down.id&&it.pressed})eligible=false
                    if(change!=null) {
                        // Compose represents ACTION_CANCEL as an already-consumed up event.
                        if(change.isConsumed)eligible=false
                        velocity.addPosition(change.uptimeMillis,change.position)
                        val distance=change.position-down.position
                        if(eligible&&!dragging) {
                            if(abs(distance.y)>slop||abs(distance.x)>slop) {
                                if(distance.y>slop&&distance.y>abs(distance.x)) {
                                    settling?.cancel();dragging=true
                                    offset=(distance.y-slop).coerceAtLeast(0f)
                                }else eligible=false
                            }
                        }else if(eligible&&dragging)offset=(offset+change.positionChange().y).coerceIn(0f,size.height.toFloat())
                        if(dragging)change.consume()
                    }
                }while(event.changes.any{it.pressed})
                released=true
                if(dragging) {
                    val collapse=eligible&&(offset>=threshold||(offset>=flickDistance&&velocity.calculateVelocity().y>=flickVelocity))
                    dismissing=collapse
                    settling=scope.launch {
                        animate(offset,if(collapse)size.height*.55f else 0f,animationSpec=tween(if(collapse)310 else 230)) {value,_->offset=value}
                        if(collapse)dismiss()
                    }
                }
            }finally {
                if(!released){settling?.cancel();offset=0f;dismissing=false}
            }
        }
    }.graphicsLayer{
        // The library and its mini-player stay composed beneath this overlay.
        // Until 20% of the screen the sheet follows the finger; then it shrinks
        // toward the mini-player positioned above bottom navigation.
        val h=size.height.coerceAtLeast(1f)
        val progress=(offset/h).coerceIn(0f,1f)
        val morph=((progress-.20f)/.35f).coerceIn(0f,1f)
        translationY=offset.coerceAtMost(h*.39f)
        scaleX=1f-.72f*morph
        scaleY=1f-.87f*morph
        alpha=1f-((morph-.84f)/.16f).coerceIn(0f,1f)
        clip=morph>0f
        shape=RoundedCornerShape(22.dp)
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
internal fun PlaybackScreen(state: PlaybackState,onDismiss:()->Unit,onDownload: (PlaybackEntry)->Unit,canDownload: Boolean,
    downloadNotice: String? = null, inLibrary: Boolean = false, canAdd: Boolean = false,
    onAdd: (PlaybackEntry) -> Unit = {}) {
    BackHandler(onBack=onDismiss)
    val context=LocalContext.current
    var queue by remember{mutableStateOf(false)}
    var seeking by remember(state.index){mutableStateOf<Float?>(null)}
    val current=state.current
    val scroll=rememberScrollState()
    Surface(color=MaterialTheme.colorScheme.background,modifier=Modifier.fillMaxSize().testTag("music_player").swipeDownToCollapse(scroll,onDismiss)) {
        BoxWithConstraints(Modifier.fillMaxSize().statusBarsPadding().navigationBarsPadding()) {
            val cover=minOf(maxWidth-32.dp,maxHeight*.43f)
            Column(Modifier.fillMaxSize().verticalScroll(scroll).testTag("player_content").padding(horizontal=16.dp),
                horizontalAlignment=Alignment.CenterHorizontally,verticalArrangement=Arrangement.spacedBy(14.dp)) {
                Row(Modifier.fillMaxWidth().heightIn(min=48.dp).testTag("player_header"),verticalAlignment=Alignment.CenterVertically) {
                    IconButton(onClick=onDismiss,modifier=Modifier.testTag("player_collapse")){Icon(PlayerCollapseIcon,"Свернуть плеер")}
                    Box(Modifier.weight(1f),contentAlignment=Alignment.Center){Text("Сейчас играет",fontWeight=FontWeight.Bold,style=MaterialTheme.typography.titleLarge)}
                    val link = current?.track?.let { VkMusicLinks.track(it.id, it.accessKey) }
                    if (link == null) Spacer(Modifier.size(48.dp))
                    else IconButton(onClick = { shareVkMusicLink(context, link.url) }, modifier = Modifier.testTag("player_share")) {
                        Icon(Icons.Default.Share, "Поделиться ссылкой на трек")
                    }
                }
                PlayerArtwork(state,Modifier.size(cover).testTag("player_artwork"))
                Column(Modifier.fillMaxWidth().padding(horizontal=3.dp),verticalArrangement=Arrangement.spacedBy(4.dp)) {
                    Text(current?.track?.displayTitle?:"Подготовка воспроизведения…",fontSize=25.sp,lineHeight=29.sp,fontWeight=FontWeight.Bold,
                        modifier=Modifier.testTag("player_title").semantics{heading()})
                    Text(current?.track?.artist.orEmpty(),fontSize=19.sp,color=MaterialTheme.colorScheme.onSurfaceVariant)
                    Text(current?.sourceLabel.orEmpty(),style=MaterialTheme.typography.bodyMedium,color=MaterialTheme.colorScheme.onSurfaceVariant,maxLines=2,overflow=TextOverflow.Ellipsis)
                }
                Column(Modifier.fillMaxWidth()) {
                    val duration=state.durationMs.coerceAtLeast(1)
                    val position=(seeking?:state.positionMs.toFloat()).coerceIn(0f,duration.toFloat())
                    val sliderState=key(state.index,duration) {
                        rememberSliderState(value=position,trackRange=0f..duration.toFloat())
                    }
                    SideEffect { sliderState.value=position }
                    Slider(state=sliderState,
                        onValueChange={sliderState.value=it;seeking=it},
                        onValueChangeFinished={seeking?.let{PlaybackRuntime.seek(it.toLong())};seeking=null},
                        enabled=state.seekable,modifier=Modifier.fillMaxWidth().testTag("player_seek").semantics {
                            contentDescription="Позиция воспроизведения"
                            stateDescription="${playbackSpokenTime(seeking?.toLong()?:state.positionMs)} из ${playbackSpokenTime(state.durationMs)}"
                        },
                        thumb={Box(Modifier.size(14.dp).background(if(state.seekable)MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.outlineVariant,CircleShape))},
                        track={
                            val fraction=(it.value/duration.toFloat()).coerceIn(0f,1f)
                            Box(Modifier.fillMaxWidth().height(4.dp).clip(CircleShape).background(MaterialTheme.colorScheme.outlineVariant)) {
                                Box(Modifier.fillMaxWidth(fraction).fillMaxHeight().background(MaterialTheme.colorScheme.primary))
                            }
                        })
                    Row(Modifier.fillMaxWidth(),horizontalArrangement=Arrangement.SpaceBetween) {
                        Text(playbackTime(seeking?.toLong()?:state.positionMs),color=MaterialTheme.colorScheme.onSurfaceVariant)
                        Text(playbackTime(state.durationMs),color=MaterialTheme.colorScheme.onSurfaceVariant)
                    }
                }
                Row(Modifier.fillMaxWidth(),horizontalArrangement=Arrangement.SpaceBetween,verticalAlignment=Alignment.CenterVertically) {
                    IconButton(onClick = { current?.let(onAdd) }, enabled = canAdd && !inLibrary,
                        modifier = Modifier.testTag("player_add")) {
                        Icon(if (inLibrary) Icons.Default.Check else Icons.Default.Add,
                            if (inLibrary) "В «Моей музыке»" else "Добавить в «Мою музыку»",
                            tint = if (inLibrary) MaterialTheme.colorScheme.primary else LocalContentColor.current)
                    }
                    IconButton(onClick=PlaybackRuntime::previous,enabled=state.previous,modifier=Modifier.testTag("player_previous")){Icon(PlayerPreviousIcon,"Предыдущий трек",Modifier.size(30.dp))}
                    FilledIconButton(onClick={PlaybackRuntime.toggle(context)},enabled=current!=null,shape=CircleShape,modifier=Modifier.size(72.dp).testTag("player_toggle").semantics{contentDescription=if(state.playWhenReady&&state.error==null)"Пауза" else "Воспроизвести"}) {
                        if(state.buffering&&state.playWhenReady)CircularProgressIndicator(Modifier.size(32.dp),color=MaterialTheme.colorScheme.onPrimary,strokeWidth=2.dp)
                        else Icon(if(state.playWhenReady&&state.error==null)FriendPauseIcon else PlayerPlayIcon,null,Modifier.size(35.dp))
                    }
                    IconButton(onClick=PlaybackRuntime::next,enabled=state.next,modifier=Modifier.testTag("player_next")){Icon(PlayerNextIcon,"Следующий трек",Modifier.size(30.dp))}
                    val mode = QueueMode.from(state.shuffle, state.repeat)
                    val active = mode != QueueMode.ORDERED
                    IconButton(onClick = PlaybackRuntime::cycleMode, enabled = current != null,
                        modifier = Modifier.background(if (active) MaterialTheme.colorScheme.secondaryContainer else Color.Transparent, CircleShape)
                            .testTag("player_repeat").semantics { stateDescription = mode.label }) {
                        Box(contentAlignment = Alignment.Center) {
                            Icon(if (mode == QueueMode.SHUFFLE) PlayerShuffleIcon else PlayerRepeatIcon,
                                "Включить: ${mode.next().label}", tint = if (active) MaterialTheme.colorScheme.primary else LocalContentColor.current)
                            if (mode == QueueMode.REPEAT_ONE) Text("1", fontSize = 9.sp, fontWeight = FontWeight.Bold)
                        }
                    }
                }
                Row(Modifier.fillMaxWidth().padding(top=7.dp),horizontalArrangement=Arrangement.spacedBy(8.dp)) {
                    FilledTonalButton(onClick={queue=true},shape=RoundedCornerShape(14.dp),contentPadding=PaddingValues(horizontal=8.dp,vertical=12.dp),
                        enabled=current!=null,modifier=Modifier.weight(1f).testTag("player_queue")) {
                        Icon(FriendQueueIcon,null,Modifier.size(20.dp));Spacer(Modifier.width(8.dp));Text("Очередь")
                    }
                    FilledTonalButton(onClick={current?.let(onDownload)},enabled=current?.offline==false&&current.download!=null&&canDownload,
                        shape=RoundedCornerShape(14.dp),contentPadding=PaddingValues(horizontal=8.dp,vertical=12.dp),modifier=Modifier.weight(1f).testTag("player_download")) {
                        Icon(if(current?.offline==true)PlayerOfflineIcon else DownloadIcon,null,Modifier.size(20.dp));Spacer(Modifier.width(8.dp));Text(if(current?.offline==true)"Сохранено" else "Скачать")
                    }
                }
                downloadNotice?.let {
                    Text(it, color = MaterialTheme.colorScheme.error, style = MaterialTheme.typography.bodySmall,
                        modifier = Modifier.fillMaxWidth().testTag("player_download_error"))
                }
                state.error?.let{Text(it,color=MaterialTheme.colorScheme.error,style=MaterialTheme.typography.bodySmall,modifier=Modifier.fillMaxWidth().testTag("player_error"))}
                state.historyError?.let{Text(it,color=MaterialTheme.colorScheme.error,style=MaterialTheme.typography.bodySmall,modifier=Modifier.fillMaxWidth().testTag("player_history_error"))}
                Row(Modifier.padding(top=3.dp,bottom=18.dp).testTag("player_connection"),verticalAlignment=Alignment.CenterVertically,horizontalArrangement=Arrangement.spacedBy(7.dp)) {
                    Icon(if(current?.offline==true)PlayerOfflineIcon else PlayerOnlineIcon,null,Modifier.size(20.dp),tint=MaterialTheme.colorScheme.onSurfaceVariant)
                    Text(if(current?.offline==true)"Офлайн" else "Онлайн",color=MaterialTheme.colorScheme.onSurfaceVariant)
                }
            }
        }
    }
    if(queue)ModalBottomSheet(dragHandle=null,onDismissRequest={queue=false}) {
        Column(Modifier.fillMaxWidth().padding(top=16.dp).padding(horizontal=16.dp)) {
            Text("Очередь воспроизведения",style=MaterialTheme.typography.titleLarge,fontWeight=FontWeight.Bold)
            Text(QueueMode.from(state.shuffle, state.repeat).label,color=MaterialTheme.colorScheme.onSurfaceVariant)
            LazyColumn(Modifier.fillMaxWidth().heightIn(max=440.dp).testTag("playback_queue_list"),contentPadding=PaddingValues(vertical=12.dp),verticalArrangement=Arrangement.spacedBy(6.dp)) {
                itemsIndexed(state.order.ifEmpty{state.entries.indices.toList()},key={_,index->index}) {_,index->
                    val entry=state.entries[index]
                    Surface(onClick={PlaybackRuntime.playIndex(index);queue=false},shape=RoundedCornerShape(14.dp),
                        color=if(index==state.index)MaterialTheme.colorScheme.secondaryContainer else MaterialTheme.colorScheme.surfaceVariant,
                        modifier=Modifier.fillMaxWidth().testTag("playback_queue_$index")) {
                        Column(Modifier.padding(12.dp)) {
                            Text(entry.track.displayTitle,fontWeight=if(index==state.index)FontWeight.Bold else FontWeight.Normal)
                            Text(entry.track.artist,style=MaterialTheme.typography.bodySmall,color=MaterialTheme.colorScheme.onSurfaceVariant)
                        }
                    }
                }
            }
        }
    }
}
