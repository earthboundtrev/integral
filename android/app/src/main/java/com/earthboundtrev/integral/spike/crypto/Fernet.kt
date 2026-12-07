package com.earthboundtrev.integral.spike.crypto

import java.security.InvalidKeyException
import java.security.MessageDigest
import java.util.Base64
import javax.crypto.Cipher
import javax.crypto.Mac
import javax.crypto.SecretKeyFactory
import javax.crypto.spec.IvParameterSpec
import javax.crypto.spec.PBEKeySpec
import javax.crypto.spec.SecretKeySpec

/**
 * Minimal Fernet (version 0x80) compatible with Python cryptography.fernet.
 */
object Fernet {
    private const val VERSION: Byte = 0x80.toByte()
    private const val IV_LEN = 16
    private const val HMAC_LEN = 32
    private const val TS_LEN = 8

    fun decrypt(token: ByteArray, fernetKeyUrlSafeB64: ByteArray): ByteArray {
        if (token.size < 1 + TS_LEN + IV_LEN + HMAC_LEN + 1) {
            throw InvalidKeyException("invalid token")
        }
        if (token[0] != VERSION) {
            throw InvalidKeyException("invalid token")
        }
        val keyBytes = decodeFernetKey(String(fernetKeyUrlSafeB64, Charsets.US_ASCII))
        val signingKey = keyBytes.copyOfRange(0, 16)
        val encryptionKey = keyBytes.copyOfRange(16, 32)

        val hmacStart = token.size - HMAC_LEN
        val signed = token.copyOfRange(0, hmacStart)
        val hmac = token.copyOfRange(hmacStart, token.size)
        val mac = Mac.getInstance("HmacSHA256")
        mac.init(SecretKeySpec(signingKey, "HmacSHA256"))
        val expected = mac.doFinal(signed)
        if (!MessageDigest.isEqual(expected, hmac)) {
            throw InvalidKeyException("invalid token")
        }

        val ivStart = 1 + TS_LEN
        val iv = token.copyOfRange(ivStart, ivStart + IV_LEN)
        val cipherText = token.copyOfRange(ivStart + IV_LEN, hmacStart)
        val cipher = Cipher.getInstance("AES/CBC/PKCS5Padding")
        cipher.init(Cipher.DECRYPT_MODE, SecretKeySpec(encryptionKey, "AES"), IvParameterSpec(iv))
        return cipher.doFinal(cipherText)
    }

    fun encrypt(plain: ByteArray, fernetKeyUrlSafeB64: ByteArray): ByteArray {
        val keyBytes = decodeFernetKey(String(fernetKeyUrlSafeB64, Charsets.US_ASCII))
        val signingKey = keyBytes.copyOfRange(0, 16)
        val encryptionKey = keyBytes.copyOfRange(16, 32)
        val iv = ByteArray(IV_LEN)
        java.security.SecureRandom().nextBytes(iv)
        val ts = ByteArray(TS_LEN)
        val now = System.currentTimeMillis() / 1000L
        for (i in TS_LEN - 1 downTo 0) {
            ts[i] = (now shr ((TS_LEN - 1 - i) * 8)).toByte()
        }
        val cipher = Cipher.getInstance("AES/CBC/PKCS5Padding")
        cipher.init(Cipher.ENCRYPT_MODE, SecretKeySpec(encryptionKey, "AES"), IvParameterSpec(iv))
        val cipherText = cipher.doFinal(plain)
        val signed = ByteArray(1 + TS_LEN + IV_LEN + cipherText.size)
        signed[0] = VERSION
        System.arraycopy(ts, 0, signed, 1, TS_LEN)
        System.arraycopy(iv, 0, signed, 1 + TS_LEN, IV_LEN)
        System.arraycopy(cipherText, 0, signed, 1 + TS_LEN + IV_LEN, cipherText.size)
        val mac = Mac.getInstance("HmacSHA256")
        mac.init(SecretKeySpec(signingKey, "HmacSHA256"))
        val hmac = mac.doFinal(signed)
        val rawToken = signed + hmac
        return Base64.getUrlEncoder()
            .encodeToString(rawToken)
            .toByteArray(Charsets.US_ASCII)
    }

    private fun decodeFernetKey(s: String): ByteArray {
        return Base64.getUrlDecoder().decode(padBase64(s.trim()))
    }

    private fun padBase64(s: String): String {
        val mod = s.length % 4
        return if (mod == 0) s else s + "=".repeat(4 - mod)
    }
}

object BackupKeyDerivation {
    private const val KDF_ITERATIONS_MIN = 600_000
    private const val KDF_ITERATIONS_MAX = 2_000_000

    /** Desktop pairing sidecar (#387) uses 390k iterations. */
    fun deriveFernetKeyPairingStore(passphrase: String, salt: ByteArray): ByteArray =
        deriveFernetKeyInternal(passphrase, salt, 390_000)

    fun deriveFernetKey(passphrase: String, salt: ByteArray, iterations: Int): ByteArray {
        require(iterations in KDF_ITERATIONS_MIN..KDF_ITERATIONS_MAX) {
            "Encrypted backup uses unsupported KDF parameters."
        }
        return deriveFernetKeyInternal(passphrase, salt, iterations)
    }

    private fun deriveFernetKeyInternal(passphrase: String, salt: ByteArray, iterations: Int): ByteArray {
        val key = SecretKeyFactory.getInstance("PBKDF2WithHmacSHA256")
            .generateSecret(PBEKeySpec(passphrase.toCharArray(), salt, iterations, 32 * 8))
            .encoded
        return Base64.getUrlEncoder().encodeToString(key).toByteArray(Charsets.US_ASCII)
    }
}