package com.earthboundtrev.integral.spike.sync

import com.earthboundtrev.integral.spike.crypto.IntgrbakContainer

object SyncFileReader {
    const val MAX_CONTAINER_BYTES: Long = 512L * 1024L * 1024L

    sealed class UnlockResult {
        data class Success(val bundle: SyncBundle) : UnlockResult()
        data class Error(val message: String) : UnlockResult()
    }

    fun unlockContainer(container: ByteArray, passphrase: String): UnlockResult {
        if (container.isEmpty()) {
            return UnlockResult.Error("This file isn't a valid Integral sync file.")
        }
        if (container.size > MAX_CONTAINER_BYTES) {
            return UnlockResult.Error("This file isn't a valid Integral sync file.")
        }
        val normalized = IntgrbakContainer.normalizePassphrase(passphrase)
        if (normalized.isBlank()) {
            return UnlockResult.Error("Passphrase is required.")
        }
        val innerZip = try {
            IntgrbakContainer.unpackEncryptedBackup(container, normalized)
        } catch (_: IntgrbakContainer.WrongPassphraseException) {
            return UnlockResult.Error(IntgrbakContainer.WRONG_PASSPHRASE_MESSAGE)
        } catch (e: IntgrbakContainer.InvalidContainerException) {
            return UnlockResult.Error(e.message ?: "This file isn't a valid Integral sync file.")
        }
        val bundle = try {
            SyncBundleParser.parseSyncInnerZip(innerZip)
        } catch (e: SyncBundleParser.InvalidBundleException) {
            return UnlockResult.Error(e.message ?: "This file isn't a valid Integral sync file.")
        } catch (e: SyncZipReader.SyncZipException) {
            return UnlockResult.Error(e.message ?: "This file isn't a valid Integral sync file.")
        }
        return UnlockResult.Success(bundle)
    }
}