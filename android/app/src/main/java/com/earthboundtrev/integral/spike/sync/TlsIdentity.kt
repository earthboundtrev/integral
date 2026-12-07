package com.earthboundtrev.integral.spike.sync

import org.bouncycastle.asn1.x500.X500Name
import org.bouncycastle.cert.jcajce.JcaX509CertificateConverter
import org.bouncycastle.cert.jcajce.JcaX509v3CertificateBuilder
import org.bouncycastle.jce.provider.BouncyCastleProvider
import org.bouncycastle.operator.jcajce.JcaContentSignerBuilder
import java.io.StringWriter
import java.math.BigInteger
import java.security.KeyPair
import java.security.KeyPairGenerator
import java.security.MessageDigest
import java.security.PrivateKey
import java.security.Security
import java.security.cert.X509Certificate
import java.util.Date
import java.util.concurrent.TimeUnit

data class TlsIdentity(
    val certPem: String,
    val keyPem: String,
    val fingerprintHex: String,
)

object TlsIdentityFactory {
    init {
        if (Security.getProvider(BouncyCastleProvider.PROVIDER_NAME) == null) {
            Security.addProvider(BouncyCastleProvider())
        }
    }

    fun generate(deviceLabel: String = "Integral Phone Sync"): TlsIdentity {
        val keyPair = KeyPairGenerator.getInstance("RSA").apply {
            initialize(2048)
        }.generateKeyPair()
        val cert = selfSignedCert(keyPair, deviceLabel)
        val certPem = certToPem(cert)
        val keyPem = keyToPem(keyPair.private)
        return TlsIdentity(
            certPem = certPem,
            keyPem = keyPem,
            fingerprintHex = certFingerprintHex(certPem),
        )
    }

    fun certFingerprintHex(certPem: String): String {
        val cert = parseCertPem(certPem)
        val der = cert.encoded
        return MessageDigest.getInstance("SHA-256")
            .digest(der)
            .joinToString("") { "%02x".format(it) }
    }

    fun parseCertPem(certPem: String): X509Certificate {
        val factory = java.security.cert.CertificateFactory.getInstance("X.509")
        return factory.generateCertificate(certPem.trim().byteInputStream()) as X509Certificate
    }

    fun privateKeyFromPem(keyPem: String): PrivateKey {
        val pem = org.bouncycastle.openssl.PEMParser(keyPem.reader()).use { parser ->
            parser.readObject()
        }
        val converter = org.bouncycastle.openssl.jcajce.JcaPEMKeyConverter()
            .setProvider(BouncyCastleProvider.PROVIDER_NAME)
        return when (pem) {
            is org.bouncycastle.openssl.PEMKeyPair ->
                converter.getPrivateKey(pem.privateKeyInfo)
            is org.bouncycastle.asn1.pkcs.PrivateKeyInfo ->
                converter.getPrivateKey(pem)
            else -> throw IllegalArgumentException("Unsupported private key PEM")
        }
    }

    private fun selfSignedCert(keyPair: KeyPair, cn: String): X509Certificate {
        val now = Date()
        val until = Date(now.time + TimeUnit.DAYS.toMillis(3650))
        val subject = X500Name("O=Integral,CN=$cn")
        val serial = BigInteger.valueOf(System.currentTimeMillis())
        val builder = JcaX509v3CertificateBuilder(
            subject,
            serial,
            now,
            until,
            subject,
            keyPair.public,
        )
        val signer = JcaContentSignerBuilder("SHA256WithRSA")
            .setProvider(BouncyCastleProvider.PROVIDER_NAME)
            .build(keyPair.private)
        val holder = builder.build(signer)
        return JcaX509CertificateConverter()
            .setProvider(BouncyCastleProvider.PROVIDER_NAME)
            .getCertificate(holder)
    }

    private fun certToPem(cert: X509Certificate): String {
        val b64 = android.util.Base64.encodeToString(cert.encoded, android.util.Base64.NO_WRAP)
        return buildString {
            append("-----BEGIN CERTIFICATE-----\n")
            b64.chunked(64).forEach { append(it).append('\n') }
            append("-----END CERTIFICATE-----\n")
        }
    }

    private fun keyToPem(privateKey: PrivateKey): String {
        val b64 = android.util.Base64.encodeToString(privateKey.encoded, android.util.Base64.NO_WRAP)
        return buildString {
            append("-----BEGIN PRIVATE KEY-----\n")
            b64.chunked(64).forEach { append(it).append('\n') }
            append("-----END PRIVATE KEY-----\n")
        }
    }
}