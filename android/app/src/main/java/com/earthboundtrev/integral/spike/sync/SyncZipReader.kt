package com.earthboundtrev.integral.spike.sync

import java.io.ByteArrayInputStream
import java.util.zip.ZipInputStream

object SyncZipReader {
    class SyncZipException(message: String) : Exception(message)

    fun readSingleMember(zipBytes: ByteArray, memberName: String): ByteArray {
        val names = mutableListOf<String>()
        var target: ByteArray? = null
        ZipInputStream(ByteArrayInputStream(zipBytes)).use { zis ->
            while (true) {
                val entry = zis.nextEntry ?: break
                if (!entry.isDirectory) {
                    val name = entry.name
                    names.add(name)
                    if (name == memberName) {
                        target = zis.readBytes()
                    } else {
                        zis.readBytes()
                    }
                }
                zis.closeEntry()
            }
        }
        if (names.contains("manifest.json") || names.contains("config.json")) {
            throw SyncZipException("This file is a full backup, not a sync file.")
        }
        if (target == null) {
            throw SyncZipException("This file isn't a valid Integral sync file.")
        }
        val extras = names.filter { it != memberName }
        if (extras.isNotEmpty()) {
            throw SyncZipException("This file isn't a valid Integral sync file.")
        }
        return target!!
    }
}