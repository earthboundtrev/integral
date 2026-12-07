package com.earthboundtrev.integral.spike.storage

import android.content.Context
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import java.io.File
import java.security.KeyStore
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

/**
 * Persists the encrypted INTGRBAK container at rest (AES-GCM, key in Android Keystore).
 * Plaintext sync bundle bytes are never written to disk.
 */
class EncryptedBundleStore(
    context: Context,
    private val keyAlias: String = KEY_ALIAS,
    private val blobName: String = BLOB_NAME,
    private val metaName: String = META_NAME,
) {
    private val appContext = context.applicationContext
    private val blobFile: File = File(appContext.filesDir, blobName)
    private val metaFile: File = File(appContext.filesDir, metaName)

    fun hasStoredContainer(): Boolean = blobFile.isFile && metaFile.isFile

    fun clear() {
        blobFile.delete()
        metaFile.delete()
    }

    fun saveEncryptedContainer(container: ByteArray) {
        val cipher = Cipher.getInstance(TRANSFORMATION)
        cipher.init(Cipher.ENCRYPT_MODE, getOrCreateKey())
        val iv = cipher.iv
        val ciphertext = cipher.doFinal(container)
        metaFile.writeText(Base64.encodeToString(iv, Base64.NO_WRAP))
        blobFile.writeBytes(ciphertext)
    }

    fun loadEncryptedContainer(): ByteArray? {
        if (!hasStoredContainer()) return null
        val iv = Base64.decode(metaFile.readText(), Base64.NO_WRAP)
        val ciphertext = blobFile.readBytes()
        val cipher = Cipher.getInstance(TRANSFORMATION)
        cipher.init(Cipher.DECRYPT_MODE, getOrCreateKey(), GCMParameterSpec(GCM_TAG_BITS, iv))
        return cipher.doFinal(ciphertext)
    }

    private fun getOrCreateKey(): SecretKey {
        val ks = KeyStore.getInstance(ANDROID_KEYSTORE).apply { load(null) }
        if (ks.containsAlias(keyAlias)) {
            return (ks.getEntry(keyAlias, null) as KeyStore.SecretKeyEntry).secretKey
        }
        val gen = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, ANDROID_KEYSTORE)
        gen.init(
            KeyGenParameterSpec.Builder(
                keyAlias,
                KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT,
            )
                .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                .setKeySize(256)
                .build(),
        )
        return gen.generateKey()
    }

    companion object {
        private const val ANDROID_KEYSTORE = "AndroidKeyStore"
        private const val KEY_ALIAS = "integral_spike_container_key"
        private const val TRANSFORMATION = "AES/GCM/NoPadding"
        private const val GCM_TAG_BITS = 128
        private const val BLOB_NAME = "sync_container.enc"
        private const val META_NAME = "sync_container.iv"
    }
}