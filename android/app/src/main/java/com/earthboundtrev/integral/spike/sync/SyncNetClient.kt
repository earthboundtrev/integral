package com.earthboundtrev.integral.spike.sync

import org.json.JSONObject
import java.io.BufferedReader
import java.io.InputStreamReader
import java.net.InetSocketAddress
import java.net.Socket
import java.security.KeyStore
import java.security.MessageDigest
import java.security.cert.CertificateException
import java.security.cert.X509Certificate
import javax.net.ssl.KeyManagerFactory
import javax.net.ssl.SSLContext
import javax.net.ssl.SSLSocket
import javax.net.ssl.TrustManager
import javax.net.ssl.X509TrustManager

class SyncNetException(val userMessage: String, val reason: String = "protocol") : Exception(userMessage)

object SyncNetClient {
    private const val READ_TIMEOUT_MS = 30_000
    private const val CONNECT_TIMEOUT_MS = 15_000
    private const val PROTOCOL_VERSION = 1
    private const val MAX_SYNC_BYTES = 512L * 1024 * 1024

    data class PairHelloResult(
        val type: String,
        val matchCode: String?,
        val message: String?,
        val serverCertPem: String,
    )

    fun pairHello(
        invite: PairingInvite.Invite,
        clientIdentity: TlsIdentity,
        deviceId: String,
        deviceName: String,
    ): PairHelloResult {
        if (invite.expiresAtUnix < System.currentTimeMillis() / 1000) {
            throw SyncNetException(SyncNetCopy.PAIRING_EXPIRED, "expired")
        }
        if (invite.host.isBlank() || invite.port <= 0 || invite.token.isBlank()) {
            throw SyncNetException(SyncNetCopy.CANT_FIND_COMPUTER, "invite")
        }
        return useTls(invite.host, invite.port, clientIdentity, trustFingerprint = invite.desktopFingerprintHex) { ssl ->
            writeLine(
                ssl,
                JSONObject()
                    .put("type", "pair_hello")
                    .put("token", invite.token)
                    .put("device_id", deviceId)
                    .put("device_name", deviceName)
                    .put("cert_pem", clientIdentity.certPem),
            )
            val line = readLine(ssl) ?: throw SyncNetException(SyncNetCopy.CANT_FIND_COMPUTER, "protocol")
            val msg = JSONObject(line)
            val serverCert = ssl.session.peerCertificates.firstOrNull() as? X509Certificate
                ?: throw SyncNetException(SyncNetCopy.CANT_FIND_COMPUTER, "cert")
            val serverPem = pemFromCert(serverCert)
            PairHelloResult(
                type = msg.optString("type", ""),
                matchCode = msg.optString("match_code", null),
                message = msg.optString("message", null),
                serverCertPem = serverPem,
            )
        }
    }

    fun pushSyncPayload(
        host: String,
        port: Int,
        serverFingerprint: String,
        trustedServerCertPem: String,
        clientIdentity: TlsIdentity,
        payload: ByteArray,
    ): JSONObject {
        if (host.isBlank() || port <= 0) {
            throw SyncNetException(SyncNetCopy.CANT_FIND_COMPUTER, "host")
        }
        if (payload.size > MAX_SYNC_BYTES) {
            throw SyncNetException("Sync file is too large for Wi-Fi transfer.", "size")
        }
        val digest = MessageDigest.getInstance("SHA-256").digest(payload)
            .joinToString("") { "%02x".format(it) }
        return useTls(
            host,
            port,
            clientIdentity,
            trustCertPem = trustedServerCertPem,
            trustFingerprint = serverFingerprint,
        ) { ssl ->
            writeLine(
                ssl,
                JSONObject()
                    .put("type", "sync_push")
                    .put("length", payload.size)
                    .put("sha256", digest)
                    .put("v", PROTOCOL_VERSION),
            )
            ssl.outputStream.write(payload)
            ssl.outputStream.flush()
            writeLine(ssl, JSONObject().put("type", "sync_end"))
            val line = readLine(ssl) ?: throw SyncNetException(SyncNetCopy.CONNECTION_DROPPED, "truncated")
            JSONObject(line)
        }
    }

    private inline fun <T> useTls(
        host: String,
        port: Int,
        clientIdentity: TlsIdentity,
        trustFingerprint: String,
        trustCertPem: String? = null,
        block: (SSLSocket) -> T,
    ): T {
        val socket = Socket()
        try {
            socket.connect(InetSocketAddress(host, port), CONNECT_TIMEOUT_MS)
            socket.soTimeout = READ_TIMEOUT_MS
            val ctx = sslContext(clientIdentity, trustFingerprint, trustCertPem)
            val ssl = ctx.socketFactory.createSocket(socket, host, port, true) as SSLSocket
            ssl.useClientMode = true
            ssl.enabledProtocols = arrayOf("TLSv1.3")
            ssl.startHandshake()
            val peer = ssl.session.peerCertificates.firstOrNull() as? X509Certificate
                ?: throw SyncNetException(SyncNetCopy.CANT_FIND_COMPUTER, "fingerprint")
            val fp = MessageDigest.getInstance("SHA-256").digest(peer.encoded)
                .joinToString("") { "%02x".format(it) }
            if (fp != trustFingerprint.trim().lowercase()) {
                throw SyncNetException(SyncNetCopy.CANT_FIND_COMPUTER, "fingerprint")
            }
            return block(ssl)
        } catch (e: java.net.SocketTimeoutException) {
            throw SyncNetException(SyncNetCopy.GUEST_WIFI, "timeout")
        } catch (e: java.net.ConnectException) {
            throw SyncNetException(SyncNetCopy.GUEST_WIFI, "connect")
        } catch (e: SyncNetException) {
            throw e
        } catch (_: javax.net.ssl.SSLException) {
            throw SyncNetException(SyncNetCopy.CANT_FIND_COMPUTER, "ssl")
        } catch (_: Exception) {
            throw SyncNetException(SyncNetCopy.CONNECTION_DROPPED, "io")
        } finally {
            try {
                socket.close()
            } catch (_: Exception) {
            }
        }
    }

    private fun sslContext(
        identity: TlsIdentity,
        pinFingerprint: String,
        pinCertPem: String?,
    ): SSLContext {
        val cert = TlsIdentityFactory.parseCertPem(identity.certPem)
        val key = TlsIdentityFactory.privateKeyFromPem(identity.keyPem)
        val ks = KeyStore.getInstance(KeyStore.getDefaultType())
        ks.load(null, null)
        ks.setKeyEntry("client", key, CharArray(0), arrayOf(cert))
        val kmf = KeyManagerFactory.getInstance(KeyManagerFactory.getDefaultAlgorithm())
        kmf.init(ks, CharArray(0))

        val pinFp = pinFingerprint.trim().lowercase()
        val pinCert = pinCertPem?.let { TlsIdentityFactory.parseCertPem(it) }
        val trust = object : X509TrustManager {
            override fun checkClientTrusted(chain: Array<out X509Certificate>?, authType: String?) = Unit
            override fun getAcceptedIssuers(): Array<X509Certificate> = emptyArray()
            override fun checkServerTrusted(chain: Array<out X509Certificate>?, authType: String?) {
                val server = chain?.firstOrNull() ?: throw CertificateException("no cert")
                if (pinCert != null && server != pinCert && !server.encoded.contentEquals(pinCert.encoded)) {
                    throw CertificateException("pin mismatch")
                }
                val fp = MessageDigest.getInstance("SHA-256").digest(server.encoded)
                    .joinToString("") { "%02x".format(it) }
                if (fp != pinFp) throw CertificateException("fp mismatch")
            }
        }
        return SSLContext.getInstance("TLSv1.3").apply {
            init(kmf.keyManagers, arrayOf<TrustManager>(trust), null)
        }
    }

    private fun readLine(ssl: SSLSocket): String? {
        val reader = BufferedReader(InputStreamReader(ssl.inputStream, Charsets.UTF_8))
        return reader.readLine()
    }

    private fun writeLine(ssl: SSLSocket, obj: JSONObject) {
        val line = obj.toString() + "\n"
        ssl.outputStream.write(line.toByteArray(Charsets.UTF_8))
        ssl.outputStream.flush()
    }

    private fun pemFromCert(cert: X509Certificate): String {
        val b64 = android.util.Base64.encodeToString(cert.encoded, android.util.Base64.NO_WRAP)
        return buildString {
            append("-----BEGIN CERTIFICATE-----\n")
            b64.chunked(64).forEach { append(it).append('\n') }
            append("-----END CERTIFICATE-----\n")
        }
    }
}