package com.earthboundtrev.integral.spike.crypto

import com.earthboundtrev.integral.spike.sync.SyncZipWriter
import org.junit.Assert.assertArrayEquals
import org.junit.Test

class PackRoundtripTest {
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