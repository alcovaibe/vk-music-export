package app.alcovaibe.vkmusicexport

import androidx.compose.foundation.layout.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.testTag
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext

/** Bundled offline documents use the same full-screen layout. */
@Composable
internal fun LegalInformationPage(title: String,page: String,tag: String,onBack: ()->Unit) {
    val context=LocalContext.current
    val text by produceState("Загрузка…",page) {
        value=withContext(Dispatchers.IO){runCatching {
            context.assets.open("legal/$page.txt").bufferedReader().use{it.readText()}
        }.getOrDefault("Не удалось прочитать документ. Он также доступен в репозитории alcovaibe/vk-music-export.")}
    }
    AppPage(title,onBack,tag=tag) {
        Text(text,Modifier.fillMaxWidth().testTag("legal_document_text"),
            style=MaterialTheme.typography.bodySmall)
    }
}
