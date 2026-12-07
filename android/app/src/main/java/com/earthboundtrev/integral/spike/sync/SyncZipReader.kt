package com.earthboundtrev.integral.spike.sync

import java.io.ByteArrayInputStream
import java.util.zip.ZipEntry
import java.util.zip.ZipInputStream

object SyncZipReader {
    class SyncZipException(message: String) : Exception(message)

    private const val MAX_ZIP_MEMBERS = 32
    private const val MAX_MEMBER_BYTES = 200L * 1024L * 1024L
    private const val MAX_TOTAL_UNCOMPRESSED_BYTES = 256L * 1024L * 1024L
    private const val MAX_COMPRESSION_RATIO = 100
    private const val CHUNK_SIZE = 64 * 1024

    fun readSingleMember(zipBytes: ByteArray, memberName: String): ByteArray {
        val names = mutableListOf<String>()
        var target: ByteArray? = null
        var totalUncompressed = 0L
        ZipInputStream(ByteArrayInputStream(zipBytes)).use { zis ->
            while (true) {
                val entry = zis.nextEntry ?: break
                if (!entry.isDirectory) {
                    val name = entry.name
                    names.add(name)
                    validateMemberCount(names.size)
                    validateEntry(entry)
                    val payload = readEntryBytes(zis, entry)
                    totalUncompressed += payload.size
                    if (totalUncompressed > MAX_TOTAL_UNCOMPRESSED_BYTES) {
                        throw SyncZipException("This file is too large to import safely.")
                    }
                    if (name == memberName) {
                        target = payload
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

    private fun validateMemberCount(count: Int) {
        if (count > MAX_ZIP_MEMBERS) {
            throw SyncZipException("This file has too many archive members.")
        }
    }

    internal fun validateEntryForTests(entry: ZipEntry) {
        validateEntry(entry)
    }

    private fun validateEntry(entry: ZipEntry) {
        val declared = entry.size
        if (declared >= 0 && declared > MAX_MEMBER_BYTES) {
            throw SyncZipException("This file is too large to import safely.")
        }
        val compressed = entry.compressedSize
        if (declared > 0 && compressed > 0) {
            val ratio = declared / compressed
            if (ratio > MAX_COMPRESSION_RATIO) {
                throw SyncZipException("This file has suspicious compression.")
            }
        }
    }

    private fun readEntryBytes(zis: ZipInputStream, entry: ZipEntry): ByteArray {
        val declared = entry.size
        if (declared >= 0) {
            if (declared > MAX_MEMBER_BYTES) {
                throw SyncZipException("This file is too large to import safely.")
            }
            if (declared == 0L) {
                return ByteArray(0)
            }
            val buf = ByteArray(declared.toInt())
            var offset = 0
            while (offset < buf.size) {
                val read = zis.read(buf, offset, buf.size - offset)
                if (read < 0) {
                    throw SyncZipException("This file isn't a valid Integral sync file.")
                }
                offset += read
            }
            return buf
        }
        val out = java.io.ByteArrayOutputStream()
        var total = 0L
        val chunk = ByteArray(CHUNK_SIZE)
        while (true) {
            val read = zis.read(chunk)
            if (read < 0) {
                break
            }
            total += read
            if (total > MAX_MEMBER_BYTES) {
                throw SyncZipException("This file is too large to import safely.")
            }
            out.write(chunk, 0, read)
        }
        return out.toByteArray()
    }
}