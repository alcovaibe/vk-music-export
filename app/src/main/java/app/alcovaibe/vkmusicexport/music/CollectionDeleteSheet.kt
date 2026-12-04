package app.alcovaibe.vkmusicexport.music

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.*
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.unit.dp

@OptIn(ExperimentalMaterial3Api::class)
@Composable
internal fun CollectionDeleteSheet(list: NativePlaylist,busy: Boolean,onDismiss: ()->Unit,onConfirm: ()->Unit) {
    val type=when(list.kind){
        PlaylistKind.PLAYLIST->"плейлист"
        PlaylistKind.ALBUM->"альбом"
        PlaylistKind.UNKNOWN->"подборку"
    }
    ModalBottomSheet(dragHandle=null,onDismissRequest=onDismiss,
        sheetState=rememberModalBottomSheetState(skipPartiallyExpanded=true)) {
        Column(Modifier.fillMaxWidth().padding(top=16.dp).padding(horizontal=24.dp).padding(bottom=24.dp)
            .testTag("collection_delete_sheet"),verticalArrangement=Arrangement.spacedBy(12.dp)) {
            Column(Modifier.heightIn(max=300.dp).verticalScroll(rememberScrollState()),
                verticalArrangement=Arrangement.spacedBy(8.dp)) {
                Text("Удалить $type?",style=MaterialTheme.typography.titleLarge)
                Text(list.title,style=MaterialTheme.typography.bodyLarge)
                Text("Подборка будет удалена из ВК. Сохранённые на устройстве аудиофайлы останутся.",
                    style=MaterialTheme.typography.bodyMedium,color=MaterialTheme.colorScheme.onSurfaceVariant)
            }
            OutlinedButton(onClick=onConfirm,enabled=!busy,modifier=Modifier.fillMaxWidth().heightIn(min=48.dp)
                .testTag("collection_delete_confirm"),
                border=BorderStroke(1.dp,MaterialTheme.colorScheme.error),
                colors=ButtonDefaults.outlinedButtonColors(contentColor=MaterialTheme.colorScheme.error)) {Text("Удалить")}
            TextButton(onClick=onDismiss,modifier=Modifier.fillMaxWidth().heightIn(min=48.dp)
                .testTag("collection_delete_cancel")) {Text("Отмена")}
        }
    }
}
