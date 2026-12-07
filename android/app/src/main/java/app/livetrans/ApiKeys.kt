package app.livetrans

import android.content.Context
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import java.security.KeyStore
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

/**
 * API keys, encrypted with AES-GCM under a key that never leaves the Android Keystore (hardware
 * backed where the phone has it). Only the encrypted form is written, to private preferences that
 * are not backed up.
 */
object ApiKeys {
    val NAMES = listOf("claude", "openai")
    private const val ALIAS = "livetrans-api-keys"
    private const val PREFERENCES = "api_keys"

    private fun secretKey(): SecretKey {
        val store = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
        (store.getEntry(ALIAS, null) as? KeyStore.SecretKeyEntry)?.let { return it.secretKey }
        val generator = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore")
        generator.init(
            KeyGenParameterSpec.Builder(ALIAS, KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT)
                .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                .setKeySize(256)
                .build(),
        )
        return generator.generateKey()
    }

    fun save(context: Context, name: String, key: String) {
        val preferences = context.getSharedPreferences(PREFERENCES, Context.MODE_PRIVATE)
        val trimmed = key.trim()
        if (trimmed.isEmpty()) {
            preferences.edit().remove(name).apply()
            return
        }
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.ENCRYPT_MODE, secretKey())
        val sealed = cipher.iv + cipher.doFinal(trimmed.toByteArray(Charsets.UTF_8))
        preferences.edit().putString(name, Base64.encodeToString(sealed, Base64.NO_WRAP)).apply()
    }

    fun load(context: Context, name: String): String {
        val stored = context.getSharedPreferences(PREFERENCES, Context.MODE_PRIVATE).getString(name, null) ?: return ""
        return runCatching {
            val sealed = Base64.decode(stored, Base64.NO_WRAP)
            val cipher = Cipher.getInstance("AES/GCM/NoPadding")
            cipher.init(Cipher.DECRYPT_MODE, secretKey(), GCMParameterSpec(128, sealed, 0, 12))
            String(cipher.doFinal(sealed, 12, sealed.size - 12), Charsets.UTF_8)
        }.getOrDefault("") // a key from before a reinstall can't be read any more
    }

    /** Stores the key and gives it to the engine. */
    fun set(context: Context, name: String, key: String) {
        save(context, name, key)
        Model.command("keyChanged", org.json.JSONObject().put("name", name).put("key", key.trim()))
        Model.keys.value = Model.keys.value + (name to key.isNotBlank())
    }
}
