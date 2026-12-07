package com.earthboundtrev.integral.spike.sync

import java.io.ByteArrayOutputStream
import java.util.zip.ZipEntry
import java.util.zip.ZipOutputStream

object SyncZipWriter {
    fun writeSingleMember(memberName: String, payload: ByteArray): ByteArray {
        val out = ByteArrayOutputStream()
        ZipOutputStream(out).use { zos ->
            zos.putNextEntry(ZipEntry(memberName))
            zos.write(payload)
            zos.closeEntry()
        }
        return out.toByteArray()
    }

    fun writeSyncBundleJson(jsonUtf8: ByteArray): ByteArray =
        writeSingleMember("sync_bundle.json", jsonUtf8)
}