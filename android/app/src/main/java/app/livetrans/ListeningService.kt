package app.livetrans

import android.annotation.SuppressLint
import android.app.Activity
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.media.AudioAttributes
import android.media.AudioFormat
import android.media.AudioPlaybackCaptureConfiguration
import android.media.AudioRecord
import android.media.MediaRecorder
import android.media.projection.MediaProjection
import android.media.projection.MediaProjectionManager
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import android.util.Log
import androidx.core.content.ContextCompat
import org.json.JSONObject

/**
 * Listening in the foreground, so it goes on with the screen off or another app in front. Owns
 * the microphone and the MediaProjection that lets it hear other apps' sound, and pushes their
 * audio to the engine. The engine says when to start and stop the audio ("audio" events).
 */
class ListeningService : Service() {
    private var projection: MediaProjection? = null
    private val captures = mutableListOf<AudioCapture>()
    private val main = Handler(Looper.getMainLooper())
    private val stopWhenIdle = Runnable { if (Model.status.value.idle) shutDown() }

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        running = this
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        when (intent?.action) {
            ACTION_STOP -> {
                Model.command("stop")
                return START_NOT_STICKY
            }
            ACTION_START -> {
                val consent = intent.getParcelableExtra(EXTRA_PROJECTION, Intent::class.java)
                val type = ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE or
                    (if (consent != null || projection != null) ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PROJECTION else 0)
                startForeground(NOTIFICATION, notification(), type)
                if (consent != null) {
                    projection?.stop()
                    val manager = getSystemService(MediaProjectionManager::class.java)
                    projection = manager.getMediaProjection(Activity.RESULT_OK, consent)?.also {
                        it.registerCallback(object : MediaProjection.Callback() {
                            override fun onStop() {
                                projection = null
                            }
                        }, main)
                    }
                }
                if (Model.status.value.idle) Model.command("start")
            }
        }
        return START_NOT_STICKY
    }

    private fun notification(): Notification {
        val manager = getSystemService(NotificationManager::class.java)
        manager.createNotificationChannel(NotificationChannel(CHANNEL, tr("正在听", "Listening"), NotificationManager.IMPORTANCE_LOW))
        val open = PendingIntent.getActivity(this, 0, Intent(this, MainActivity::class.java), PendingIntent.FLAG_IMMUTABLE)
        val stop = PendingIntent.getService(this, 1, Intent(this, ListeningService::class.java).setAction(ACTION_STOP), PendingIntent.FLAG_IMMUTABLE)
        return Notification.Builder(this, CHANNEL)
            .setSmallIcon(R.drawable.ic_notification)
            .setContentTitle(tr("LiveTrans 正在听", "LiveTrans is listening"))
            .setContentText(tr("字幕会继续出现在悬浮窗和会话里。", "Subtitles keep coming in the floating window and the session."))
            .setContentIntent(open)
            .addAction(Notification.Action.Builder(null, tr("停止", "Stop"), stop).build())
            .setOngoing(true)
            .build()
    }

    @SuppressLint("MissingPermission") // asked for before the service starts
    private fun startAudio(microphone: Boolean, playback: Boolean) {
        stopAudio()
        val format = AudioFormat.Builder()
            .setEncoding(AudioFormat.ENCODING_PCM_FLOAT)
            .setSampleRate(RATE)
            .setChannelMask(AudioFormat.CHANNEL_IN_MONO)
            .build()
        val size = maxOf(AudioRecord.getMinBufferSize(RATE, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_FLOAT), RATE * 4)
        try {
            if (microphone) {
                // Without the processing meant for calls, which recognizers do better without.
                val record = AudioRecord.Builder()
                    .setAudioSource(MediaRecorder.AudioSource.VOICE_RECOGNITION)
                    .setAudioFormat(format)
                    .setBufferSizeInBytes(size)
                    .build()
                captures += AudioCapture(0, record).also { it.start() }
            }
            if (playback) {
                val projection = projection
                if (projection == null) {
                    Model.setNotice(tr("要听其他应用的声音，请停止后重新开始，并允许录制。", "To hear other apps, stop, start again and allow recording."))
                } else {
                    // Apps can opt out of being captured (and calls never are); media and games usually allow it.
                    val config = AudioPlaybackCaptureConfiguration.Builder(projection)
                        .addMatchingUsage(AudioAttributes.USAGE_MEDIA)
                        .addMatchingUsage(AudioAttributes.USAGE_GAME)
                        .addMatchingUsage(AudioAttributes.USAGE_UNKNOWN)
                        .build()
                    val record = AudioRecord.Builder()
                        .setAudioPlaybackCaptureConfig(config)
                        .setAudioFormat(format)
                        .setBufferSizeInBytes(size)
                        .build()
                    captures += AudioCapture(1, record).also { it.start() }
                }
            }
        } catch (error: Exception) {
            Log.e(LiveTransApp.TAG, "audio", error)
            Model.setNotice(tr("无法打开录音：", "Cannot record: ") + error.message)
            Model.command("stop")
        }
    }

    private fun stopAudio() {
        captures.forEach { it.finish() }
        captures.clear()
    }

    private fun shutDown() {
        stopAudio()
        projection?.stop()
        projection = null
        stopForeground(STOP_FOREGROUND_REMOVE)
        stopSelf()
    }

    override fun onDestroy() {
        stopAudio()
        projection?.stop()
        running = null
        super.onDestroy()
    }

    /**
     * One AudioRecord, read on its own thread. Other apps' sound only comes while something plays,
     * so for it the gaps are filled with silence: the voice detector needs time to keep passing
     * to hear that speech has ended.
     */
    private class AudioCapture(private val source: Int, private val record: AudioRecord) : Thread("audio-$source") {
        @Volatile private var going = true

        override fun run() {
            val buffer = FloatArray(RATE / 10)
            record.startRecording()
            if (source == 0) {
                while (going) {
                    val count = record.read(buffer, 0, buffer.size, AudioRecord.READ_BLOCKING)
                    if (count > 0) Native.pushAudio(source, RATE, buffer, count) else if (count < 0) break
                }
            } else {
                val started = System.nanoTime()
                var delivered = 0L
                val silence = FloatArray(RATE / 10)
                while (going) {
                    val count = record.read(buffer, 0, buffer.size, AudioRecord.READ_NON_BLOCKING)
                    if (count < 0) break
                    if (count > 0) {
                        Native.pushAudio(source, RATE, buffer, count)
                        delivered += count
                    }
                    // More than 0.3 s behind the clock: nothing is playing, so that was silence.
                    val due = (System.nanoTime() - started) * RATE / 1_000_000_000L
                    while (due - delivered > RATE * 3 / 10) {
                        Native.pushAudio(source, RATE, silence, silence.size)
                        delivered += silence.size
                    }
                    if (count < buffer.size) sleep(20)
                }
            }
            record.stop()
            record.release()
        }

        fun finish() {
            going = false
        }
    }

    companion object {
        private const val CHANNEL = "listening"
        private const val NOTIFICATION = 1
        private const val ACTION_START = "start"
        private const val ACTION_STOP = "stop"
        private const val EXTRA_PROJECTION = "projection"
        const val RATE = 16000

        @Volatile private var running: ListeningService? = null

        /** Starts listening in the foreground; [consent] is MediaProjection's answer, for other apps' sound. */
        fun start(context: Context, consent: Intent?) {
            val intent = Intent(context, ListeningService::class.java).setAction(ACTION_START)
            if (consent != null) intent.putExtra(EXTRA_PROJECTION, consent)
            ContextCompat.startForegroundService(context, intent)
        }

        val hasProjection get() = running?.projection != null

        fun onAudioEvent(context: Context, json: JSONObject) {
            val service = running
            if (json.optBoolean("start")) {
                if (service == null) {
                    // Started some other way (such as a new session while listening): come to the foreground first.
                    start(context, null)
                    Handler(Looper.getMainLooper()).postDelayed({ running?.startAudio(json.optBoolean("microphone"), json.optBoolean("playback")) }, 300)
                } else {
                    service.startAudio(json.optBoolean("microphone"), json.optBoolean("playback"))
                }
            } else {
                service?.stopAudio()
            }
        }

        /** Leaves the foreground once listening has ended for a moment (not just restarting). */
        fun onStatus(context: Context, status: Status) {
            val service = running ?: return
            service.main.removeCallbacks(service.stopWhenIdle)
            if (status.idle) service.main.postDelayed(service.stopWhenIdle, 2000)
        }
    }
}
