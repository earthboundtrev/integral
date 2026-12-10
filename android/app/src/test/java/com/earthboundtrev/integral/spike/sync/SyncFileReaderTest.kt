package com.earthboundtrev.integral.spike.sync

import com.earthboundtrev.integral.spike.crypto.IntgrbakContainer
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class SyncFileReaderTest {
    @Test
    fun invalidGarbageFile_usesSyncWording() {
        val result = SyncFileReader.unlockContainer(byteArrayOf(1, 2, 3, 4), "any-passphrase")
        assertTrue(result is SyncFileReader.UnlockResult.Error)
        assertEquals(
            SyncFileReader.INVALID_SYNC_FILE_MESSAGE,
            (result as SyncFileReader.UnlockResult.Error).message,
        )
        assertFalse(result.message.contains("backup", ignoreCase = true))
    }

    @Test
    fun vaultContainerMessage_unchangedForPhoneVault() {
        assertTrue(IntgrbakContainer.WRONG_PASSPHRASE_MESSAGE.contains("backup"))
        assertFalse(IntgrbakContainer.WRONG_PASSPHRASE_MESSAGE.contains("sync file"))
    }
}