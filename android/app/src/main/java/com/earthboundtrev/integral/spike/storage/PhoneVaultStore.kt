package com.earthboundtrev.integral.spike.storage

import com.earthboundtrev.integral.spike.crypto.IntgrbakContainer
import com.earthboundtrev.integral.spike.local.PhoneLocalState
import com.earthboundtrev.integral.spike.sync.SyncZipReader
import com.earthboundtrev.integral.spike.sync.SyncZipWriter
import java.nio.charset.StandardCharsets

/**
 * Encrypted local vault: INTGRBAK-wrapped zip (`phone_state.json`), outer blob in Keystore AES-GCM.
 */
class PhoneVaultStore(context: android.content.Context) {
    private val blobStore = EncryptedBundleStore(context, KEY_ALIAS, BLOB_NAME, META_NAME)

    fun hasVault(): Boolean = blobStore.hasStoredContainer()

    fun clear() = blobStore.clear()

    fun loadState(passphrase: String): PhoneLocalState {
        val container = blobStore.loadEncryptedContainer()
            ?: throw VaultException("No local data found. Set a passphrase to begin.")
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
        private const val PHONE_STATE_MEMBER = "phone_state.json"
        private const val KEY_ALIAS = "integral_phone_vault_key"
        private const val BLOB_NAME = "phone_vault.enc"
        private const val META_NAME = "phone_vault.iv"
    }
}