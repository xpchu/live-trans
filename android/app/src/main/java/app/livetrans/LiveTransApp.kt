package app.livetrans

import android.app.ActivityManager
import android.app.Application
import android.app.ApplicationExitInfo
import android.os.Build
import android.content.ComponentCallbacks2
import android.util.Log
import org.json.JSONObject
import java.util.Locale

class LiveTransApp : Application() {
    override fun onCreate() {
        super.onCreate()
        instance = this
        val listener = object : Native.Listener {
            override fun onEvent(name: String, json: String) = Model.onEvent(name, json)
            override fun translate(id: Long, text: String, source: String, target: String) =
                DeviceTranslator.translate(id, text, source, target)
        }
        val snapshot = Native.init(filesDir.absolutePath, cacheDir.absolutePath, Locale.getDefault().toLanguageTag(), listener)
        // API keys live encrypted with a Keystore key; the engine only ever holds them in memory.
        for (name in ApiKeys.NAMES) {
            val key = ApiKeys.load(this, name)
            if (key.isNotEmpty()) Native.setKey(name, key)
        }
        reportNativeCrash()
        Model.applySnapshot(JSONObject(Native.snapshot().ifEmpty { snapshot }))
        // What recognition can run on (NPU, GPU, processor), found in the background.
        Model.command("checkDevices")
        Model.addListener { name, json -> onEvent(name, json) }
        Overlay.attach(this)
        Log.i(TAG, "started")
    }

    private fun onEvent(name: String, json: JSONObject) {
        when (name) {
            "audio" -> ListeningService.onAudioEvent(this, json)
            "status" -> ListeningService.onStatus(this, Model.status.value)
        }
    }

    /**
     * A driver that fails on the NPU or GPU may abort the process, which no code can catch: if the
     * last run ended in a native crash, the engine stops using the device the model was on then.
     */
    private fun reportNativeCrash() {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.R) return
        val manager = getSystemService(ActivityManager::class.java) ?: return
        val last = runCatching { manager.getHistoricalProcessExitReasons(packageName, 0, 1).firstOrNull() }.getOrNull() ?: return
        if (last.reason == ApplicationExitInfo.REASON_CRASH_NATIVE) {
            Log.w(TAG, "the last run ended in a native crash: ${last.description}")
            Model.command("lastRunCrashed")
        }
    }

    override fun onTrimMemory(level: Int) {
        super.onTrimMemory(level)
        if (level >= ComponentCallbacks2.TRIM_MEMORY_BACKGROUND) Model.command("releaseMemory")
    }

    companion object {
        const val TAG = "LiveTrans"
        lateinit var instance: LiveTransApp
            private set
    }
}
