package com.earthboundtrev.integral.spike.sync

/** User-visible strings aligned with sync_pairing_store.py (#387). */
object SyncNetCopy {
    const val PAIRING_EXPIRED =
        "This code expired. On your computer, start again to get a new one. Nothing was connected."
    const val TOO_MANY_TRIES =
        "Too many tries. On your computer, press Cancel and start again to get a new code. " +
            "Nothing was connected."
    const val CONNECTION_DROPPED =
        "The connection dropped, so nothing was changed on either device. " +
            "Check the Wi-Fi and press Sync now to try again."
    const val GUEST_WIFI =
        "Can't reach the other device. If this is a guest or hotel Wi-Fi, devices may be blocked " +
            "from talking to each other. Use the same home Wi-Fi, or use Export file / Import file " +
            "instead. Nothing was changed."
    const val CANT_FIND_COMPUTER =
        "Can't find your computer. Check that both are on the same Wi-Fi and that Sync is open on " +
            "the computer, then try again."

    fun wrongTokenMessage(triesLeft: Int): String {
        if (triesLeft <= 0) return TOO_MANY_TRIES
        return "That didn't match. Check the code on your computer and try again. ($triesLeft tries left)"
    }

    fun formatShortFingerprint(fingerprintHex: String): String {
        val text = fingerprintHex.trim().lowercase()
        if (text.length < 8) return "????-????"
        val chunk = text.substring(0, 8).uppercase()
        return "${chunk.substring(0, 4)}-${chunk.substring(4, 8)}"
    }

    fun pairingMatchCode(desktopFp: String, peerFp: String, token: String): String {
        val payload = "$desktopFp:$peerFp:$token"
        val digest = java.security.MessageDigest.getInstance("SHA-256")
            .digest(payload.toByteArray(Charsets.UTF_8))
            .joinToString("") { "%02x".format(it) }
        return formatShortFingerprint(digest)
    }
}