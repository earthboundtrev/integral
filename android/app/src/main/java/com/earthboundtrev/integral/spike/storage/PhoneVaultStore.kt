package com.earthboundtrev.integral.spike.storage

import com.earthboundtrev.integral.spike.crypto.IntgrbakContainer
import com.earthboundtrev.integral.spike.reminders.LoggedTodayMarker
import com.earthboundtrev.integral.spike.local.PhoneLocalState
import com.earthboundtrev.integral.spike.sync.SyncZipReader
import com.earthboundtrev.integral.spike.sync.SyncZipWriter
import java.nio.charset.StandardCharsets

/**
 * Encrypted local vault: INTGRBAK-wrapped zip (`phone_state.json`), outer blob in Keystore AES-GCM.
 */
class PhoneVaultStore(context: android.content.Context) {
    private val appContext = context.applicationContext
    private val blobStore = EncryptedBundleStore(appContext, KEY_ALIAS, BLOB_NAME, META_NAME)

    fun hasVault(): Boolean = blobStore.hasStoredContainer()

    /** Vault file exists but Keystore/wrapper decode failed (corrupt or wrong-format blob). */
    fun isVaultUnreadable(): Boolean = hasVault() && blobStore.loadEncryptedContainer() == null

    fun clear() {
        blobStore.clear()
        LoggedTodayMarker.clear(appContext)
    }

    fun loadState(passphrase: String): PhoneLocalState {
        if (!hasVault()) {
            throw VaultException("No local data found. Set a passphrase to begin.")
        }
        val container = blobStore.loadEncryptedContainer()
            ?: throw VaultException(VAULT_UNREADABLE_MESSAGE)
        val innerZip = try {
            IntgrbakContainer.unpackEncryptedBackup(container, passphrase)
        } catch (_: IntgrbakContainer.WrongPassphraseException) {
            throw VaultException(IntgrbakContainer.WRONG_PASSPHRASE_MESSAGE)
        } catch (e: IntgrbakContainer.InvalidContainerException) {
            throw VaultException(e.message ?: "Could not unlock your data.")
        }
        val jsonBytes = try {
            SyncZipReader.readSingleMember(innerZip, PHONE_STATE_MEMBER)
        } catch (e: SyncZipReader.SyncZipException) {
            throw VaultException(e.message ?: "Could not read local data.")
        }
        return PhoneLocalState.fromJson(String(jsonBytes, StandardCharsets.UTF_8))
    }

    fun saveState(state: PhoneLocalState, passphrase: String) {
        val innerZip = SyncZipWriter.writeSingleMember(PHONE_STATE_MEMBER, state.toJson().toByteArray(StandardCharsets.UTF_8))
        val packed = try {
            IntgrbakContainer.packEncryptedBackup(innerZip, passphrase)
        } catch (e: IntgrbakContainer.InvalidContainerException) {
            throw VaultException(e.message ?: "Could not save.")
        }
        blobStore.saveEncryptedContainer(packed)
    }

    class VaultException(message: String) : Exception(message)

    companion object {
        const val VAULT_UNREADABLE_MESSAGE: String =
            "Your vault file could not be read. Clear Integral app storage to set up again, " +
                "or reinstall only if you have a sync export to restore."

        private const val PHONE_STATE_MEMBER = "phone_state.json"
        private const val KEY_ALIAS = "integral_phone_vault_key"
        private const val BLOB_NAME = "phone_vault.enc"
        private const val META_NAME = "phone_vault.iv"
    }
}