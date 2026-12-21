package com.earthboundtrev.integral.spike.sync

import org.bouncycastle.jce.provider.BouncyCastleProvider
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.security.Provider
import java.security.Security
import java.security.interfaces.RSAPrivateKey

/** Issue #448: bundled BouncyCastle must work when a platform stub occupies the "BC" name. */
class TlsIdentityFactoryTest {

    private class StubBcProvider : Provider("BC", 1.0, "test stub")

    @Test
    fun generate_selfVerifyingRsa2048Sha256_andPrivateKeyRoundTrip_withPlatformBcStub() {
        val stub = StubBcProvider()
        Security.addProvider(stub)
        try {
            val identity = TlsIdentityFactory.generate()
            val cert = TlsIdentityFactory.parseCertPem(identity.certPem)
            val privateKey = TlsIdentityFactory.privateKeyFromPem(identity.keyPem)
            val roundTripped = TlsIdentityFactory.privateKeyFromPem(identity.keyPem)

            assertEquals("RSA", privateKey.algorithm)
            assertEquals(2048, (privateKey as RSAPrivateKey).modulus.bitLength())
            assertTrue(cert.sigAlgName.equals("SHA256withRSA", ignoreCase = true))
            cert.verify(cert.publicKey)
            assertEquals(privateKey.encoded.toList(), roundTripped.encoded.toList())

            val expectedFp = TlsIdentityFactory.certFingerprintHex(identity.certPem)
            assertEquals(expectedFp, identity.fingerprintHex)
        } finally {
            Security.removeProvider(BouncyCastleProvider.PROVIDER_NAME)
        }
    }
}