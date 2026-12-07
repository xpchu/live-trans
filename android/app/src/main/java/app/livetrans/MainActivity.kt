package app.livetrans

import android.Manifest
import android.content.Intent
import android.content.pm.PackageManager
import android.media.projection.MediaProjectionConfig
import android.media.projection.MediaProjectionManager
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.provider.Settings as SystemSettings
import android.util.Log
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.core.content.ContextCompat
import org.json.JSONObject

class MainActivity : ComponentActivity() {
    private var showingSettings by mutableStateOf(false)
    private var player: android.media.MediaPlayer? = null

    private val permissions = registerForActivityResult(ActivityResultContracts.RequestMultiplePermissions()) { granted ->
        if (granted[Manifest.permission.RECORD_AUDIO] == true) {
            startListening()
        } else {
            Model.setNotice(tr("需要麦克风权限才能听。", "LiveTrans needs the microphone permission to listen."))
        }
    }

    private val projectionConsent = registerForActivityResult(ActivityResultContracts.StartActivityForResult()) { result ->
        if (result.resultCode == RESULT_OK && result.data != null) {
            ListeningService.start(this, result.data)
        } else {
            Model.setNotice(tr("没有允许录制，听不到其他应用的声音。", "Recording was not allowed, so other apps can't be heard."))
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        setContent {
            val english by Model.english.collectAsState()
            key(english) {
                LiveTransTheme {
                    if (showingSettings) {
                        SettingsScreen(onClose = { showingSettings = false }, activity = this)
                    } else {
                        MainScreen(
                            onStartStop = ::startOrStop,
                            onSettings = { showingSettings = true },
                            onOverlay = ::toggleOverlay,
                        )
                    }
                }
            }
        }
        handleDebugIntent(intent)
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        handleDebugIntent(intent)
    }

    override fun onStart() {
        super.onStart()
        Overlay.appVisible = true
    }

    override fun onStop() {
        super.onStop()
        Overlay.appVisible = false
        Model.command("save")
    }

    @Deprecated("Back closes Settings first")
    override fun onBackPressed() {
        if (showingSettings) showingSettings = false else @Suppress("DEPRECATION") super.onBackPressed()
    }

    fun startOrStop() {
        if (!Model.status.value.idle) {
            Model.command("stop")
            return
        }
        val needed = mutableListOf(Manifest.permission.RECORD_AUDIO)
        if (Build.VERSION.SDK_INT >= 33) needed += Manifest.permission.POST_NOTIFICATIONS
        if (ContextCompat.checkSelfPermission(this, Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
            permissions.launch(needed.toTypedArray())
        } else {
            startListening()
        }
    }

    private fun startListening() {
        if (Model.settings.value.audioSource != "mic" && !ListeningService.hasProjection) {
            // Other apps' sound comes through MediaProjection, which asks every time it starts.
            val manager = getSystemService(MediaProjectionManager::class.java)
            // The whole display: sharing a single app would hear only that app, which is chosen up front.
            val consent = if (Build.VERSION.SDK_INT >= 34) {
                manager.createScreenCaptureIntent(MediaProjectionConfig.createConfigForDefaultDisplay())
            } else {
                manager.createScreenCaptureIntent()
            }
            projectionConsent.launch(consent)
        } else {
            ListeningService.start(this, null)
        }
    }

    fun toggleOverlay() {
        val visible = Model.settings.value.overlay.optBoolean("visible", true)
        if (!visible && !Overlay.permitted()) {
            requestOverlayPermission()
        }
        Model.updateOverlay("visible", !visible)
    }

    fun requestOverlayPermission() {
        startActivity(Intent(SystemSettings.ACTION_MANAGE_OVERLAY_PERMISSION, Uri.parse("package:$packageName")))
    }

    /**
     * For testing with adb, in debug builds only:
     * `adb shell am start -n app.livetrans/.MainActivity --es command startFile --es args '{"path":"…"}'`
     */
    private fun handleDebugIntent(intent: Intent?) {
        if (!BuildConfig.DEBUG || intent == null) return
        val command = intent.getStringExtra("command") ?: return
        val arguments = intent.getStringExtra("args") ?: "{}"
        if (runCatching { JSONObject(arguments) }.isFailure) {
            Log.e(LiveTransApp.TAG, "debug command $command: arguments are not JSON: $arguments")
            return
        }
        Log.i(LiveTransApp.TAG, "debug command $command $arguments")
        when (command) {
            "showSettings" -> showingSettings = true
            "hideSettings" -> showingSettings = false
            "setKey" -> JSONObject(arguments).let { ApiKeys.set(this, it.getString("name"), it.getString("key")) }
            // Plays a file as media, for hearing "other apps' sound" on an emulator.
            "play" -> player = android.media.MediaPlayer().apply {
                setAudioAttributes(
                    android.media.AudioAttributes.Builder().setUsage(android.media.AudioAttributes.USAGE_MEDIA)
                        .setContentType(android.media.AudioAttributes.CONTENT_TYPE_SPEECH).build(),
                )
                setDataSource(JSONObject(arguments).getString("path"))
                setOnCompletionListener { it.release() }
                prepare()
                start()
            }
            else -> Log.i(LiveTransApp.TAG, "answer ${Model.command(command, JSONObject(arguments))}")
        }
    }
}
