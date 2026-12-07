package com.earthboundtrev.integral.spike

import android.app.Application
import android.net.Uri
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import com.earthboundtrev.integral.spike.storage.EncryptedBundleStore
import com.earthboundtrev.integral.spike.sync.SyncBundle
import com.earthboundtrev.integral.spike.sync.SyncFileReader
import com.earthboundtrev.integral.spike.telemetry.SpikeMetrics
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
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
    private var unlockJob: Job? = null
    private var unlockGeneration: Int = 0
    var isInteractive: () -> Boolean = { true }

    init {
        _uiState.value = if (store.hasStoredContainer()) {
            UiState.NeedPassphrase(fileLabel = "stored sync file", pickedNewFile = false)
        } else {
            UiState.NeedFile
        }
    }

    fun recordColdStart(processStartElapsedRealtime: Long) {
        metrics.recordColdStartMs(processStartElapsedRealtime)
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
        unlockJob?.cancel()
        val generation = ++unlockGeneration
        unlockJob = viewModelScope.launch {
            _uiState.value = UiState.Unlocking
            val unlockStart = System.nanoTime()
            val outcome = try {
                withContext(Dispatchers.Default) {
                    when (val resolved = resolveContainerBytes()) {
                        is ContainerBytes.Missing -> UnlockOutcome.MissingFile
                        is ContainerBytes.ReadError -> UnlockOutcome.Failed(resolved.message)
                        is ContainerBytes.Ready -> {
                            val result = SyncFileReader.unlockContainer(resolved.bytes, passphrase)
                            when (result) {
                                is SyncFileReader.UnlockResult.Error -> UnlockOutcome.Failed(result.message)
                                is SyncFileReader.UnlockResult.Success -> {
                                    try {
                                        withContext(Dispatchers.IO) {
                                            store.saveEncryptedContainer(resolved.bytes)
                                        }
                                    } catch (_: Exception) {
                                        return@withContext UnlockOutcome.Failed(
                                            getApplication<Application>().getString(R.string.invalid_sync_file),
                                        )
                                    }
                                    UnlockOutcome.Ok(result.bundle)
                                }
                            }
                        }
                    }
                }
            } catch (_: CancellationException) {
                return@launch
            } catch (_: Exception) {
                UnlockOutcome.Failed(
                    getApplication<Application>().getString(R.string.invalid_sync_file),
                )
            }
            if (generation != unlockGeneration) {
                return@launch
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
                    if (generation != unlockGeneration) return@launch
                    if (!isInteractive()) {
                        _uiState.value = UiState.NeedPassphrase(
                            fileLabel = selectedUri?.lastPathSegment ?: "stored sync file",
                            pickedNewFile = false,
                        )
                        return@launch
                    }
                    val listStart = System.nanoTime()
                    _uiState.value = UiState.Unlocked(outcome.bundle)
                    metrics.recordUnlockToListMs((System.nanoTime() - listStart) / 1_000_000 + unlockMs)
                }
            }
        }
    }

    fun lockFromBackground() {
        if (_uiState.value is UiState.Unlocked) {
            lock()
        }
    }

    fun lock() {
        unlockJob?.cancel()
        unlockGeneration++
        _uiState.value = UiState.NeedPassphrase(
            fileLabel = selectedUri?.lastPathSegment ?: "stored sync file",
            pickedNewFile = false,
        )
    }

    private suspend fun resolveContainerBytes(): ContainerBytes = withContext(Dispatchers.IO) {
        selectedUri?.let { uri ->
            when (val read = readUriBytes(uri)) {
                is UriRead.Missing -> return@withContext ContainerBytes.ReadError(
                    getApplication<Application>().getString(R.string.invalid_sync_file),
                )
                is UriRead.TooLarge -> return@withContext ContainerBytes.ReadError(
                    getApplication<Application>().getString(R.string.invalid_sync_file),
                )
                is UriRead.Ok -> return@withContext ContainerBytes.Ready(read.bytes)
            }
        }
        try {
            val stored = store.loadEncryptedContainer()
            if (stored != null) ContainerBytes.Ready(stored) else ContainerBytes.Missing
        } catch (_: Exception) {
            ContainerBytes.ReadError(
                getApplication<Application>().getString(R.string.invalid_sync_file),
            )
        }
    }

    private suspend fun readUriBytes(uri: Uri): UriRead = withContext(Dispatchers.IO) {
        try {
            getApplication<Application>().contentResolver.openInputStream(uri)?.use { input ->
                val max = SyncFileReader.MAX_CONTAINER_BYTES
                val chunk = ByteArray(8192)
                val out = java.io.ByteArrayOutputStream()
                var total = 0L
                while (true) {
                    val n = input.read(chunk)
                    if (n < 0) break
                    total += n
                    if (total > max) return@withContext UriRead.TooLarge
                    out.write(chunk, 0, n)
                }
                if (total == 0L) return@withContext UriRead.Missing
                UriRead.Ok(out.toByteArray())
            } ?: UriRead.Missing
        } catch (_: Exception) {
            UriRead.Missing
        }
    }

    private sealed interface ContainerBytes {
        data object Missing : ContainerBytes
        data class ReadError(val message: String) : ContainerBytes
        data class Ready(val bytes: ByteArray) : ContainerBytes
    }

    private sealed interface UriRead {
        data object Missing : UriRead
        data object TooLarge : UriRead
        data class Ok(val bytes: ByteArray) : UriRead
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