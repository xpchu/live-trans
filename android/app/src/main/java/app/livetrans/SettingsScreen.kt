package app.livetrans

import androidx.compose.foundation.clickable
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
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Slider
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlinx.coroutines.launch
import org.json.JSONObject

// The choices, with the values desktop/core/src/settings.rs accepts.
private val sourceLanguages = listOf(
    "" to ("自动检测" to "Detect"), "English" to ("English" to "English"), "Chinese" to ("中文" to "Chinese"),
    "Japanese" to ("日本語" to "Japanese"), "Korean" to ("한국어" to "Korean"), "French" to ("Français" to "French"),
    "German" to ("Deutsch" to "German"), "Spanish" to ("Español" to "Spanish"), "Russian" to ("Русский" to "Russian"),
)
private val targetLanguages = listOf(
    "Simplified Chinese" to ("简体中文" to "Simplified Chinese"), "Traditional Chinese" to ("繁體中文" to "Traditional Chinese"),
    "English" to ("English" to "English"), "Japanese" to ("日本語" to "Japanese"), "Korean" to ("한국어" to "Korean"),
    "French" to ("Français" to "French"), "German" to ("Deutsch" to "German"), "Spanish" to ("Español" to "Spanish"),
)

private fun label(choices: List<Pair<String, Pair<String, String>>>, value: String) =
    choices.firstOrNull { it.first == value }?.second?.let { tr(it.first, it.second) } ?: value

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun SettingsScreen(onClose: () -> Unit, activity: MainActivity) {
    val settings by Model.settings.collectAsState()
    val status by Model.status.collectAsState()
    Scaffold(
        topBar = {
            TopAppBar(
                title = { Text(tr("设置", "Settings")) },
                navigationIcon = { IconButton(onClick = onClose) { Icon(Icons.AutoMirrored.Filled.ArrowBack, tr("返回", "Back")) } },
            )
        },
    ) { padding ->
        Column(
            Modifier.padding(padding).fillMaxSize().verticalScroll(rememberScrollState()).navigationBarsPadding().padding(horizontal = 20.dp),
            verticalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            Section(tr("语音识别", "Speech Recognition"))
            SpeechModels(settings, status)
            ComputeChoice()
            Choice(
                tr("说话的语言", "Spoken Language"),
                sourceLanguages.map { it.first to label(sourceLanguages, it.first) },
                settings.string("source_language"),
            ) { Model.update("source_language", it) }
            Choice(
                tr("听什么", "Listen To"),
                listOf(
                    "mic" to tr("麦克风", "Microphone"),
                    "computer" to tr("其他应用的声音", "Other apps' sound"),
                    "both" to tr("麦克风和其他应用的声音", "Microphone and other apps"),
                ),
                settings.audioSource,
            ) { Model.update("audio_source", it) }
            if (settings.audioSource != "mic") {
                Hint(
                    tr(
                        "其他应用的声音通过系统的“录制屏幕”授权获取（Android 10 起），每次开始都会询问。通话和禁止录制的应用听不到。",
                        "Other apps' sound comes through the system's screen-recording consent (Android 10 and later), asked each time listening starts. Calls and apps that forbid capture can't be heard.",
                    ),
                )
            }

            Section(tr("翻译", "Translation"))
            Toggle(tr("翻译字幕", "Translate Subtitles"), settings.translate) { Model.command("setTranslate", JSONObject().put("on", it)) }
            Choice(
                tr("翻译成", "Translate Into"),
                targetLanguages.map { it.first to label(targetLanguages, it.first) },
                settings.string("target_language"),
            ) { Model.update("target_language", it) }
            Toggle(tr("翻译还没说完的句子", "Translate Unfinished Sentences"), settings.bool("live_translate", true)) { Model.update("live_translate", it) }
            Choice(
                tr("翻译服务", "Service"),
                listOf("claude" to "Claude", "openai" to tr("OpenAI 兼容接口", "OpenAI-compatible"), "local" to tr("本机翻译（离线）", "On-Device (Offline)")),
                settings.provider,
            ) { Model.update("provider", it) }
            when (settings.provider) {
                "claude" -> ClaudeSettings(settings)
                "openai" -> OpenAISettings(settings)
                else -> DeviceTranslationSettings(settings)
            }
            if (settings.provider != "local") {
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    OutlinedButton(onClick = { Model.command("testService") }) { Text(tr("测试", "Test")) }
                }
            }
            if (status.serviceStatus.isNotEmpty()) Hint(status.serviceStatus)

            Section(tr("悬浮字幕", "Floating Subtitles"))
            val overlay = settings.overlay
            Toggle(tr("听的时候在其他应用上显示字幕", "Show subtitles over other apps while listening"), overlay.optBoolean("visible", true)) {
                if (it && !Overlay.permitted()) activity.requestOverlayPermission()
                Model.updateOverlay("visible", it)
            }
            if (!Overlay.permitted()) {
                Hint(tr("需要“显示在其他应用的上层”权限。", "Needs the “Display over other apps” permission."))
                TextButton(onClick = { activity.requestOverlayPermission() }) { Text(tr("去允许", "Allow")) }
            }
            var opacity by remember(overlay.optDouble("opacity", 0.65)) { mutableFloatStateOf(overlay.optDouble("opacity", 0.65).toFloat()) }
            Text(tr("背景不透明度", "Background Opacity") + " ${(opacity * 100).toInt()}%", fontSize = 15.sp)
            Slider(opacity, { opacity = it }, onValueChangeFinished = { Model.updateOverlay("opacity", opacity.toDouble()) })
            Choice(tr("字号", "Text Size"), listOf(20, 24, 28, 34, 42).map { "$it" to "$it" }, "${overlay.optInt("font_size", 28)}") {
                Model.updateOverlay("font_size", it.toInt())
            }
            Choice(
                tr("译文颜色", "Translation Color"),
                listOf("white" to tr("白色", "White"), "yellow" to tr("黄色", "Yellow"), "cyan" to tr("青色", "Cyan"), "green" to tr("绿色", "Green")),
                overlay.optString("color", "white"),
            ) { Model.updateOverlay("color", it) }
            Toggle(tr("显示原文", "Show Original Text"), overlay.optBoolean("show_source", true)) { Model.updateOverlay("show_source", it) }

            Section(tr("其他", "Other"))
            val defaultMirror by Model.defaultMirror.collectAsState()
            val mirror = if (settings.json.isNull("use_mirror")) defaultMirror else settings.bool("use_mirror")
            Toggle(tr("从 hf-mirror.com 下载模型", "Download models from hf-mirror.com"), mirror) { Model.update("use_mirror", it) }
            Choice(
                tr("界面语言", "Interface Language"),
                listOf("auto" to tr("跟随系统", "System"), "zh" to "中文", "en" to "English"),
                settings.string("ui_language", "auto"),
            ) { Model.update("ui_language", it) }
            Hint("LiveTrans ${Model.version.collectAsState().value} · Qwen3-ASR · llama.cpp b12143")
            Spacer(Modifier.height(24.dp))
        }
    }
}

@Composable
private fun SpeechModels(settings: Settings, status: Status) {
    val models by Model.asrModels.collectAsState()
    for (model in models) {
        val id = model.optString("id")
        val selected = settings.asrSize == id
        Row(Modifier.fillMaxWidth().clickable { Model.update("asr_size", id) }.padding(vertical = 6.dp), verticalAlignment = Alignment.CenterVertically) {
            androidx.compose.material3.RadioButton(selected = selected, onClick = { Model.update("asr_size", id) })
            Column(Modifier.weight(1f)) {
                Text(model.optString("name"), fontSize = 16.sp)
                val size = "%.1f GB".format(model.optLong("bytes") / 1e9)
                val state = if (model.optBoolean("present")) tr("已下载", "Downloaded") else tr("未下载", "Not downloaded")
                val note = if (id == "1.7b") tr("，更准，手机上较慢", ", more accurate, slower on phones") else tr("，适合手机", ", suits phones")
                Text("$size · $state$note", fontSize = 12.sp, color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
            if (model.optBoolean("present") && status.idle) {
                TextButton(onClick = { Model.command("deleteModel", JSONObject().put("id", id)) }) { Text(tr("删除", "Delete")) }
            }
        }
    }
    val selected = models.firstOrNull { it.optString("id") == settings.asrSize }
    if (selected != null && !selected.optBoolean("present")) {
        if (status.task != null && status.idle) {
            Hint(status.task)
            status.progress?.let { androidx.compose.material3.LinearProgressIndicator(progress = { it.toFloat() }, modifier = Modifier.fillMaxWidth()) }
            TextButton(onClick = { Model.command("cancelDownload") }) { Text(tr("取消下载", "Cancel Download")) }
        } else if (status.idle) {
            OutlinedButton(onClick = { Model.command("downloadModel") }) { Text(tr("现在下载", "Download Now")) }
        }
    }
}

/** "运行在": the Snapdragon NPU, a GPU or the processor, or the best of them (compute.rs). */
@Composable
private fun ComputeChoice() {
    val compute by Model.compute.collectAsState()
    val options = compute.optJSONObject("options") ?: JSONObject()
    val preference = compute.optString("preference", "auto")
    val choices = listOf(
        "auto" to tr("自动", "Automatic"),
        "npu" to tr("NPU（骁龙）", "NPU (Snapdragon)"),
        "gpu" to "GPU",
        "cpu" to tr("CPU（处理器）", "CPU"),
    )
    fun why(option: JSONObject?): String = when (option?.optString("reason")) {
        null, "" -> ""
        "notBuilt" -> tr("此版本未包含", "not in this build")
        "unavailable" -> tr("本机不支持", "not supported on this phone")
        "noDevice" -> tr("没有找到", "none found")
        "failed" -> tr("上次失败，选它可重试", "failed last time; choose it to retry")
        "crashed" -> tr("上次导致应用退出，选它可重试", "made the app quit last time; choose it to retry")
        "checking" -> tr("正在检测…", "checking…")
        else -> option.optString("reason")
    }
    var open by remember { mutableStateOf(false) }
    Box {
        Row(Modifier.fillMaxWidth().clickable { open = true }.padding(vertical = 10.dp), verticalAlignment = Alignment.CenterVertically) {
            Text(tr("运行在", "Runs On"), Modifier.weight(1f), fontSize = 16.sp)
            Text(choices.firstOrNull { it.first == preference }?.second ?: preference, color = MaterialTheme.colorScheme.primary, fontSize = 15.sp)
        }
        DropdownMenu(expanded = open, onDismissRequest = { open = false }) {
            for ((choice, text) in choices) {
                val option = options.optJSONObject(choice)
                val enabled = choice == "auto" || option?.optBoolean("available", false) == true
                val note = why(option).ifEmpty { option?.optString("description").orEmpty().takeIf { it != "CPU" }.orEmpty() }
                DropdownMenuItem(
                    text = {
                        Column {
                            Text(text)
                            if (note.isNotEmpty()) Text(note, fontSize = 12.sp, color = MaterialTheme.colorScheme.onSurfaceVariant)
                        }
                    },
                    enabled = enabled,
                    onClick = {
                        open = false
                        if (choice != preference || option?.optString("reason") in listOf("failed", "crashed")) {
                            Model.command("setCompute", JSONObject().put("preference", choice))
                        }
                    },
                )
            }
        }
    }
    val device = compute.optJSONObject("device")
    val lines = mutableListOf<String>()
    lines += if (device != null) {
        tr("正在使用：", "In use: ") + deviceLabel(device)
    } else {
        tr("开始听时加载模型，自动依次尝试 NPU、GPU、CPU。", "The model loads when listening starts; Automatic tries the NPU, then the GPU, then the CPU.")
    }
    device?.optJSONArray("passedOver")?.let { list ->
        if (list.length() > 0) lines += tr("未能使用：", "Couldn't use: ") + (0 until list.length()).joinToString("; ") { list.getString(it) }
    }
    for (kind in listOf("npu", "gpu")) {
        val option = options.optJSONObject(kind) ?: continue
        val detail = option.optString("detail")
        if (detail.isNotEmpty()) lines += "${kind.uppercase()}: ${why(option)} ($detail)"
    }
    Hint(lines.joinToString("\n"))
}

@Composable
private fun ApiKeyField(name: String, label: String) {
    val context = LocalContext.current
    val keys by Model.keys.collectAsState()
    var text by remember { mutableStateOf("") }
    val saved = keys[name] == true
    OutlinedTextField(
        text,
        { text = it },
        modifier = Modifier.fillMaxWidth(),
        label = { Text(label) },
        placeholder = { Text(if (saved) tr("已保存（加密存放在本机）", "Saved (encrypted on this phone)") else "") },
        singleLine = true,
        visualTransformation = PasswordVisualTransformation(),
        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Password),
    )
    Row {
        TextButton(enabled = text.isNotBlank(), onClick = { ApiKeys.set(context, name, text); text = "" }) { Text(tr("保存", "Save")) }
        if (saved) TextButton(onClick = { ApiKeys.set(context, name, "") }) { Text(tr("清除", "Clear")) }
    }
}

@Composable
private fun ClaudeSettings(settings: Settings) {
    ApiKeyField("claude", "Claude API Key")
    val models = settings.json.optJSONArray("claude_models")
    val choices = (0 until (models?.length() ?: 0)).map { i -> models!!.getJSONObject(i).let { it.optString("id") to it.optString("name") } }
    val model = settings.string("claude_model")
    Row(verticalAlignment = Alignment.CenterVertically) {
        Box(Modifier.weight(1f)) {
            Choice(tr("模型", "Model"), if (choices.isEmpty()) listOf(model to model.ifEmpty { tr("自动选择", "Automatic") }) else choices, model) {
                Model.update("claude_model", it)
            }
        }
        TextButton(onClick = { Model.command("listModels") }) { Text(tr("获取模型", "Get Models")) }
    }
    val efforts = (0 until (models?.length() ?: 0)).map { models!!.getJSONObject(it) }.firstOrNull { it.optString("id") == model }
        ?.optJSONArray("efforts")?.let { a -> (0 until a.length()).map { a.getString(it) } } ?: listOf("low", "medium", "high")
    Choice(tr("思考", "Thinking"), listOf("off" to tr("关", "Off")) + efforts.map { it to it }, settings.string("claude_thinking", "off")) {
        Model.update("claude_thinking", it)
    }
}

@Composable
private fun OpenAISettings(settings: Settings) {
    var base by remember { mutableStateOf(settings.string("openai_base_url")) }
    var model by remember { mutableStateOf(settings.string("openai_model")) }
    OutlinedTextField(base, { base = it }, Modifier.fillMaxWidth(), label = { Text(tr("接口地址", "Base URL")) }, placeholder = { Text("https://api.openai.com/v1") }, singleLine = true)
    ApiKeyField("openai", "API Key")
    OutlinedTextField(model, { model = it }, Modifier.fillMaxWidth(), label = { Text(tr("模型", "Model")) }, singleLine = true)
    TextButton(onClick = { Model.updateSettings(JSONObject().put("openai_base_url", base.trim()).put("openai_model", model.trim())) }) {
        Text(tr("保存地址和模型", "Save URL and Model"))
    }
    Choice(
        tr("思考", "Thinking"),
        listOf("default" to tr("服务默认", "Service default"), "off" to tr("关", "Off"), "minimal" to "minimal", "low" to "low", "medium" to "medium", "high" to "high"),
        settings.string("openai_thinking", "off"),
    ) { Model.update("openai_thinking", it) }
}

/** ML Kit: which language packs are on the phone, and getting the ones needed. */
@Composable
private fun DeviceTranslationSettings(settings: Settings) {
    val scope = rememberCoroutineScope()
    var downloaded by remember { mutableStateOf<Set<String>?>(null) }
    var working by remember { mutableStateOf<String?>(null) }
    LaunchedEffect(Unit) { downloaded = DeviceTranslator.downloaded() }
    Hint(
        tr(
            "用 Google ML Kit 在手机上翻译，不联网、免费，但不如大模型通顺。每种语言第一次使用时下载约 30 MB 的语言包。繁体中文会译成简体。",
            "Google ML Kit translates on the phone: offline and free, though less fluent than a large model. Each language downloads a pack of about 30 MB the first time. Traditional Chinese comes out in simplified characters.",
        ),
    )
    val source = settings.string("source_language")
    val needed = listOfNotNull(
        DeviceTranslator.code(settings.string("target_language")),
        DeviceTranslator.code(source.ifEmpty { if (Model.english.value) "Chinese" else "English" }),
    ).distinct()
    Text(
        tr("语言包：", "Language packs: ") + (downloaded?.sorted()?.joinToString(", ")?.ifEmpty { tr("无", "none") } ?: "…"),
        fontSize = 14.sp,
    )
    val missing = needed.filter { downloaded != null && it !in downloaded!! && it != "en" } // English is built in
    if (missing.isNotEmpty()) {
        OutlinedButton(enabled = working == null, onClick = {
            scope.launch {
                for (language in missing) {
                    working = language
                    runCatching { DeviceTranslator.download(language) }.onFailure { Model.setNotice(it.message ?: it.toString()) }
                }
                working = null
                downloaded = DeviceTranslator.downloaded()
            }
        }) { Text(working?.let { tr("正在下载 $it…", "Downloading $it…") } ?: (tr("下载语言包：", "Download: ") + missing.joinToString(", "))) }
    }
}

@Composable
private fun Section(title: String) {
    Spacer(Modifier.height(14.dp))
    Text(title, color = MaterialTheme.colorScheme.primary, fontSize = 14.sp)
    HorizontalDivider(color = Color.DarkGray)
}

@Composable
private fun Hint(text: String) {
    Text(text, fontSize = 13.sp, color = MaterialTheme.colorScheme.onSurfaceVariant)
}

@Composable
private fun Toggle(title: String, value: Boolean, onChange: (Boolean) -> Unit) {
    Row(Modifier.fillMaxWidth().clickable { onChange(!value) }.padding(vertical = 6.dp), verticalAlignment = Alignment.CenterVertically) {
        Text(title, Modifier.weight(1f), fontSize = 16.sp)
        Switch(value, onChange)
    }
}

@Composable
private fun Choice(title: String, choices: List<Pair<String, String>>, value: String, onChoose: (String) -> Unit) {
    var open by remember { mutableStateOf(false) }
    Box {
        Row(Modifier.fillMaxWidth().clickable { open = true }.padding(vertical = 10.dp), verticalAlignment = Alignment.CenterVertically) {
            Text(title, Modifier.weight(1f), fontSize = 16.sp)
            Text(choices.firstOrNull { it.first == value }?.second ?: value, color = MaterialTheme.colorScheme.primary, fontSize = 15.sp)
        }
        DropdownMenu(expanded = open, onDismissRequest = { open = false }) {
            for ((choice, text) in choices) {
                DropdownMenuItem(text = { Text(text) }, onClick = { open = false; if (choice != value) onChoose(choice) })
            }
        }
    }
}
