package com.earthboundtrev.integral.spike.sync

import org.json.JSONObject
import java.nio.charset.StandardCharsets
import java.util.Base64

/**
 * Decodes desktop pairing invites (`integral-pair-v1.*`) from #387 / sync_pairing_store.py.
 */
object PairingInvite {
    const val PREFIX = "integral-pair-v1."

    data class Invite(
        val host: String,
        val port: Int,
        val desktopFingerprintHex: String,
        val token: String,
        val expiresAtUnix: Long,
    )

    class InvalidInviteException(message: String) : Exception(message)

    fun decode(text: String): Invite {
        var raw = text.trim()
        if (raw.lowercase().startsWith(PREFIX)) {
            raw = raw.substring(PREFIX.length)
        }
        val pad = "=".repeat((-raw.length % 4 + 4) % 4)
        val decoded = try {
            Base64.getUrlDecoder().decode(raw + pad)
        } catch (_: IllegalArgumentException) {
            throw InvalidInviteException("Invalid pairing code.")
        }
        val json = try {
            JSONObject(String(decoded, StandardCharsets.UTF_8))
        } catch (_: Exception) {
            throw InvalidInviteException("Invalid pairing code.")
        }
        if (json.optInt("v", 0) != 1) {
            throw InvalidInviteException("Invalid pairing code.")
        }
        return Invite(
            host = json.optString("h", ""),
            port = json.optInt("p", 0),
            desktopFingerprintHex = json.optString("f", "").lowercase(),
            token = json.optString("t", ""),
            expiresAtUnix = json.optLong("e", 0L),
        )
    }
}