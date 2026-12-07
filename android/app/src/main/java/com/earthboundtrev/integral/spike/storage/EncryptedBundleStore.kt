package com.earthboundtrev.integral.spike.storage

import android.content.Context
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import java.io.File
import java.io.IOException
import java.security.KeyStore
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

/**
 * Persists the encrypted INTGRBAK container at rest (AES-GCM, key in Android Keystore).
 * Single-file atomic write: [ivLen:1][iv][ciphertext]. Legacy dual-file blobs still load.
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

    fun hasStoredContainer(): Boolean = blobFile.isFile

    fun clear() {
        blobFile.delete()
        metaFile.delete()
        File(appContext.filesDir, blobName + TMP_SUFFIX).delete()
    }

    fun saveEncryptedContainer(container: ByteArray) {
        val cipher = Cipher.getInstance(TRANSFORMATION)
        cipher.init(Cipher.ENCRYPT_MODE, getOrCreateKey())
        val iv = cipher.iv
        val ciphertext = cipher.doFinal(container)
        val payload = ByteArray(1 + iv.size + ciphertext.size)
        payload[0] = iv.size.toByte()
        System.arraycopy(iv, 0, payload, 1, iv.size)
        System.arraycopy(ciphertext, 0, payload, 1 + iv.size, ciphertext.size)
        val tmp = File(appContext.filesDir, blobName + TMP_SUFFIX)
        tmp.writeBytes(payload)
        if (!tmp.renameTo(blobFile)) {
            tmp.delete()
            throw IOException("Could not save encrypted data.")
        }
        metaFile.delete()
    }

    fun loadEncryptedContainer(): ByteArray? {
        if (!blobFile.isFile) return null
        if (metaFile.isFile) {
            return loadLegacyDualFile()
        }
        return decodePayload(blobFile.readBytes())
    }

    private fun loadLegacyDualFile(): ByteArray? {
        if (!blobFile.isFile || !metaFile.isFile) return null
        val ivText = metaFile.readText()
        val iv = android.util.Base64.decode(ivText, android.util.Base64.NO_WRAP)
        val ciphertext = blobFile.readBytes()
        return decryptWithIv(iv, ciphertext)
    }

    private fun decodePayload(payload: ByteArray): ByteArray? {
        if (payload.isEmpty()) return null
        val ivLen = payload[0].toInt() and 0xFF
        if (ivLen <= 0 || ivLen > 32 || payload.size < 1 + ivLen + 1) {
            return null
        }
        val iv = payload.copyOfRange(1, 1 + ivLen)
        val ciphertext = payload.copyOfRange(1 + ivLen, payload.size)
        return try {
            decryptWithIv(iv, ciphertext)
        } catch (_: Exception) {
            null
        }
    }

    private fun decryptWithIv(iv: ByteArray, ciphertext: ByteArray): ByteArray {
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
        private const val TMP_SUFFIX = ".tmp"
    }
}