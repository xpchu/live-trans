package app.livetrans

import android.os.Handler
import android.os.Looper
import kotlinx.coroutines.flow.MutableStateFlow
import org.json.JSONArray
import org.json.JSONObject

data class Row(val id: String, val source: String, val translation: String, val translating: Boolean)

data class SessionSummary(val id: String, val title: String?, val updatedAt: Double, val count: Int)

data class Status(
    val state: String = "idle",
    val task: String? = null,
    val progress: Double? = null,
    val notice: String? = null,
    val serviceStatus: String = "",
    /** Where the loaded model runs: kind (npu, gpu, cpu), name, description; null when not loaded. */
    val device: JSONObject? = null,
) {
    val idle get() = state == "idle"
    val listening get() = state == "listening"
}

data class Live(val source: String = "", val translation: String = "", val heardSource: String = "", val heardTranslation: String = "")

/** Settings as the engine keeps them (desktop/core/src/settings.rs), read from its JSON. */
class Settings(val json: JSONObject = JSONObject()) {
    fun string(name: String, default: String = "") = json.optString(name, default)
    fun bool(name: String, default: Boolean = false) = json.optBoolean(name, default)
    val overlay: JSONObject get() = json.optJSONObject("overlay") ?: JSONObject()
    val translate get() = bool("translate", true)
    val provider get() = string("provider", "claude")
    val audioSource get() = string("audio_source", "mic")
    val asrSize get() = string("asr_size", "0.6b")
    val showSource get() = overlay.optBoolean("show_source", true)
}

/**
 * What the screens show, kept up to date from the engine's events. Flows, so any thread may
 * update them and Compose redraws.
 */
object Model {
    val settings = MutableStateFlow(Settings())
    val sessions = MutableStateFlow<List<SessionSummary>>(emptyList())
    val current = MutableStateFlow("")
    val listeningSession = MutableStateFlow<String?>(null)
    val rows = MutableStateFlow<List<Row>>(emptyList())
    val live = MutableStateFlow(Live())
    val status = MutableStateFlow(Status())
    val english = MutableStateFlow(false)
    val keys = MutableStateFlow(mapOf<String, Boolean>())
    val asrModels = MutableStateFlow<List<JSONObject>>(emptyList())
    val defaultMirror = MutableStateFlow(false)
    val version = MutableStateFlow("")
    /** Where recognition runs: the choice, what each choice can do, and the device in use (engine.rs, compute.rs). */
    val compute = MutableStateFlow(JSONObject())
    /** What ML Kit is doing, such as downloading a language pack; null when nothing. */
    val deviceTranslation = MutableStateFlow<String?>(null)

    private val main = Handler(Looper.getMainLooper())
    private val listeners = mutableListOf<(String, JSONObject) -> Unit>()

    /** Called on the main thread after each event has been applied. */
    fun addListener(listener: (String, JSONObject) -> Unit) {
        listeners += listener
    }

    fun applySnapshot(json: JSONObject) {
        json.optJSONObject("settings")?.let { settings.value = Settings(it) }
        json.optJSONObject("sessions")?.let(::applySessions)
        json.optJSONObject("transcript")?.let(::applyTranscript)
        json.optJSONObject("live")?.let(::applyLive)
        json.optJSONObject("status")?.let(::applyStatus)
        json.optJSONObject("keys")?.let { k -> keys.value = mapOf("claude" to k.optBoolean("claude"), "openai" to k.optBoolean("openai")) }
        english.value = json.optBoolean("english")
        defaultMirror.value = json.optBoolean("defaultMirror")
        version.value = json.optString("version")
        json.optJSONObject("compute")?.let { compute.value = it }
        refreshModels()
    }

    fun onEvent(name: String, text: String) {
        val json = runCatching { JSONObject(text) }.getOrElse { JSONObject() }
        when (name) {
            "status" -> applyStatus(json)
            "sessions" -> applySessions(json)
            "transcript" -> applyTranscript(json)
            "live" -> applyLive(json)
            "settings" -> settings.value = Settings(json)
            "language" -> english.value = json.optBoolean("english")
            "models" -> applyModels(json)
            "compute" -> compute.value = json
        }
        main.post { listeners.forEach { it(name, json) } }
    }

    private fun applyStatus(json: JSONObject) {
        val task = json.optJSONObject("task")
        status.value = Status(
            state = json.optString("state", "idle"),
            task = task?.optString("message"),
            progress = task?.let { if (it.isNull("progress")) null else it.optDouble("progress") },
            notice = if (json.isNull("notice")) null else json.optString("notice"),
            serviceStatus = json.optString("serviceStatus"),
            device = json.optJSONObject("device"),
        )
        listeningSession.value = if (json.isNull("listening")) null else json.optString("listening")
    }

    private fun applySessions(json: JSONObject) {
        val list = json.optJSONArray("sessions") ?: JSONArray()
        sessions.value = (0 until list.length()).map { i ->
            val s = list.getJSONObject(i)
            SessionSummary(s.getString("id"), if (s.isNull("title")) null else s.optString("title"), s.optDouble("updatedAt"), s.optInt("count"))
        }
        current.value = json.optString("current")
        listeningSession.value = if (json.isNull("listening")) null else json.optString("listening")
    }

    private fun applyTranscript(json: JSONObject) {
        rows.value = parseRows(json.optJSONArray("subtitles") ?: JSONArray())
    }

    fun parseRows(list: JSONArray): List<Row> = (0 until list.length()).map { i ->
        val r = list.getJSONObject(i)
        Row(r.getString("id"), r.optString("source"), r.optString("translation"), r.optBoolean("translating"))
    }

    private fun applyLive(json: JSONObject) {
        live.value = Live(json.optString("source"), json.optString("translation"), json.optString("heardSource"), json.optString("heardTranslation"))
    }

    private fun applyModels(json: JSONObject) {
        val list = json.optJSONArray("asr") ?: JSONArray()
        asrModels.value = (0 until list.length()).map { list.getJSONObject(it) }
    }

    fun refreshModels() {
        applyModels(command("modelStatus"))
    }

    // MARK: - Commands

    fun command(name: String, arguments: JSONObject = JSONObject()): JSONObject {
        val answer = Native.command(name, arguments.toString())
        return runCatching { JSONObject(answer) }.getOrElse { JSONObject() }
    }

    fun updateSettings(patch: JSONObject) {
        command("updateSettings", patch)
    }

    fun update(name: String, value: Any?) = updateSettings(JSONObject().put(name, value ?: JSONObject.NULL))

    fun updateOverlay(name: String, value: Any) = updateSettings(JSONObject().put("overlay", JSONObject().put(name, value)))

    fun setNotice(text: String) {
        command("setNotice", JSONObject().put("text", text))
    }
}

/** The interface language follows the engine (system language unless chosen in Settings). */
fun tr(zh: String, en: String): String = if (Model.english.value) en else zh

/** "NPU · Hexagon v79 (HTP0)", for a device as the engine describes it. */
fun deviceLabel(device: JSONObject): String {
    val kind = device.optString("kind").uppercase()
    val description = device.optString("description")
    return if (description.isEmpty() || description == kind) kind else "$kind · $description"
}
