package com.earthboundtrev.integral.spike.crypto

import com.earthboundtrev.integral.spike.sync.SyncBundleParser
import com.earthboundtrev.integral.spike.sync.SyncFileReader
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File
import java.util.zip.ZipInputStream

class IntgrbakContainerTest {
    @Test
    fun cryptoRoundtripVector_unpacksInnerZip() {
        val vector = JSONObject(readResource("crypto_roundtrip_001.json"))
        val packed = readResourceBytes("crypto_roundtrip_001.integral-sync.enc")
        val passphrase = vector.getString("passphrase")
        assertTrue(packed.copyOfRange(0, 8).contentEquals("INTGRBAK".toByteArray()))
        val inner = IntgrbakContainer.unpackEncryptedBackup(packed, passphrase)
        val bundleJson = ZipInputStream(inner.inputStream()).use { zis ->
            var bytes: ByteArray? = null
            while (true) {
                val entry = zis.nextEntry ?: break
                if (entry.name == "sync_bundle.json") {
                    bytes = zis.readBytes()
                }
                zis.closeEntry()
            }
            bytes!!
        }
        val bundle = SyncBundleParser.parseSyncInnerZip(inner)
        assertEquals(vector.getJSONObject("inner_sync_bundle").getString("bundle_kind"), bundle.bundleKind)
        assertEquals(0, bundle.dayEntries.size)
        assertEquals(vector.getInt("expected_kdf_iterations"), 600_000)
        assertTrue(bundleJson.isNotEmpty())
    }

    @Test
    fun wrongPassphrase_plainError() {
        val packed = readResourceBytes("crypto_roundtrip_001.integral-sync.enc")
        val result = SyncFileReader.unlockContainer(packed, "wrong-passphrase")
        assertTrue(result is SyncFileReader.UnlockResult.Error)
        assertEquals(
            SyncFileReader.WRONG_SYNC_PASSPHRASE_MESSAGE,
            (result as SyncFileReader.UnlockResult.Error).message,
        )
        assertTrue(IntgrbakContainer.WRONG_PASSPHRASE_MESSAGE.contains("backup"))
    }

    private fun readResource(name: String): String {
        val url = javaClass.classLoader.getResource(name)
            ?: error("missing resource $name")
        return File(url.toURI()).readText(Charsets.UTF_8)
    }

    private fun readResourceBytes(name: String): ByteArray {
        val url = javaClass.classLoader.getResource(name)
            ?: error("missing resource $name")
        return File(url.toURI()).readBytes()
    }
}