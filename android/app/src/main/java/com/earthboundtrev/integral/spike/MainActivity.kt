package com.earthboundtrev.integral.spike

import android.Manifest
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.view.WindowManager
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.result.contract.ActivityResultContracts
import androidx.activity.viewModels
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.darkColorScheme
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.ui.Modifier
import androidx.lifecycle.Lifecycle
import com.earthboundtrev.integral.spike.reminders.ReminderScheduler
import com.earthboundtrev.integral.spike.reminders.ReminderTabNavigation
import com.earthboundtrev.integral.spike.ui.MainAppScreen
import com.earthboundtrev.integral.spike.ui.SetupPassphraseScreen
import com.earthboundtrev.integral.spike.ui.VaultUnlockScreen
import com.journeyapps.barcodescanner.ScanContract
import com.journeyapps.barcodescanner.ScanOptions

class MainActivity : ComponentActivity() {
    private val viewModel: IntegralViewModel by viewModels()
    private val idleHandler = Handler(Looper.getMainLooper())
    private val idleLockRunnable = Runnable { viewModel.lockFromBackground() }

    private val screenOffReceiver = object : BroadcastReceiver() {
        override fun onReceive(context: Context?, intent: Intent?) {
            if (intent?.action == Intent.ACTION_SCREEN_OFF) {
                cancelIdleLock()
                viewModel.lockFromBackground()
            }
        }
    }

    private val createExport = registerForActivityResult(
        ActivityResultContracts.CreateDocument("application/octet-stream"),
    ) { uri -> viewModel.onExportPickerResult(uri) }

    private val openImport = registerForActivityResult(
        ActivityResultContracts.OpenDocument(),
    ) { uri -> viewModel.onImportPickerResult(uri) }

    private val qrScan = registerForActivityResult(ScanContract()) { result ->
        val contents = result.contents
        if (!contents.isNullOrBlank()) {
            viewModel.submitPairingInvite(contents)
        }
    }

    private val requestPostNotifications = registerForActivityResult(
        ActivityResultContracts.RequestPermission(),
    ) { _ ->
        // Deny is handled via the notifications-off banner; never re-show the explainer.
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        window.setFlags(WindowManager.LayoutParams.FLAG_SECURE, WindowManager.LayoutParams.FLAG_SECURE)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            registerReceiver(
                screenOffReceiver,
                IntentFilter(Intent.ACTION_SCREEN_OFF),
                Context.RECEIVER_NOT_EXPORTED,
            )
        } else {
            @Suppress("DEPRECATION")
            registerReceiver(screenOffReceiver, IntentFilter(Intent.ACTION_SCREEN_OFF))
        }
        viewModel.isInteractive = {
            lifecycle.currentState.isAtLeast(Lifecycle.State.STARTED)
        }
        viewModel.recordColdStart(android.os.Process.getStartElapsedRealtime())
        ReminderScheduler.ensureReminderScheduled(applicationContext)
        deliverOpenTabIntentIfNeeded(intent, savedInstanceState)

        setContent {
            MaterialTheme(colorScheme = darkColorScheme()) {
                Surface(modifier = Modifier.fillMaxSize()) {
                    val state by viewModel.uiState.collectAsState()
                    Box(Modifier.fillMaxSize()) {
                        when (val s = state) {
                            is IntegralViewModel.UiState.SetupPassphrase -> SetupPassphraseScreen(
                                error = s.error,
                                saving = s.saving,
                                onComplete = { a, b -> viewModel.completeSetup(a, b) },
                            )
                            is IntegralViewModel.UiState.NeedPassphrase -> VaultUnlockScreen(
                                error = s.error,
                                unlocking = false,
                                onUnlock = viewModel::unlock,
                            )
                            IntegralViewModel.UiState.Unlocking,
                            IntegralViewModel.UiState.Locking -> VaultUnlockScreen(
                                error = null,
                                unlocking = true,
                                onUnlock = {},
                            )
                            is IntegralViewModel.UiState.Main -> MainAppScreen(
                                main = s,
                                onTab = viewModel::selectTab,
                                onAddCapture = viewModel::addCapture,
                                onFinishTodo = viewModel::finishTodo,
                                onFinishTodoWithCategory = viewModel::finishTodoWithCategory,
                                onSaveRating = viewModel::saveDayRating,
                                onRepDelta = viewModel::adjustWorkoutReps,
                                onRepeatWorkout = viewModel::repeatLastWorkout,
                                onSaveWorkout = viewModel::saveWorkout,
                                onExport = {
                                    viewModel.beginSafPicker()
                                    createExport.launch("integral-sync-${System.currentTimeMillis()}.integral-sync.enc")
                                },
                                onImport = { pass ->
                                    viewModel.stageImportPassphrase(pass)
                                    viewModel.beginSafPicker()
                                    openImport.launch(arrayOf("*/*"))
                                },
                                onPairInvite = viewModel::submitPairingInvite,
                                onConfirmPairing = viewModel::confirmPairingOnPhone,
                                onCancelPairing = viewModel::cancelPairingOnPhone,
                                onUnpair = viewModel::unpairPhone,
                                onSyncHostPort = viewModel::updateSyncEndpoint,
                                onWifiSync = viewModel::wifiSyncNow,
                                onLaunchQrScan = {
                                    val options = ScanOptions()
                                    options.setDesiredBarcodeFormats(ScanOptions.QR_CODE)
                                    options.setPrompt("Scan the Integral pairing QR on your computer")
                                    options.setBeepEnabled(false)
                                    options.setOrientationLocked(false)
                                    qrScan.launch(options)
                                },
                                onLock = viewModel::lock,
                                onRequestPostNotifications = {
                                    if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                                        requestPostNotifications.launch(Manifest.permission.POST_NOTIFICATIONS)
                                    }
                                },
                            )
                        }
                    }
                }
            }
        }
    }

    override fun onDestroy() {
        try {
            unregisterReceiver(screenOffReceiver)
        } catch (_: IllegalArgumentException) {
        }
        cancelIdleLock()
        if (isFinishing) {
            viewModel.clearPendingImportPassphrase()
        }
        super.onDestroy()
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        deliverOpenTabIntentIfNeeded(intent, savedInstanceState = null)
    }

    private fun deliverOpenTabIntentIfNeeded(intent: Intent?, savedInstanceState: Bundle?) {
        if (!ReminderTabNavigation.shouldDeliverTabOnCreate(savedInstanceState, intent)) return
        val tab = ReminderTabNavigation.parseOpenTab(intent) ?: return
        viewModel.deliverOpenTabFromIntent(tab)
    }

    override fun onStop() {
        super.onStop()
        if (isChangingConfigurations) return
        if (isFinishing) {
            viewModel.flushPendingVaultForExit()
            cancelIdleLock()
        } else {
            scheduleIdleLock()
        }
    }

    override fun onStart() {
        super.onStart()
        cancelIdleLock()
    }

    private fun scheduleIdleLock() {
        cancelIdleLock()
        idleHandler.postDelayed(idleLockRunnable, IDLE_LOCK_MS)
    }

    private fun cancelIdleLock() {
        idleHandler.removeCallbacks(idleLockRunnable)
    }

    companion object {
        private const val IDLE_LOCK_MS = 60_000L
    }
}