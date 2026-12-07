package app.livetrans

import android.annotation.SuppressLint
import android.content.Context
import android.graphics.Color
import android.graphics.PixelFormat
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.provider.Settings as SystemSettings
import android.util.TypedValue
import android.view.Gravity
import android.view.MotionEvent
import android.view.View
import android.view.WindowManager
import android.widget.FrameLayout
import android.widget.LinearLayout
import android.widget.TextView
import org.json.JSONArray
import org.json.JSONObject
import kotlin.math.abs

/**
 * The floating subtitles: a window over other apps (SYSTEM_ALERT_WINDOW) with the latest lines,
 * the translation large and the original small. Drag it anywhere; × hides it. It is shown while
 * listening and LiveTrans itself is not on screen, when Settings → Floating subtitles is on.
 */
@SuppressLint("StaticFieldLeak") // the application context
object Overlay {
    private const val ROWS = 2
    private lateinit var context: Context
    private var window: FrameLayout? = null
    private var lines: LinearLayout? = null
    private var params: WindowManager.LayoutParams? = null
    /** Whether LiveTrans's own screen is showing, where the subtitles already are. */
    var appVisible = false
        set(value) {
            field = value
            update()
        }

    fun attach(context: Context) {
        this.context = context.applicationContext
        Model.addListener { name, _ ->
            when (name) {
                "status", "settings", "transcript", "live", "sessions" -> update()
            }
        }
    }

    fun permitted() = SystemSettings.canDrawOverlays(context)

    private fun wanted(): Boolean {
        val overlay = Model.settings.value.overlay
        return overlay.optBoolean("visible", true) && !appVisible && !Model.status.value.idle && permitted()
    }

    /** On the main thread, after each event. */
    fun update() {
        if (!::context.isInitialized) return
        if (!wanted()) {
            hide()
            return
        }
        if (window == null) show()
        fill()
    }

    private fun dp(value: Float) = TypedValue.applyDimension(TypedValue.COMPLEX_UNIT_DIP, value, context.resources.displayMetrics)

    @SuppressLint("ClickableViewAccessibility")
    private fun show() {
        val manager = context.getSystemService(WindowManager::class.java)
        val metrics = context.resources.displayMetrics
        val frame = Model.settings.value.overlay.optJSONArray("frame")
        val width = (metrics.widthPixels * 0.94).toInt()
        val params = WindowManager.LayoutParams(
            width,
            WindowManager.LayoutParams.WRAP_CONTENT,
            WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY,
            WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE or WindowManager.LayoutParams.FLAG_LAYOUT_NO_LIMITS,
            PixelFormat.TRANSLUCENT,
        ).apply {
            gravity = Gravity.TOP or Gravity.START
            x = frame?.optDouble(0)?.toInt() ?: ((metrics.widthPixels - width) / 2)
            y = frame?.optDouble(1)?.toInt() ?: (metrics.heightPixels * 0.62).toInt()
        }
        val lines = LinearLayout(context).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(14f).toInt(), dp(10f).toInt(), dp(30f).toInt(), dp(10f).toInt())
        }
        val close = TextView(context).apply {
            text = "×"
            setTextColor(Color.argb(200, 255, 255, 255))
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 20f)
            setPadding(dp(8f).toInt(), 0, dp(8f).toInt(), dp(4f).toInt())
            contentDescription = tr("关闭悬浮字幕", "Close floating subtitles")
            setOnClickListener { Model.updateOverlay("visible", false) }
        }
        val window = FrameLayout(context).apply {
            addView(lines)
            addView(close, FrameLayout.LayoutParams(FrameLayout.LayoutParams.WRAP_CONTENT, FrameLayout.LayoutParams.WRAP_CONTENT, Gravity.TOP or Gravity.END))
        }
        // Dragging moves it; where it ends up is remembered.
        var startX = 0f
        var startY = 0f
        var originX = 0
        var originY = 0
        window.setOnTouchListener { view, event ->
            when (event.actionMasked) {
                MotionEvent.ACTION_DOWN -> {
                    startX = event.rawX; startY = event.rawY; originX = params.x; originY = params.y
                    true
                }
                MotionEvent.ACTION_MOVE -> {
                    params.x = originX + (event.rawX - startX).toInt()
                    params.y = (originY + (event.rawY - startY).toInt()).coerceAtLeast(0)
                    manager.updateViewLayout(view, params)
                    true
                }
                MotionEvent.ACTION_UP -> {
                    if (abs(event.rawX - startX) + abs(event.rawY - startY) > 8) {
                        val frame = JSONArray(listOf(params.x.toDouble(), params.y.toDouble(), view.width.toDouble(), view.height.toDouble()))
                        Model.command("setOverlayFrame", JSONObject().put("frame", frame))
                    }
                    true
                }
                else -> false
            }
        }
        manager.addView(window, params)
        this.window = window
        this.lines = lines
        this.params = params
    }

    private fun hide() {
        window?.let { view -> runCatching { context.getSystemService(WindowManager::class.java).removeView(view) }.onFailure { /* already gone */ } }
        window = null
        lines = null
    }

    private fun color(name: String) = when (name) {
        "yellow" -> Color.rgb(255, 230, 80)
        "cyan" -> Color.rgb(110, 230, 255)
        "green" -> Color.rgb(140, 240, 140)
        else -> Color.WHITE
    }

    private fun fill() {
        val window = window ?: return
        val lines = lines ?: return
        val overlay = Model.settings.value.overlay
        val opacity = overlay.optDouble("opacity", 0.65)
        window.background = GradientDrawable().apply {
            cornerRadius = dp(14f)
            setColor(Color.argb((opacity * 255).toInt().coerceIn(0, 255), 0, 0, 0))
        }
        // The desktop's sizes are pixels on a monitor; on a phone they are a little smaller.
        val big = overlay.optInt("font_size", 28) * 0.72f
        val showSource = overlay.optBoolean("show_source", true)
        val translating = Model.settings.value.translate

        val rows = Model.command("recentRows", JSONObject().put("count", ROWS)).let { answer ->
            Model.parseRows(answer.optJSONArray("rows") ?: JSONArray())
        }.map { it.source to it.translation }.toMutableList()
        val live = Model.live.value
        if (live.heardSource.isNotEmpty()) rows += live.heardSource to live.heardTranslation
        val shown = rows.takeLast(ROWS)

        lines.removeAllViews()
        if (shown.isEmpty()) {
            lines.addView(text(tr("正在听…", "Listening…"), big * 0.6f, Color.argb(180, 255, 255, 255), false))
        }
        for ((source, translation) in shown) {
            val hasTranslation = translating && translation.isNotEmpty()
            if (showSource || !hasTranslation) {
                lines.addView(text(source, if (hasTranslation) big * 0.55f else big * 0.8f, Color.argb(200, 230, 230, 230), false))
            }
            if (hasTranslation) lines.addView(text(translation, big, color(overlay.optString("color", "white")), true))
        }
    }

    private fun text(value: String, size: Float, color: Int, bold: Boolean) = TextView(context).apply {
        text = value
        setTextColor(color)
        setTextSize(TypedValue.COMPLEX_UNIT_SP, size)
        if (bold) typeface = Typeface.DEFAULT_BOLD
        setShadowLayer(4f, 0f, 1f, Color.BLACK)
        setPadding(0, dp(2f).toInt(), 0, dp(2f).toInt())
    }
}
