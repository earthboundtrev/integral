package com.earthboundtrev.integral.spike.sync

import com.earthboundtrev.integral.spike.crypto.IntgrbakContainer

object SyncFileReader {
    const val MAX_CONTAINER_BYTES: Long = 512L * 1024L * 1024L

    const val INVALID_SYNC_FILE_MESSAGE: String =
        "This file isn't a valid Integral sync file. " +
            "Export a new sync file on your other device, then try again."
    const val WRONG_SYNC_PASSPHRASE_MESSAGE: String =
        "That passphrase didn't open this sync file. " +
            "Type the passphrase from the device that made the file, then try again."

    sealed class UnlockResult {
        data class Success(val bundle: SyncBundle) : UnlockResult()
        data class Error(val message: String) : UnlockResult()
    }

    fun unlockContainer(container: ByteArray, passphrase: String): UnlockResult {
        if (container.isEmpty()) {
            return UnlockResult.Error(INVALID_SYNC_FILE_MESSAGE)
        }
        if (container.size > MAX_CONTAINER_BYTES) {
            return UnlockResult.Error(INVALID_SYNC_FILE_MESSAGE)
        }
        val normalized = IntgrbakContainer.normalizePassphrase(passphrase)
        if (normalized.isBlank()) {
            return UnlockResult.Error("Passphrase is required.")
        }
        val innerZip = try {
            IntgrbakContainer.unpackEncryptedBackup(container, normalized)
        } catch (_: IntgrbakContainer.WrongPassphraseException) {
            return UnlockResult.Error(WRONG_SYNC_PASSPHRASE_MESSAGE)
        } catch (_: IntgrbakContainer.InvalidContainerException) {
            return UnlockResult.Error(INVALID_SYNC_FILE_MESSAGE)
        }
        val bundle = try {
            SyncBundleParser.parseSyncInnerZip(innerZip)
        } catch (_: SyncBundleParser.InvalidBundleException) {
            return UnlockResult.Error(INVALID_SYNC_FILE_MESSAGE)
        } catch (e: SyncZipReader.SyncZipException) {
            val message = e.message.orEmpty()
            if (message.contains("full backup", ignoreCase = true)) {
                return UnlockResult.Error(message)
            }
            return UnlockResult.Error(INVALID_SYNC_FILE_MESSAGE)
        }
        return UnlockResult.Success(bundle)
    }
}