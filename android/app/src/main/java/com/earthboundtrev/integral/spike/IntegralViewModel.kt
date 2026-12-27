package com.earthboundtrev.integral.spike

import android.app.Application
import android.net.Uri
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import com.earthboundtrev.integral.spike.local.PhoneLocalState
import com.earthboundtrev.integral.spike.reminders.LoggedTodayMarker
import com.earthboundtrev.integral.spike.reminders.ReminderNotifier
import com.earthboundtrev.integral.spike.storage.PhoneVaultStore
import com.earthboundtrev.integral.spike.sync.MergeSummary
import com.earthboundtrev.integral.spike.sync.PhoneBundleMerge
import com.earthboundtrev.integral.spike.sync.SyncBundle
import com.earthboundtrev.integral.spike.sync.PairingInvite
import com.earthboundtrev.integral.spike.sync.PhonePairingStore
import com.earthboundtrev.integral.spike.sync.SyncBundleExporter
import com.earthboundtrev.integral.spike.sync.SyncFileReader
import com.earthboundtrev.integral.spike.sync.SyncNetClient
import com.earthboundtrev.integral.spike.sync.SyncNetCopy
import com.earthboundtrev.integral.spike.sync.SyncNetException
import com.earthboundtrev.integral.spike.telemetry.SpikeMetrics
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext

class IntegralViewModel(app: Application) : AndroidViewModel(app) {
    companion object {
        private val vaultIoMutex = Mutex()
        private val exitFlushScope = CoroutineScope(SupervisorJob() + Dispatchers.IO)

        @Volatile
        private var vaultSessionEpoch: Int = 0

        @Volatile
        private var exitFlushJob: Job? = null

        private fun beginVaultSession() {
            vaultSessionEpoch++
        }

        private fun cancelExitFlushJob() {
            exitFlushJob?.cancel()
            exitFlushJob = null
        }
    }

    private val vault = PhoneVaultStore(app)
    private val pairingStore = PhonePairingStore(app)
    private val metrics = SpikeMetrics(app)
    private var pendingPairServerCert: String? = null
    private var pendingPairHost: String = ""
    private var pendingPairDesktopFp: String = ""

    private val _uiState = MutableStateFlow<UiState>(
        when {
            vault.isVaultUnreadable() ->
                UiState.NeedPassphrase(error = PhoneVaultStore.VAULT_UNREADABLE_MESSAGE)
            vault.hasVault() -> UiState.NeedPassphrase(error = null)
            else -> UiState.SetupPassphrase()
        },
    )
    val uiState: StateFlow<UiState> = _uiState.asStateFlow()

    private var localState: PhoneLocalState? = null
    private var activePassphrase: String = ""
    private var unlockJob: Job? = null
    private var unlockGeneration = 0
    private var sessionGeneration = 0
    private var saveJob: Job? = null
    private var lockJob: Job? = null
    private var lockGeneration = 0
    private val saveMutex = Mutex()
    private var safPickerInFlight = 0
    private var pendingImportPassphrase: String? = null
    private var importExitSnapshot: Pair<PhoneLocalState, String>? = null
    private var importMergePersisted: Boolean = false
    private val openTabState = IntegralOpenTabState()
    var isInteractive: () -> Boolean = { true }

    fun beginSafPicker() {
        safPickerInFlight++
    }

    fun endSafPicker(aborted: Boolean = false) {
        if (safPickerInFlight > 0) {
            safPickerInFlight--
        }
        if (safPickerInFlight != 0) {
            return
        }
        if (aborted && !isInteractive()) {
            lockFromBackground()
        }
    }

    fun stageImportPassphrase(passphrase: String) {
        pendingImportPassphrase = passphrase
    }

    fun consumePendingImportPassphrase(): String {
        val pass = pendingImportPassphrase.orEmpty()
        pendingImportPassphrase = null
        return pass
    }

    fun clearPendingImportPassphrase() {
        pendingImportPassphrase = null
    }

    fun recordColdStart(processStartElapsedRealtime: Long) {
        metrics.recordColdStartMs(processStartElapsedRealtime)
    }

    fun completeSetup(passphrase: String, confirm: String) {
        if ((_uiState.value as? UiState.SetupPassphrase)?.saving == true) return
        if (passphrase.isBlank()) {
            _uiState.value = UiState.SetupPassphrase(error = getApplication<Application>().getString(R.string.passphrase_required))
            return
        }
        if (passphrase != confirm) {
            _uiState.value = UiState.SetupPassphrase(error = "Passphrases don't match.")
            return
        }
        _uiState.value = UiState.SetupPassphrase(saving = true)
        viewModelScope.launch {
            val err = try {
                val snapshot = withContext(Dispatchers.Default) {
                    val state = PhoneLocalState.emptyNew()
                    vaultIoMutex.withLock {
                        vault.saveState(state, passphrase)
                    }
                    state.frozenSnapshot()
                }
                if (!isInteractive()) {
                    _uiState.value = UiState.NeedPassphrase(null)
                } else {
                    openUnlocked(snapshot, passphrase)
                }
                null
            } catch (e: PhoneVaultStore.VaultException) {
                e.message
            } catch (_: Exception) {
                "Could not create vault."
            }
            if (err != null) {
                _uiState.value = UiState.SetupPassphrase(error = err)
            }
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
                    val state = vaultIoMutex.withLock {
                        vault.loadState(passphrase)
                    }
                    UnlockOutcome.Ok(state)
                }
            } catch (_: CancellationException) {
                return@launch
            } catch (e: PhoneVaultStore.VaultException) {
                UnlockOutcome.Failed(e.message ?: getApplication<Application>().getString(R.string.invalid_sync_file))
            } catch (_: Exception) {
                UnlockOutcome.Failed(getApplication<Application>().getString(R.string.invalid_sync_file))
            }
            if (generation != unlockGeneration) return@launch
            metrics.recordUnlockMs((System.nanoTime() - unlockStart) / 1_000_000)
            when (outcome) {
                is UnlockOutcome.Failed -> _uiState.value = UiState.NeedPassphrase(outcome.message)
                is UnlockOutcome.Ok -> {
                    if (!isInteractive()) {
                        _uiState.value = UiState.NeedPassphrase(null)
                        return@launch
                    }
                    openUnlocked(outcome.state.frozenSnapshot(), passphrase)
                }
            }
        }
    }

    private fun openUnlocked(state: PhoneLocalState, passphrase: String) {
        beginVaultSession()
        lockJob?.cancel()
        lockGeneration++
        sessionGeneration++
        saveJob?.cancel()
        saveJob = null
        val snapshot = state.frozenSnapshot()
        localState = snapshot
        activePassphrase = passphrase
        refreshLoggedTodayMarkerAfterUnlock(snapshot)
        val peers = pairingStore.listPinnedDesktops(passphrase)
        val peer = peers.firstOrNull()
        val initialTab = openTabState.consumePendingForUnlock()
        _uiState.value = UiState.Main(
            state = snapshot,
            selectedTab = initialTab,
            syncMessage = null,
            importInProgress = false,
            pairedDesktopLabel = peer?.let { "${it.displayName} · ${SyncNetCopy.formatShortFingerprint(it.certFingerprint)}" },
            syncHost = peer?.host.orEmpty(),
            syncPort = "",
            pairingMatchCode = null,
            pairingBusy = false,
        )
    }

    fun selectTab(tab: MainTab) {
        val current = _uiState.value
        if (current is UiState.Main && !current.importInProgress) {
            _uiState.value = current.copy(selectedTab = tab)
        }
    }

    /**
     * Stores a reminder navigation target until unlock, or switches tab when already open (#479).
     */
    fun deliverOpenTabFromIntent(tab: MainTab) {
        val current = _uiState.value
        val immediate = openTabState.onReminderTab(
            tab = tab,
            isUnlockedMain = current is UiState.Main,
            importInProgress = (current as? UiState.Main)?.importInProgress == true,
        )
        if (immediate != null) {
            selectTab(immediate)
        }
    }

    fun addCapture(text: String, workDate: String, category: String) {
        val before = localState?.todos?.size ?: 0
        mutate { it.addCaptureTodo(text, workDate, category) }
        if ((localState?.todos?.size ?: 0) > before) {
            markLoggedTodayFromPhoneAction()
        }
    }

    fun finishTodo(id: String) {
        var finished = false
        mutate { finished = it.finishTodo(id) }
        if (finished) {
            markLoggedTodayFromPhoneAction()
        }
    }

    fun finishTodoWithCategory(id: String, category: String) {
        var finished = false
        mutate { finished = it.assignCategoryAndFinish(id, category) }
        if (finished) {
            markLoggedTodayFromPhoneAction()
        }
    }

    fun saveDayRating(category: String, rating: Int, notes: String) {
        val today = localState?.todayIso() ?: return
        var saved = false
        mutate {
            it.saveDayRating(today, category, rating, notes)
            saved = true
        }
        if (saved) {
            markLoggedTodayFromPhoneAction()
        }
    }

    fun adjustWorkoutReps(delta: Int) {
        mutate {
            it.lastWorkoutReps = (it.lastWorkoutReps + delta).coerceAtLeast(0)
        }
    }

    fun repeatLastWorkout(): String? {
        var message: String? = null
        mutate {
            message = it.repeatLastSession()
        }
        return message
    }

    fun saveWorkout(): String? {
        var message: String? = null
        val sessionsBefore = localState?.workoutSessions?.size ?: 0
        mutate {
            message = it.saveWorkout(it.lastWorkoutReps)
        }
        if ((localState?.workoutSessions?.size ?: 0) > sessionsBefore) {
            markLoggedTodayFromPhoneAction()
        }
        return message
    }

    fun exportSyncTo(uri: Uri) {
        if (isImportInProgress() || isLockingInProgress()) return
        val pass = activePassphrase
        if (pass.isBlank() || localState == null) {
            publishSyncMessage("Unlock the app first.")
            return
        }
        val state = localState!!.frozenSnapshot()
        viewModelScope.launch {
            val result = withContext(Dispatchers.IO) {
                try {
                    val bytes = SyncBundleExporter.exportEncryptedSyncFile(state, pass)
                    getApplication<Application>().contentResolver.openOutputStream(uri)?.use { out ->
                        out.write(bytes)
                    } ?: return@withContext "Could not write export file."
                    null
                } catch (e: Exception) {
                    e.message ?: "Export failed."
                }
            }
            publishSyncMessage(result ?: "Sync file exported. Copy it to your computer or another device.")
        }
    }

    fun importSyncFrom(uri: Uri, passphrase: String) {
        if (isImportInProgress()) {
            publishSyncMessage("Import already in progress. Wait for it to finish.")
            return
        }
        if (isLockingInProgress()) {
            publishSyncMessage("Unlock the app first.")
            return
        }
        if (passphrase.isBlank()) {
            publishSyncMessage("Unlock the app first.")
            return
        }
        viewModelScope.launch {
            setImportInProgress(true)
            importMergePersisted = false
            val snap = localState?.frozenSnapshot()
            val snapPass = activePassphrase
            if (snap != null && snapPass.isNotBlank()) {
                importExitSnapshot = snap to snapPass
            }
            val msg = try {
                prepareImportBarrier()
                val unlocked = withContext(Dispatchers.IO) {
                    val bytes = readUriBytes(uri) ?: return@withContext SyncDecrypt.Error(
                        getApplication<Application>().getString(R.string.invalid_sync_file),
                    )
                    val result = SyncFileReader.unlockContainer(bytes, passphrase)
                    when (result) {
                        is SyncFileReader.UnlockResult.Error -> SyncDecrypt.Error(result.message)
                        is SyncFileReader.UnlockResult.Success -> SyncDecrypt.Ok(result.bundle)
                    }
                }
                when (unlocked) {
                    is SyncDecrypt.Error -> unlocked.message
                    is SyncDecrypt.Ok -> applyImportOnSession(unlocked.bundle)
                }
            } catch (e: CancellationException) {
                throw e
            } catch (_: Exception) {
                getApplication<Application>().getString(R.string.invalid_sync_file)
            } finally {
                if (!isInteractive()) {
                    if (!importMergePersisted) {
                        val abortVault = importExitSnapshot
                        if (abortVault != null) {
                            scheduleExitVaultFlush(abortVault.first, abortVault.second)
                        } else {
                            flushPendingVaultForExit()
                        }
                    }
                    endUnlockedSessionForBackground()
                }
                importExitSnapshot = null
                setImportInProgress(false)
            }
            if (isActive) {
                if (isInteractive()) {
                    publishSyncMessage(msg)
                } else {
                    lock()
                }
            }
        }
    }

    private fun prepareImportBarrier() {
        saveJob?.cancel()
        saveJob = null
        sessionGeneration++
    }

    private suspend fun applyImportOnSession(bundle: SyncBundle): String {
        val importGen = sessionGeneration
        val pass = activePassphrase
        if (pass.isBlank() || localState == null) {
            return "Unlock the app first."
        }
        val working = saveMutex.withLock {
            localState!!.frozenSnapshot()
        }
        val summary = PhoneBundleMerge.applyIncoming(working, bundle)
        var persisted = false
        withContext(Dispatchers.Default + NonCancellable) {
            vaultIoMutex.withLock {
                if (importGen != sessionGeneration || activePassphrase != pass) {
                    return@withContext
                }
                vault.saveState(working, pass)
                cancelExitFlushJob()
                importExitSnapshot = null
                beginVaultSession()
                importMergePersisted = true
                persisted = true
            }
        }
        if (!persisted || importGen != sessionGeneration) {
            return "Import could not be saved. Your captures were kept — try import again."
        }
        localState = working
        publishMain(working)
        refreshLoggedTodayMarkerAfterUnlock(working)
        return buildImportMessage(summary)
    }

    private fun setImportInProgress(active: Boolean) {
        val current = _uiState.value
        if (current is UiState.Main) {
            _uiState.value = current.copy(importInProgress = active)
        }
    }

    private fun isImportInProgress(): Boolean =
        (_uiState.value as? UiState.Main)?.importInProgress == true

    private fun isLockingInProgress(): Boolean {
        if (lockJob?.isActive == true) {
            return true
        }
        return _uiState.value is UiState.Locking
    }

    private fun endUnlockedSessionForBackground() {
        lockJob?.cancel()
        lockGeneration++
        sessionGeneration++
        localState = null
        activePassphrase = ""
        _uiState.value = UiState.NeedPassphrase(null)
    }

    private fun buildImportMessage(summary: MergeSummary): String {
        val parts = mutableListOf<String>()
        if (summary.dayEntriesAdded > 0) {
            parts.add("${summary.dayEntriesAdded} day entries")
        }
        if (summary.todosAdded > 0) parts.add("${summary.todosAdded} todos")
        if (summary.workoutsAdded > 0) parts.add("${summary.workoutsAdded} workouts")
        val base = when {
            parts.isNotEmpty() -> "Imported ${parts.joinToString(", ")}."
            summary.dayConflicts > 0 ->
                "Local ratings kept. ${summary.dayConflicts} day entries differ from the file."
            else -> "Nothing new to merge from that file."
        }
        return if (summary.needsDesktopReview) {
            "$base For kept-both review, open Integral on your computer → More → Sync."
        } else {
            base
        }
    }

    fun submitPairingInvite(inviteText: String) {
        if (isImportInProgress() || isLockingInProgress()) return
        val pass = activePassphrase
        if (pass.isBlank()) {
            publishSyncMessage("Unlock the app first.")
            return
        }
        viewModelScope.launch {
            setPairingBusy(true)
            val msg = try {
                withContext(Dispatchers.IO) {
                    val invite = try {
                        PairingInvite.decode(inviteText)
                    } catch (e: PairingInvite.InvalidInviteException) {
                        return@withContext e.message ?: "Invalid pairing code."
                    }
                    val deviceId = pairingStore.loadOrCreateDeviceId(pass)
                    val identity = pairingStore.loadOrCreateClientIdentity(pass)
                    val deviceName = android.os.Build.MODEL.ifBlank { "Phone" }
                    val result = try {
                        SyncNetClient.pairHello(invite, identity, deviceId, deviceName)
                    } catch (e: SyncNetException) {
                        return@withContext e.userMessage
                    }
                    when (result.type) {
                        "pair_pending" -> {
                            pendingPairServerCert = result.serverCertPem
                            pendingPairHost = invite.host
                            pendingPairDesktopFp = invite.desktopFingerprintHex
                            val peerFp = com.earthboundtrev.integral.spike.sync.TlsIdentityFactory
                                .certFingerprintHex(identity.certPem)
                            val code = result.matchCode ?: SyncNetCopy.pairingMatchCode(
                                invite.desktopFingerprintHex,
                                peerFp,
                                invite.token,
                            )
                            publishPairingMatch(code, invite.host)
                            null
                        }
                        "pair_refused" -> result.message
                            ?: SyncNetCopy.wrongTokenMessage(2)
                        else -> SyncNetCopy.CANT_FIND_COMPUTER
                    }
                }
            } catch (_: Exception) {
                SyncNetCopy.CONNECTION_DROPPED
            } finally {
                setPairingBusy(false)
            }
            if (msg != null) {
                publishSyncMessage(msg)
            }
        }
    }

    fun confirmPairingOnPhone() {
        val pass = activePassphrase
        val cert = pendingPairServerCert
        if (pass.isBlank() || cert.isNullOrBlank() || pendingPairDesktopFp.isBlank()) {
            publishSyncMessage("Start pairing again from your computer.")
            return
        }
        viewModelScope.launch {
            setPairingBusy(true)
            val desktop = try {
                withContext(Dispatchers.IO) {
                    val fp = com.earthboundtrev.integral.spike.sync.TlsIdentityFactory.certFingerprintHex(cert)
                    val pinned = PhonePairingStore.PinnedDesktop(
                        deviceId = pairingStore.loadOrCreateDeviceId(pass),
                        displayName = "Computer",
                        host = pendingPairHost,
                        certFingerprint = fp,
                        certPem = cert,
                        pinnedAt = PhonePairingStore.utcNowIso(),
                    )
                    pairingStore.pinDesktop(pass, pinned)
                    pinned
                }
            } finally {
                setPairingBusy(false)
            }
            pendingPairServerCert = null
            pendingPairHost = ""
            pendingPairDesktopFp = ""
            val current = _uiState.value as? UiState.Main ?: return@launch
            _uiState.value = current.copy(
                pairedDesktopLabel = "Computer · ${SyncNetCopy.formatShortFingerprint(desktop.certFingerprint)}",
                syncHost = desktop.host,
                pairingMatchCode = null,
                syncMessage = "Phone paired. On your computer, press Sync now, then tap Sync now here with the port shown.",
            )
        }
    }

    fun cancelPairingOnPhone() {
        pendingPairServerCert = null
        pendingPairHost = ""
        pendingPairDesktopFp = ""
        publishPairingMatch(null, null)
    }

    fun unpairPhone() {
        val pass = activePassphrase
        if (pass.isBlank()) {
            publishSyncMessage("Unlock the app first.")
            return
        }
        viewModelScope.launch {
            withContext(Dispatchers.IO) {
                pairingStore.unpairAll(pass)
            }
            val current = _uiState.value as? UiState.Main ?: return@launch
            _uiState.value = current.copy(
                pairedDesktopLabel = null,
                syncHost = "",
                pairingMatchCode = null,
                syncMessage = "Phone unpaired from this computer.",
            )
        }
    }

    fun updateSyncEndpoint(host: String, port: String) {
        val current = _uiState.value as? UiState.Main ?: return
        _uiState.value = current.copy(syncHost = host.trim(), syncPort = port.trim())
    }

    fun wifiSyncNow() {
        if (isImportInProgress() || isLockingInProgress()) return
        val pass = activePassphrase
        val state = localState
        if (pass.isBlank() || state == null) {
            publishSyncMessage("Unlock the app first.")
            return
        }
        val main = _uiState.value as? UiState.Main
        val peer = pairingStore.listPinnedDesktops(pass).firstOrNull()
        if (peer == null) {
            publishSyncMessage("Pair this phone with your computer first, or use Export / Import files.")
            return
        }
        val host = main?.syncHost?.ifBlank { peer.host }.orEmpty().ifBlank { peer.host }
        val portText = main?.syncPort.orEmpty()
        val port = portText.toIntOrNull()
        if (host.isBlank() || port == null || port <= 0) {
            publishSyncMessage(
                "On your computer, open More → Sync and press Sync now. Enter the port shown there.",
            )
            return
        }
        viewModelScope.launch {
            setPairingBusy(true)
            val msg = try {
                withContext(Dispatchers.IO) {
                    val payload = SyncBundleExporter.exportEncryptedSyncFile(state.frozenSnapshot(), pass)
                    val identity = pairingStore.loadOrCreateClientIdentity(pass)
                    val response = try {
                        SyncNetClient.pushSyncPayload(
                            host = host,
                            port = port,
                            serverFingerprint = peer.certFingerprint,
                            trustedServerCertPem = peer.certPem,
                            clientIdentity = identity,
                            payload = payload,
                        )
                    } catch (e: SyncNetException) {
                        return@withContext e.userMessage
                    }
                    when (response.optString("type")) {
                        "sync_ok" -> {
                            if (response.optBoolean("replay")) {
                                "Already applied — nothing changed on either device."
                            } else {
                                "Synced over Wi-Fi. Your computer merged the update."
                            }
                        }
                        else -> response.optString("message", SyncNetCopy.CONNECTION_DROPPED)
                    }
                }
            } catch (_: Exception) {
                SyncNetCopy.CONNECTION_DROPPED
            } finally {
                setPairingBusy(false)
            }
            publishSyncMessage(msg)
        }
    }

    private fun setPairingBusy(busy: Boolean) {
        val current = _uiState.value as? UiState.Main ?: return
        _uiState.value = current.copy(pairingBusy = busy)
    }

    private fun publishPairingMatch(code: String?, host: String?) {
        val current = _uiState.value as? UiState.Main ?: return
        _uiState.value = current.copy(
            pairingMatchCode = code,
            syncHost = host ?: current.syncHost,
        )
    }

    fun flushPendingVaultForExit() {
        if (isImportInProgress()) {
            val cached = importExitSnapshot ?: return
            scheduleExitVaultFlush(cached.first, cached.second)
            return
        }
        saveJob?.cancel()
        saveJob = null
        lockJob?.cancel()
        val live = localState?.frozenSnapshot() ?: return
        val livePass = activePassphrase
        if (livePass.isBlank()) return
        scheduleExitVaultFlush(live, livePass)
    }

    private fun scheduleExitVaultFlush(snapshot: PhoneLocalState, pass: String) {
        val epoch = vaultSessionEpoch
        val store = vault
        exitFlushJob = exitFlushScope.launch(NonCancellable) {
            vaultIoMutex.withLock {
                if (epoch != vaultSessionEpoch) {
                    return@launch
                }
                try {
                    store.saveState(snapshot, pass)
                } catch (_: Exception) {
                    // Best-effort; activity is finishing
                }
            }
        }
    }

    fun lockFromBackground() {
        if (safPickerInFlight > 0) return
        if (isImportInProgress()) {
            flushPendingVaultForExit()
            return
        }
        if (_uiState.value is UiState.Main) {
            beginLockSession()
        }
    }

    fun lock() {
        beginLockSession()
    }

    private fun beginLockSession() {
        if (isImportInProgress()) return
        if (_uiState.value !is UiState.Main) return
        lockJob?.cancel()
        val lockGen = ++lockGeneration
        unlockJob?.cancel()
        unlockGeneration++
        saveJob?.cancel()
        saveJob = null
        val snapshot = localState?.frozenSnapshot()
        val pass = activePassphrase
        _uiState.value = UiState.Locking
        lockJob = viewModelScope.launch {
            if (snapshot != null && pass.isNotBlank()) {
                withContext(Dispatchers.IO) {
                    vaultIoMutex.withLock {
                        try {
                            withContext(NonCancellable) {
                                vault.saveState(snapshot, pass)
                            }
                        } catch (_: Exception) {
                            // Best-effort flush before session ends
                        }
                    }
                }
            }
            if (lockGen != lockGeneration) return@launch
            sessionGeneration++
            localState = null
            activePassphrase = ""
            _uiState.value = UiState.NeedPassphrase(null)
        }
    }

    private fun mutate(block: (PhoneLocalState) -> Unit) {
        if (isImportInProgress() || isLockingInProgress()) return
        val state = localState ?: return
        block(state)
        val snapshot = state.frozenSnapshot()
        localState = snapshot
        publishMain(snapshot)
        scheduleVaultSave(snapshot)
    }

    private fun markLoggedTodayFromPhoneAction() {
        val app = getApplication<Application>()
        LoggedTodayMarker.markLoggedToday(app)
        ReminderNotifier.cancelActiveReminder(app)
    }

    private fun refreshLoggedTodayMarkerAfterUnlock(state: PhoneLocalState) {
        val app = getApplication<Application>()
        LoggedTodayMarker.syncFromVaultState(app, state)
        if (LoggedTodayMarker.isLoggedToday(app)) {
            ReminderNotifier.cancelActiveReminder(app)
        }
    }

    private fun scheduleVaultSave(snapshot: PhoneLocalState) {
        val gen = sessionGeneration
        val pass = activePassphrase
        if (pass.isBlank()) return
        saveJob?.cancel()
        saveJob = viewModelScope.launch(Dispatchers.IO) {
            vaultIoMutex.withLock {
                if (gen != sessionGeneration || activePassphrase != pass || activePassphrase.isBlank()) {
                    return@withLock
                }
                try {
                    withContext(NonCancellable) {
                        vault.saveState(snapshot, pass)
                    }
                } catch (_: Exception) {
                    // Keep UI state; user can retry save via next action
                }
            }
        }
    }

    private fun publishMain(state: PhoneLocalState) {
        val current = _uiState.value
        if (current is UiState.Main) {
            _uiState.value = current.copy(state = state)
        }
    }

    fun onExportPickerResult(uri: Uri?) {
        endSafPicker(aborted = uri == null)
        if (uri != null) {
            exportSyncTo(uri)
        }
    }

    fun onImportPickerResult(uri: Uri?) {
        if (uri == null) {
            clearPendingImportPassphrase()
            endSafPicker(aborted = true)
            return
        }
        endSafPicker(aborted = false)
        val pass = consumePendingImportPassphrase()
        importSyncFrom(uri, pass)
    }

    private fun publishSyncMessage(message: String) {
        when (val current = _uiState.value) {
            is UiState.Main -> _uiState.value = current.copy(syncMessage = message)
            is UiState.NeedPassphrase -> _uiState.value = current.copy(error = message)
            else -> Unit
        }
    }

    private suspend fun readUriBytes(uri: Uri): ByteArray? = withContext(Dispatchers.IO) {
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
                    if (total > max) return@withContext null
                    out.write(chunk, 0, n)
                }
                if (total == 0L) null else out.toByteArray()
            }
        } catch (_: Exception) {
            null
        }
    }

    private sealed interface UnlockOutcome {
        data class Failed(val message: String) : UnlockOutcome
        data class Ok(val state: PhoneLocalState) : UnlockOutcome
    }

    private sealed interface SyncDecrypt {
        data class Error(val message: String) : SyncDecrypt
        data class Ok(val bundle: SyncBundle) : SyncDecrypt
    }

    enum class MainTab { Capture, Workout, Today, Sync, Settings }

    sealed interface UiState {
        data class SetupPassphrase(val error: String? = null, val saving: Boolean = false) : UiState
        data class NeedPassphrase(val error: String?) : UiState
        data object Unlocking : UiState
        data object Locking : UiState
        data class Main(
            val state: PhoneLocalState,
            val selectedTab: MainTab,
            val syncMessage: String?,
            val importInProgress: Boolean = false,
            val pairedDesktopLabel: String? = null,
            val syncHost: String = "",
            val syncPort: String = "",
            val pairingMatchCode: String? = null,
            val pairingBusy: Boolean = false,
        ) : UiState
    }
}