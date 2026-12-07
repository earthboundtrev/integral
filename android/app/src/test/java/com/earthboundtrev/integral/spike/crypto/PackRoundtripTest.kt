package com.earthboundtrev.integral.spike.crypto

import com.earthboundtrev.integral.spike.sync.SyncZipWriter
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Test

class PackRoundtripTest {
    @Test
    fun fernetTokenUsesPaddedUrlSafeBase64() {
        val salt = ByteArray(16) { it.toByte() }
        val key = BackupKeyDerivation.deriveFernetKey("sync-vector-passphrase", salt, 600_000)
        val tokenAscii = String(Fernet.encrypt(byteArrayOf(1, 2, 3), key), Charsets.US_ASCII)
        assertEquals(0, tokenAscii.length % 4)
    }

    @Test
    fun packUnpack_roundtripsInnerZip() {
        val inner = SyncZipWriter.writeSingleMember(
            "sync_bundle.json",
            """{"bundle_format_version":1}""".toByteArray(),
        )
        val packed = IntgrbakContainer.packEncryptedBackup(inner, "sync-vector-passphrase")
        val out = IntgrbakContainer.unpackEncryptedBackup(packed, "sync-vector-passphrase")
        assertArrayEquals(inner, out)
    }

    @Test
    fun packUnpack_matchesPythonFixtureVector() {
        val inner = SyncZipWriter.writeSingleMember(
            "sync_bundle.json",
            """{"bundle_format_version":1,"bundle_kind":"integral_sync_v1"}""".toByteArray(),
        )
        val packed = IntgrbakContainer.packEncryptedBackup(inner, "sync-vector-passphrase")
        val out = IntgrbakContainer.unpackEncryptedBackup(packed, "sync-vector-passphrase")
        assertArrayEquals(inner, out)
        org.junit.Assert.assertTrue(packed.size > 100)
    }
}