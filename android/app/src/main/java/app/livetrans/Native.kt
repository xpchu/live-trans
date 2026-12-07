package app.livetrans

/**
 * The Rust engine (rust/src/lib.rs): desktop/core and desktop/vad, with Qwen3-ASR in llama.cpp
 * (libltasr). Commands go in as a name and JSON; what the screens show comes back as events.
 */
object Native {
    init {
        // libltasr first: the engine opens it by name and finds this copy.
        System.loadLibrary("ltasr")
        System.loadLibrary("livetrans")
    }

    /** Called on the engine's threads, never the main thread. */
    interface Listener {
        /** status, sessions, transcript, live, settings, language, audio, models */
        fun onEvent(name: String, json: String)

        /** Translate on the device; answer with [translationDone]. */
        fun translate(id: Long, text: String, source: String, target: String)
    }

    /** Starts the engine (once per process) and returns a snapshot of everything. */
    @JvmStatic external fun init(files: String, cache: String, locale: String, listener: Listener): String

    @JvmStatic external fun snapshot(): String

    /** Returns JSON: an answer for questions such as modelStatus, otherwise null. */
    @JvmStatic external fun command(name: String, arguments: String): String

    /** Mono float samples: [source] 0 is the microphone, 1 other apps' sound. */
    @JvmStatic external fun pushAudio(source: Int, rate: Int, samples: FloatArray, count: Int)

    @JvmStatic external fun translationDone(id: Long, ok: Boolean, text: String)

    /** An API key, kept in the engine's memory only. */
    @JvmStatic external fun setKey(name: String, key: String)
}
