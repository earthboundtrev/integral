package com.earthboundtrev.integral.spike.sync

import android.content.Context
import com.earthboundtrev.integral.spike.crypto.BackupKeyDerivation
import com.earthboundtrev.integral.spike.crypto.Fernet
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.nio.charset.StandardCharsets
import java.security.SecureRandom
import java.util.UUID

/**
 * Phone-side pinned desktop certs and TLS client identity, encrypted with vault passphrase
 * (Fernet + PBKDF2 390k — mirrors desktop sync_pairing_store sidecar semantics).
 */
class PhonePairingStore(context: Context) {
    private val file = File(context.applicationContext.filesDir, STORE_NAME)

    data class PinnedDesktop(
        val deviceId: String,
        val displayName: String,
        val host: String,
        val certFingerprint: String,
        val certPem: String,
        val pinnedAt: String,
    )

    fun listPinnedDesktops(): List<PinnedDesktop> {
        val root = readPlainDocument() ?: return emptyList()
        val peers = root.optJSONArray("desktops") ?: return emptyList()
        return (0 until peers.length()).mapNotNull { i ->
            val o = peers.optJSONObject(i) ?: return@mapNotNull null
            val fp = o.optString("cert_fingerprint", "").lowercase()
            val cert = o.optString("cert_pem", "")
            val id = o.optString("device_id", "")
            if (fp.isBlank() || cert.isBlank() || id.isBlank()) return@mapNotNull null
            PinnedDesktop(
                deviceId = id,
                displayName = o.optString("display_name", "Computer"),
                host = o.optString("host", ""),
                certFingerprint = fp,
                certPem = cert,
                pinnedAt = o.optString("pinned_at", ""),
            )
        }
    }

    fun loadOrCreateDeviceId(passphrase: String): String {
        val doc = readEncryptedDocument(passphrase) ?: emptyEncryptedDocument()
        val existing = doc.optString("phone_device_id", "")
        if (existing.isNotBlank()) return existing
        val id = newDeviceId()
        doc.put("phone_device_id", id)
        writeEncryptedDocument(passphrase, doc)
        return id
    }

    fun loadOrCreateClientIdentity(passphrase: String): TlsIdentity {
        val doc = readEncryptedDocument(passphrase) ?: emptyEncryptedDocument()
        val cert = doc.optString("phone_cert_pem", "")
        val encKey = doc.optString("phone_key_pem_encrypted", "")
        if (cert.isNotBlank() && encKey.isNotBlank()) {
            val salt = doc.getSalt()
            val keyPem = decryptField(passphrase, salt, encKey)
            return TlsIdentity(cert, keyPem, TlsIdentityFactory.certFingerprintHex(cert))
        }
        val identity = TlsIdentityFactory.generate()
        val salt = doc.getSalt()
        doc.put("phone_cert_pem", identity.certPem)
        doc.put(
            "phone_key_pem_encrypted",
            encryptField(passphrase, salt, identity.keyPem),
        )
        doc.put("phone_fingerprint", identity.fingerprintHex)
        writeEncryptedDocument(passphrase, doc)
        return identity
    }

    fun pinDesktop(
        passphrase: String,
        desktop: PinnedDesktop,
    ) {
        val doc = readEncryptedDocument(passphrase) ?: emptyEncryptedDocument()
        val arr = JSONArray()
        val body = JSONObject()
            .put("device_id", desktop.deviceId)
            .put("display_name", desktop.displayName)
            .put("host", desktop.host)
            .put("cert_fingerprint", desktop.certFingerprint.lowercase())
            .put("cert_pem", desktop.certPem)
            .put("pinned_at", desktop.pinnedAt)
        arr.put(body)
        doc.put("desktops", arr)
        writeEncryptedDocument(passphrase, doc)
    }

    fun unpairAll(passphrase: String) {
        val doc = readEncryptedDocument(passphrase) ?: emptyEncryptedDocument()
        doc.put("desktops", JSONArray())
        val identity = TlsIdentityFactory.generate()
        val salt = doc.getSalt()
        doc.put("phone_cert_pem", identity.certPem)
        doc.put(
            "phone_key_pem_encrypted",
            encryptField(passphrase, salt, identity.keyPem),
        )
        doc.put("phone_fingerprint", identity.fingerprintHex)
        writeEncryptedDocument(passphrase, doc)
    }

    fun unpairOne(passphrase: String, deviceId: String) {
        val doc = readEncryptedDocument(passphrase) ?: return
        val kept = JSONArray()
        val arr = doc.optJSONArray("desktops") ?: JSONArray()
        for (i in 0 until arr.length()) {
            val o = arr.optJSONObject(i) ?: continue
            if (o.optString("device_id") != deviceId) {
                kept.put(o)
            }
        }
        doc.put("desktops", kept)
        writeEncryptedDocument(passphrase, doc)
    }

    private fun readPlainDocument(): JSONObject? {
        if (!file.isFile) return null
        return try {
            JSONObject(file.readText(StandardCharsets.UTF_8))
        } catch (_: Exception) {
            null
        }
    }

    private fun readEncryptedDocument(passphrase: String): JSONObject? {
        if (!file.isFile) return null
        val wrapper = try {
            JSONObject(file.readText(StandardCharsets.UTF_8))
        } catch (_: Exception) {
            return null
        }
        if (wrapper.optInt("format_version") != FORMAT_VERSION) return null
        val saltB64 = wrapper.optString("key_salt_b64", "")
        val enc = wrapper.optString("payload_encrypted", "")
        if (saltB64.isBlank() || enc.isBlank()) return null
        val salt = android.util.Base64.decode(saltB64, android.util.Base64.NO_WRAP)
        val plain = decryptField(passphrase, salt, enc)
        return JSONObject(plain)
    }

    private fun writeEncryptedDocument(passphrase: String, inner: JSONObject) {
        val salt = inner.getSalt()
        val wrapper = JSONObject()
            .put("format_version", FORMAT_VERSION)
            .put("key_salt_b64", android.util.Base64.encodeToString(salt, android.util.Base64.NO_WRAP))
            .put(
                "payload_encrypted",
                encryptField(passphrase, salt, inner.toString()),
            )
        val tmp = File(file.parentFile, "$STORE_NAME.tmp")
        tmp.writeText(wrapper.toString(), StandardCharsets.UTF_8)
        if (!tmp.renameTo(file)) {
            tmp.delete()
            throw java.io.IOException("Could not save pairing data.")
        }
    }

    private fun emptyEncryptedDocument(): JSONObject {
        val salt = ByteArray(SALT_BYTES)
        SecureRandom().nextBytes(salt)
        return JSONObject()
            .put("format_version", INNER_VERSION)
            .put("key_salt_b64", android.util.Base64.encodeToString(salt, android.util.Base64.NO_WRAP))
            .put("phone_cert_pem", "")
            .put("phone_key_pem_encrypted", "")
            .put("phone_fingerprint", "")
            .put("desktops", JSONArray())
    }

    private fun JSONObject.getSalt(): ByteArray {
        val b64 = optString("key_salt_b64", "")
        val decoded = android.util.Base64.decode(b64, android.util.Base64.NO_WRAP)
        if (decoded.size == SALT_BYTES) return decoded
        val salt = ByteArray(SALT_BYTES)
        SecureRandom().nextBytes(salt)
        put("key_salt_b64", android.util.Base64.encodeToString(salt, android.util.Base64.NO_WRAP))
        return salt
    }

    private fun deriveFernetKey(passphrase: String, salt: ByteArray): ByteArray =
        BackupKeyDerivation.deriveFernetKeyPairingStore(passphrase, salt)

    private fun encryptField(passphrase: String, salt: ByteArray, plaintext: String): String {
        val key = deriveFernetKey(passphrase, salt)
        val token = Fernet.encrypt(plaintext.toByteArray(StandardCharsets.UTF_8), key)
        return String(token, StandardCharsets.US_ASCII)
    }

    private fun decryptField(passphrase: String, salt: ByteArray, token: String): String {
        val key = deriveFernetKey(passphrase, salt)
        val plain = Fernet.decrypt(token.toByteArray(StandardCharsets.US_ASCII), key)
        return String(plain, StandardCharsets.UTF_8)
    }

    companion object {
        private const val STORE_NAME = "phone_sync_pairing.json"
        private const val FORMAT_VERSION = 1
        private const val INNER_VERSION = 1
        private const val SALT_BYTES = 16

        fun utcNowIso(): String {
            return java.text.SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss'Z'", java.util.Locale.US)
                .apply { timeZone = java.util.TimeZone.getTimeZone("UTC") }
                .format(java.util.Date())
        }

        fun newDeviceId(): String = UUID.randomUUID().toString()
    }
}