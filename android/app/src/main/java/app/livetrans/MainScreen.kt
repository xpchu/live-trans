package app.livetrans

import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.widget.Toast
import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.background
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.List
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.ContentCopy
import androidx.compose.material.icons.filled.Delete
import androidx.compose.material.icons.filled.Edit
import androidx.compose.material.icons.filled.EditNote
import androidx.compose.material.icons.filled.Mic
import androidx.compose.material.icons.filled.MoreVert
import androidx.compose.material.icons.filled.PictureInPictureAlt
import androidx.compose.material.icons.filled.Settings
import androidx.compose.material.icons.filled.Stop
import androidx.compose.material.icons.filled.Translate
import androidx.compose.material.icons.filled.Warning
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.DrawerValue
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.ModalDrawerSheet
import androidx.compose.material3.ModalNavigationDrawer
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBar
import androidx.compose.material3.TopAppBarDefaults
import androidx.compose.material3.darkColorScheme
import androidx.compose.material3.rememberDrawerState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.draw.drawWithContent
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlinx.coroutines.launch
import org.json.JSONObject
import java.text.DateFormat
import java.util.Date

@Composable
fun LiveTransTheme(content: @Composable () -> Unit) {
    MaterialTheme(colorScheme = darkColorScheme(primary = Color(0xFF6E9BFF), secondary = Color(0xFF9FB4E0)), content = content)
}

fun copyText(context: Context, text: String) {
    context.getSystemService(ClipboardManager::class.java).setPrimaryClip(ClipData.newPlainText("LiveTrans", text))
    Toast.makeText(context, tr("已拷贝", "Copied"), Toast.LENGTH_SHORT).show()
}

/** Sessions in a drawer, the subtitles of the one on screen, and Start/Stop with the translation switch. */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun MainScreen(onStartStop: () -> Unit, onSettings: () -> Unit, onOverlay: () -> Unit) {
    val drawer = rememberDrawerState(DrawerValue.Closed)
    val scope = rememberCoroutineScope()
    val sessions by Model.sessions.collectAsState()
    val current by Model.current.collectAsState()
    val status by Model.status.collectAsState()
    val settings by Model.settings.collectAsState()
    val context = LocalContext.current
    var menu by remember { mutableStateOf(false) }
    var confirmDownload by remember { mutableStateOf<JSONObject?>(null) }
    val title = sessions.firstOrNull { it.id == current }?.title ?: tr("新会话", "New Session")

    ModalNavigationDrawer(
        drawerState = drawer,
        drawerContent = {
            ModalDrawerSheet {
                SessionList(sessions, current, Model.listeningSession.collectAsState().value) { scope.launch { drawer.close() } }
            }
        },
    ) {
        Scaffold(
            topBar = {
                TopAppBar(
                    title = { Text(title, maxLines = 1, overflow = TextOverflow.Ellipsis) },
                    navigationIcon = {
                        IconButton(onClick = { scope.launch { drawer.open() } }) {
                            Icon(Icons.AutoMirrored.Filled.List, tr("会话", "Sessions"))
                        }
                    },
                    actions = {
                        IconButton(onClick = { Model.command("newSession") }) { Icon(Icons.Filled.EditNote, tr("新会话", "New Session")) }
                        val overlayOn = settings.overlay.optBoolean("visible", true)
                        IconButton(onClick = onOverlay) {
                            Icon(
                                Icons.Filled.PictureInPictureAlt,
                                tr("悬浮字幕", "Floating Subtitles"),
                                tint = if (overlayOn) MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                        }
                        IconButton(onClick = { menu = true }) { Icon(Icons.Filled.MoreVert, tr("更多", "More")) }
                        DropdownMenu(expanded = menu, onDismissRequest = { menu = false }) {
                            DropdownMenuItem(
                                text = { Text(tr("复制全部字幕", "Copy All Subtitles")) },
                                leadingIcon = { Icon(Icons.Filled.ContentCopy, null) },
                                onClick = {
                                    menu = false
                                    copyText(context, Model.command("sessionText", JSONObject().put("id", current)).optString("text"))
                                },
                            )
                            DropdownMenuItem(
                                text = { Text(tr("设置", "Settings")) },
                                leadingIcon = { Icon(Icons.Filled.Settings, null) },
                                onClick = { menu = false; onSettings() },
                            )
                        }
                    },
                    colors = TopAppBarDefaults.topAppBarColors(containerColor = Color.Black),
                )
            },
            containerColor = Color.Black,
        ) { padding ->
            Column(Modifier.padding(padding).fillMaxSize()) {
                status.notice?.let { NoticeBar(it) }
                Box(Modifier.weight(1f)) { Transcript() }
                Controls(status, settings.translate) {
                    // The first start downloads the speech model: say how big it is first.
                    val model = Model.asrModels.value.firstOrNull { it.optString("id") == settings.asrSize }
                    if (status.idle && model != null && !model.optBoolean("present")) confirmDownload = model else onStartStop()
                }
            }
        }
    }

    confirmDownload?.let { model ->
        AlertDialog(
            onDismissRequest = { confirmDownload = null },
            title = { Text(tr("下载语音模型？", "Download the Speech Model?")) },
            text = {
                val size = "%.1f GB".format(model.optLong("bytes") / 1e9)
                Text(
                    tr(
                        "第一次使用要下载 ${model.optString("name")}（$size），之后可以离线识别。建议连接 Wi-Fi。",
                        "The first time, ${model.optString("name")} ($size) is downloaded; after that recognition works offline. Wi-Fi is recommended.",
                    ),
                )
            },
            confirmButton = { TextButton(onClick = { confirmDownload = null; onStartStop() }) { Text(tr("下载", "Download")) } },
            dismissButton = { TextButton(onClick = { confirmDownload = null }) { Text(tr("取消", "Cancel")) } },
        )
    }
}

@Composable
private fun NoticeBar(notice: String) {
    Row(
        Modifier.fillMaxWidth().background(Color(0xFF2A2A2E)).padding(12.dp),
        verticalAlignment = Alignment.Top,
    ) {
        Icon(Icons.Filled.Warning, null, tint = Color(0xFFFFD54F), modifier = Modifier.size(20.dp))
        Spacer(Modifier.width(8.dp))
        Text(notice, Modifier.weight(1f), fontSize = 14.sp)
        IconButton(onClick = { Model.command("dismissNotice") }, modifier = Modifier.size(24.dp)) {
            Icon(Icons.Filled.Close, tr("关闭提示", "Dismiss"))
        }
    }
}

/** The subtitles of the session on screen, with the sentence still being spoken at the end. */
@OptIn(ExperimentalFoundationApi::class)
@Composable
private fun Transcript() {
    val rows by Model.rows.collectAsState()
    val notice = Model.status.collectAsState().value.notice
    val live by Model.live.collectAsState()
    val settings by Model.settings.collectAsState()
    val current by Model.current.collectAsState()
    val context = LocalContext.current
    val list = rememberLazyListState()
    val count = rows.size + if (live.source.isNotEmpty()) 1 else 0
    // Keeps the newest subtitle in view, unless the person has scrolled up to read.
    LaunchedEffect(count, live.source, live.translation, current, notice) {
        if (count > 0) {
            val last = list.layoutInfo.visibleItemsInfo.lastOrNull()?.index ?: 0
            if (last >= count - 2 || list.firstVisibleItemIndex == 0) list.scrollToItem(count + 1) // after the spacers around the rows
        }
    }
    if (count == 0) {
        Box(Modifier.fillMaxSize().padding(32.dp), contentAlignment = Alignment.Center) {
            Text(
                tr("点下方按钮开始，把手机放在说话的人附近。", "Tap the button below and keep the phone near whoever is speaking."),
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                textAlign = TextAlign.Center,
            )
        }
        return
    }
    LazyColumn(state = list, modifier = Modifier.fillMaxSize().padding(horizontal = 16.dp), verticalArrangement = Arrangement.spacedBy(18.dp)) {
        item { Spacer(Modifier.height(4.dp)) }
        items(rows, key = { it.id }) { row ->
            SubtitleRow(row.source, row.translation, row.translating && row.translation.isEmpty(), settings.showSource) {
                copyText(context, if (row.translation.isEmpty()) row.source else "${row.source}\n\n${row.translation}")
            }
        }
        if (live.source.isNotEmpty()) {
            item(key = "live") {
                Box(Modifier.alpha(0.8f)) { SubtitleRow(live.source, live.translation, false, settings.showSource) {} }
            }
        }
        item { Spacer(Modifier.height(8.dp)) }
    }
}

@OptIn(ExperimentalFoundationApi::class)
@Composable
private fun SubtitleRow(source: String, translation: String, waiting: Boolean, showSource: Boolean, onLongPress: () -> Unit) {
    Column(Modifier.fillMaxWidth().combinedClickable(onClick = {}, onLongClick = onLongPress)) {
        if (showSource || translation.isEmpty()) {
            Text(source, fontSize = 15.sp, color = MaterialTheme.colorScheme.onSurfaceVariant)
        }
        if (translation.isNotEmpty()) {
            Text(translation, fontSize = 20.sp, fontWeight = FontWeight.Medium, color = Color.White)
        } else if (waiting) {
            CircularProgressIndicator(Modifier.padding(top = 4.dp).size(14.dp), strokeWidth = 2.dp)
        }
    }
}

/** Progress while getting ready, the translation switch and the Start button. */
@Composable
private fun Controls(status: Status, translate: Boolean, onStartStop: () -> Unit) {
    val local by Model.deviceTranslation.collectAsState()
    Column(Modifier.fillMaxWidth().navigationBarsPadding().padding(16.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
        status.task?.let { message ->
            Text(message, fontSize = 13.sp, color = MaterialTheme.colorScheme.onSurfaceVariant)
            status.progress?.let { LinearProgressIndicator(progress = { it.toFloat() }, modifier = Modifier.fillMaxWidth()) }
                ?: LinearProgressIndicator(Modifier.fillMaxWidth())
        }
        local?.let { Text(it, fontSize = 13.sp, color = MaterialTheme.colorScheme.onSurfaceVariant) }
        if (status.listening) {
            status.device?.let { Text(tr("识别运行在 ", "Recognizing on ") + deviceLabel(it), fontSize = 12.sp, color = MaterialTheme.colorScheme.onSurfaceVariant) }
        }
        Row(horizontalArrangement = Arrangement.spacedBy(10.dp), verticalAlignment = Alignment.CenterVertically) {
            TranslateSwitch(translate)
            val listening = status.listening
            Button(
                onClick = onStartStop,
                // Not while Settings is downloading the model on its own.
                enabled = !(status.idle && status.task != null),
                modifier = Modifier.weight(1f).height(52.dp),
                colors = if (listening) ButtonDefaults.buttonColors(containerColor = Color(0xFFE5484D), contentColor = Color.White) else ButtonDefaults.buttonColors(),
            ) {
                Icon(if (listening) Icons.Filled.Stop else Icons.Filled.Mic, null)
                Spacer(Modifier.width(8.dp))
                Text(
                    when (status.state) {
                        "listening" -> tr("停止", "Stop")
                        "loading" -> tr("准备中…（点按取消）", "Getting Ready… (tap to cancel)")
                        else -> tr("开始听", "Start Listening")
                    },
                    fontSize = 17.sp,
                )
            }
        }
    }
}

/** Transcribing only, or translating as well. It also works in the middle of listening. */
@Composable
private fun TranslateSwitch(on: Boolean) {
    OutlinedButton(
        onClick = { Model.command("setTranslate", JSONObject().put("on", !on)) },
        modifier = Modifier.height(52.dp),
        colors = ButtonDefaults.outlinedButtonColors(contentColor = if (on) MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.onSurfaceVariant),
    ) {
        val strike = MaterialTheme.colorScheme.onSurfaceVariant
        Icon(
            Icons.Filled.Translate,
            if (on) tr("翻译：开", "Translation: on") else tr("翻译：关，只显示原文", "Translation: off, original text only"),
            // A line through the symbol when translation is off.
            modifier = Modifier.drawWithContent {
                drawContent()
                if (!on) drawLine(strike, Offset(0f, size.height), Offset(size.width, 0f), strokeWidth = 2.dp.toPx())
            },
        )
    }
}

@Composable
private fun SessionList(sessions: List<SessionSummary>, current: String, listening: String?, close: () -> Unit) {
    var renaming by remember { mutableStateOf<SessionSummary?>(null) }
    Column(Modifier.padding(vertical = 12.dp)) {
        Row(Modifier.padding(horizontal = 20.dp, vertical = 8.dp), verticalAlignment = Alignment.CenterVertically) {
            Text(tr("会话", "Sessions"), fontSize = 22.sp, fontWeight = FontWeight.SemiBold, modifier = Modifier.weight(1f))
            IconButton(onClick = { Model.command("newSession"); close() }) { Icon(Icons.Filled.EditNote, tr("新会话", "New Session")) }
        }
        HorizontalDivider()
        LazyColumn {
            items(sessions, key = { it.id }) { session ->
                var menu by remember { mutableStateOf(false) }
                val selected = session.id.equals(current, ignoreCase = true)
                Row(
                    Modifier
                        .fillMaxWidth()
                        .background(if (selected) MaterialTheme.colorScheme.secondaryContainer else Color.Transparent)
                        .combinedClickableCompat(
                            onClick = { Model.command("openSession", JSONObject().put("id", session.id)); close() },
                            onLongClick = { menu = true },
                        )
                        .padding(horizontal = 20.dp, vertical = 12.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Column(Modifier.weight(1f)) {
                        Text(session.title ?: tr("新会话", "New Session"), maxLines = 1, overflow = TextOverflow.Ellipsis, fontSize = 16.sp)
                        val date = DateFormat.getDateTimeInstance(DateFormat.SHORT, DateFormat.SHORT).format(Date((session.updatedAt * 1000).toLong()))
                        val extra = if (session.id.equals(listening, ignoreCase = true)) " · " + tr("正在听", "Listening") else ""
                        Text("$date · ${session.count}$extra", fontSize = 12.sp, color = MaterialTheme.colorScheme.onSurfaceVariant)
                    }
                    Box {
                        IconButton(onClick = { menu = true }) { Icon(Icons.Filled.MoreVert, tr("更多", "More")) }
                        DropdownMenu(expanded = menu, onDismissRequest = { menu = false }) {
                            DropdownMenuItem(
                                text = { Text(tr("重命名", "Rename")) },
                                leadingIcon = { Icon(Icons.Filled.Edit, null) },
                                onClick = { menu = false; renaming = session },
                            )
                            DropdownMenuItem(
                                text = { Text(tr("删除", "Delete")) },
                                leadingIcon = { Icon(Icons.Filled.Delete, null) },
                                onClick = { menu = false; Model.command("deleteSession", JSONObject().put("id", session.id)) },
                            )
                        }
                    }
                }
            }
        }
    }
    renaming?.let { session ->
        var name by remember(session.id) { mutableStateOf(session.title ?: "") }
        AlertDialog(
            onDismissRequest = { renaming = null },
            title = { Text(tr("重命名会话", "Rename Session")) },
            text = { OutlinedTextField(name, { name = it }, label = { Text(tr("名称", "Name")) }, singleLine = true) },
            confirmButton = {
                TextButton(onClick = {
                    Model.command("renameSession", JSONObject().put("id", session.id).put("title", name))
                    renaming = null
                }) { Text(tr("保存", "Save")) }
            },
            dismissButton = { TextButton(onClick = { renaming = null }) { Text(tr("取消", "Cancel")) } },
        )
    }
}

@OptIn(ExperimentalFoundationApi::class)
private fun Modifier.combinedClickableCompat(onClick: () -> Unit, onLongClick: () -> Unit) =
    this.combinedClickable(onClick = onClick, onLongClick = onLongClick)
