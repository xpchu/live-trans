package app.livetrans

import android.util.Log
import com.google.mlkit.common.model.DownloadConditions
import com.google.mlkit.common.model.RemoteModelManager
import com.google.mlkit.nl.translate.TranslateLanguage
import com.google.mlkit.nl.translate.TranslateRemoteModel
import com.google.mlkit.nl.translate.Translation
import com.google.mlkit.nl.translate.Translator
import com.google.mlkit.nl.translate.TranslatorOptions
import kotlinx.coroutines.tasks.await

/**
 * "本机翻译（离线）": Google ML Kit's on-device translation. The engine's translator decides what
 * to translate and when (rust/src/device_translation.rs); this only runs the requests. Each
 * language needs a pack of about 30 MB, downloaded once.
 */
object DeviceTranslator {
    private val translators = HashMap<String, Translator>()
    private val ready = HashSet<String>()

    @Synchronized
    private fun translator(source: String, target: String): Translator =
        translators.getOrPut("$source>$target") {
            Translation.getClient(TranslatorOptions.Builder().setSourceLanguage(source).setTargetLanguage(target).build())
        }

    /** Called on an engine thread; answers through Native.translationDone. */
    fun translate(id: Long, text: String, source: String, target: String) {
        val known = TranslateLanguage.getAllLanguages()
        if (source !in known || target !in known) {
            Native.translationDone(id, false, tr("本机翻译不支持这种语言", "On-device translation does not support this language") + " ($source→$target)")
            return
        }
        val translator = translator(source, target)
        val pair = "$source>$target"
        val prepared = if (synchronized(ready) { pair in ready }) {
            com.google.android.gms.tasks.Tasks.forResult<Void>(null)
        } else {
            Model.deviceTranslation.value = tr("正在下载本机翻译语言包…", "Downloading on-device translation languages…")
            translator.downloadModelIfNeeded(DownloadConditions.Builder().build())
        }
        prepared
            .onSuccessTask {
                synchronized(ready) { ready += pair }
                Model.deviceTranslation.value = null
                translator.translate(text)
            }
            .addOnSuccessListener { Native.translationDone(id, true, it) }
            .addOnFailureListener {
                Model.deviceTranslation.value = null
                Log.w(LiveTransApp.TAG, "ML Kit: ${it.message}")
                Native.translationDone(id, false, it.message ?: it.toString())
            }
    }

    /** The language packs on the phone, such as ["en", "zh"]. */
    suspend fun downloaded(): Set<String> = runCatching {
        RemoteModelManager.getInstance().getDownloadedModels(TranslateRemoteModel::class.java).await().map { it.language }.toSet()
    }.getOrDefault(emptySet())

    suspend fun download(language: String) {
        val model = TranslateRemoteModel.Builder(language).build()
        RemoteModelManager.getInstance().download(model, DownloadConditions.Builder().build()).await()
    }

    suspend fun delete(language: String) {
        val model = TranslateRemoteModel.Builder(language).build()
        RemoteModelManager.getInstance().deleteDownloadedModel(model).await()
        synchronized(ready) { ready.removeAll { it.contains(language) } }
    }

    /** ML Kit's code for a target language in the settings. */
    fun code(language: String): String? = when (language) {
        "Simplified Chinese", "Traditional Chinese", "Chinese" -> TranslateLanguage.CHINESE
        "English" -> TranslateLanguage.ENGLISH
        "Japanese" -> TranslateLanguage.JAPANESE
        "Korean" -> TranslateLanguage.KOREAN
        "French" -> TranslateLanguage.FRENCH
        "German" -> TranslateLanguage.GERMAN
        "Spanish" -> TranslateLanguage.SPANISH
        "Russian" -> TranslateLanguage.RUSSIAN
        else -> null
    }
}
