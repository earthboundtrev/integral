package com.earthboundtrev.integral.spike.crypto

import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.text.Normalizer
import java.util.Base64

/**
 * INTGRBAK encrypted backup/sync container (matches backup.py / sync_file_io.py).
 */
object IntgrbakContainer {
    val MAGIC: ByteArray = "INTGRBAK".toByteArray(Charsets.US_ASCII)
    const val FORMAT_VERSION: Int = 1
    const val KDF_ITERATIONS_DEFAULT: Int = 600_000
    const val KDF_ITERATIONS_MIN: Int = 600_000
    const val KDF_ITERATIONS_MAX: Int = 2_000_000

    const val WRONG_PASSPHRASE_MESSAGE: String = "That passphrase didn't work for this backup."

    class WrongPassphraseException : Exception(WRONG_PASSPHRASE_MESSAGE)

    class InvalidContainerException(message: String) : Exception(message)

    fun normalizePassphrase(passphrase: String): String =
        Normalizer.normalize(passphrase, Normalizer.Form.NFC)

    fun packEncryptedBackup(zipBytes: ByteArray, passphrase: String): ByteArray {
        val salt = ByteArray(16).also { java.security.SecureRandom().nextBytes(it) }
        val iterations = KDF_ITERATIONS_DEFAULT
        val normalized = normalizePassphrase(passphrase)
        if (normalized.isBlank()) {
            throw InvalidContainerException("Passphrase is required.")
        }
        val fernetKey = BackupKeyDerivation.deriveFernetKey(normalized, salt, iterations)
        val token = Fernet.encrypt(zipBytes, fernetKey)
        val header = ByteBuffer.allocate(MAGIC.size + 1 + 4 + 1 + salt.size + 8).order(ByteOrder.BIG_ENDIAN)
        header.put(MAGIC)
        header.put(FORMAT_VERSION.toByte())
        header.putInt(iterations)
        header.put(salt.size.toByte())
        header.put(salt)
        header.putLong(token.size.toLong())
        return header.array().copyOf(header.position()) + token
    }

    fun unpackEncryptedBackup(data: ByteArray, passphrase: String): ByteArray {
        val headerFloor = MAGIC.size + 1 + 4 + 1 + 1 + 8
        if (data.size < headerFloor) {
            throw InvalidContainerException("Not a valid Integral backup file.")
        }
        if (!data.copyOfRange(0, MAGIC.size).contentEquals(MAGIC)) {
            throw InvalidContainerException("Not a valid Integral backup file.")
        }
        var pos = MAGIC.size
        val version = data[pos].toInt() and 0xFF
        if (version != FORMAT_VERSION) {
            throw InvalidContainerException("Unsupported encrypted backup version: $version")
        }
        pos += 1
        val iterations = ByteBuffer.wrap(data, pos, 4).order(ByteOrder.BIG_ENDIAN).int
        pos += 4
        val saltLen = data[pos].toInt() and 0xFF
        pos += 1
        if (saltLen <= 0 || saltLen > 64) {
            throw InvalidContainerException("Encrypted backup header is invalid.")
        }
        if (pos + saltLen + 8 > data.size) {
            throw InvalidContainerException("Encrypted backup header is invalid.")
        }
        val salt = data.copyOfRange(pos, pos + saltLen)
        pos += saltLen
        val ctLen = ByteBuffer.wrap(data, pos, 8).order(ByteOrder.BIG_ENDIAN).long
        pos += 8
        if (ctLen <= 0 || pos + ctLen != data.size.toLong()) {
            throw InvalidContainerException("Encrypted backup header is invalid.")
        }
        val tokenAscii = data.copyOfRange(pos, data.size)
        val token = decodeFernetTokenAscii(tokenAscii)
        val normalized = normalizePassphrase(passphrase)
        val fernetKey = try {
            BackupKeyDerivation.deriveFernetKey(normalized, salt, iterations)
        } catch (_: IllegalArgumentException) {
            throw InvalidContainerException("Encrypted backup uses unsupported KDF parameters.")
        }
        return try {
            Fernet.decrypt(token, fernetKey)
        } catch (_: Exception) {
            throw WrongPassphraseException()
        }
    }

    private fun decodeFernetTokenAscii(tokenAscii: ByteArray): ByteArray {
        val s = String(tokenAscii, Charsets.US_ASCII).trim()
        return try {
            Base64.getUrlDecoder().decode(padBase64(s))
        } catch (_: IllegalArgumentException) {
            throw InvalidContainerException("Encrypted backup header is invalid.")
        }
    }

    private fun padBase64(s: String): String {
        val mod = s.length % 4
        return if (mod == 0) s else s + "=".repeat(4 - mod)
    }
}