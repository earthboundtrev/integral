package com.earthboundtrev.integral.spike.sync

import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.ByteArrayOutputStream
import java.util.zip.ZipEntry
import java.util.zip.ZipOutputStream

class SyncZipReaderTest {
    @Test
    fun rejectsDeclaredOversizedMember() {
        val entry = ZipEntry("sync_bundle.json")
        entry.size = 250L * 1024L * 1024L
        entry.compressedSize = 1L
        val ex = assertThrows(SyncZipReader.SyncZipException::class.java) {
            SyncZipReader.validateEntryForTests(entry)
        }
        assertTrue(ex.message!!.contains("too large", ignoreCase = true))
    }

    @Test
    fun rejectsSuspiciousCompressionRatio() {
        val entry = ZipEntry("sync_bundle.json")
        entry.size = 8_000_000L
        entry.compressedSize = 64L
        val ex = assertThrows(SyncZipReader.SyncZipException::class.java) {
            SyncZipReader.validateEntryForTests(entry)
        }
        assertTrue(ex.message!!.contains("compression", ignoreCase = true))
    }

    @Test
    fun readsSingleStoredMember() {
        val zip = buildStoredZip("sync_bundle.json", "{\"bundle_kind\":\"integral.sync\"}".toByteArray())
        val bytes = SyncZipReader.readSingleMember(zip, "sync_bundle.json")
        assertTrue(bytes.isNotEmpty())
    }

    private fun buildStoredZip(name: String, payload: ByteArray): ByteArray {
        val out = ByteArrayOutputStream()
        ZipOutputStream(out).use { zos ->
            val entry = ZipEntry(name)
            entry.method = ZipEntry.STORED
            entry.size = payload.size.toLong()
            entry.compressedSize = payload.size.toLong()
            entry.crc = java.util.zip.CRC32().also { it.update(payload) }.value
            zos.putNextEntry(entry)
            zos.write(payload)
            zos.closeEntry()
        }
        return out.toByteArray()
    }
}