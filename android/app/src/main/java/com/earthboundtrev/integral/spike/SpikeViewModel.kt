package com.earthboundtrev.integral.spike

import android.app.Application
import android.net.Uri
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import com.earthboundtrev.integral.spike.storage.EncryptedBundleStore
import com.earthboundtrev.integral.spike.sync.SyncBundle
import com.earthboundtrev.integral.spike.sync.SyncFileReader
import com.earthboundtrev.integral.spike.telemetry.SpikeMetrics
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

class SpikeViewModel(app: Application) : AndroidViewModel(app) {
    private val store = EncryptedBundleStore(app)
    private val metrics = SpikeMetrics(app)

    private val _uiState = MutableStateFlow<UiState>(UiState.NeedFile)
    val uiState: StateFlow<UiState> = _uiState.asStateFlow()

    private var selectedUri: Uri? = null

    init {
        _uiState.value = if (store.hasStoredContainer()) {
            UiState.NeedPassphrase(fileLabel = "stored sync file", pickedNewFile = false)
        } else {
            UiState.NeedFile
        }
    }

    fun recordColdStart(elapsedRealtimeAtCreate: Long) {
        metrics.recordColdStartMs(SpikeMetrics.coldStartSince(elapsedRealtimeAtCreate))
    }

    fun onSyncFilePicked(uri: Uri) {
        viewModelScope.launch {
            _uiState.value = UiState.LoadingFile
            selectedUri = uri
            _uiState.value = UiState.NeedPassphrase(
                fileLabel = uri.lastPathSegment ?: "sync file",
                pickedNewFile = true,
            )
        }
    }

    fun unlock(passphrase: String) {
        viewModelScope.launch {
            _uiState.value = UiState.Unlocking
            val unlockStart = System.nanoTime()
            val outcome = withContext(Dispatchers.Default) {
                val container = resolveContainerBytes() ?: return@withContext UnlockOutcome.MissingFile
                val result = SyncFileReader.unlockContainer(container, passphrase)
                when (result) {
                    is SyncFileReader.UnlockResult.Error -> UnlockOutcome.Failed(result.message)
                    is SyncFileReader.UnlockResult.Success -> {
                        withContext(Dispatchers.IO) {
                            store.saveEncryptedContainer(container)
                        }
                        UnlockOutcome.Ok(result.bundle)
                    }
                }
            }
            val unlockMs = (System.nanoTime() - unlockStart) / 1_000_000
            metrics.recordUnlockMs(unlockMs)
            when (outcome) {
                is UnlockOutcome.MissingFile -> _uiState.value = UiState.NeedFile
                is UnlockOutcome.Failed -> _uiState.value = UiState.NeedPassphrase(
                    fileLabel = selectedUri?.lastPathSegment ?: "sync file",
                    pickedNewFile = selectedUri != null,
                    error = outcome.message,
                )
                is UnlockOutcome.Ok -> {
                    val listStart = System.nanoTime()
                    _uiState.value = UiState.Unlocked(outcome.bundle)
                    metrics.recordUnlockToListMs((System.nanoTime() - listStart) / 1_000_000 + unlockMs)
                }
            }
        }
    }

    fun lock() {
        _uiState.value = UiState.NeedPassphrase(
            fileLabel = selectedUri?.lastPathSegment ?: "stored sync file",
            pickedNewFile = false,
        )
    }

    private suspend fun resolveContainerBytes(): ByteArray? = withContext(Dispatchers.IO) {
        selectedUri?.let { uri ->
            readUriBytes(uri)
        } ?: store.loadEncryptedContainer()
    }

    private suspend fun readUriBytes(uri: Uri): ByteArray? = withContext(Dispatchers.IO) {
        try {
            getApplication<Application>().contentResolver.openInputStream(uri)?.use { input ->
                input.readBytes().takeIf { it.isNotEmpty() }
            }
        } catch (_: Exception) {
            null
        }
    }

    private sealed interface UnlockOutcome {
        data object MissingFile : UnlockOutcome
        data class Failed(val message: String) : UnlockOutcome
        data class Ok(val bundle: SyncBundle) : UnlockOutcome
    }

    sealed interface UiState {
        data object NeedFile : UiState
        data object LoadingFile : UiState
        data class NeedPassphrase(
            val fileLabel: String,
            val pickedNewFile: Boolean,
            val error: String? = null,
        ) : UiState
        data object Unlocking : UiState
        data class Unlocked(val bundle: SyncBundle) : UiState
    }
}