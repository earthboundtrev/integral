package com.earthboundtrev.integral.spike

import android.content.Intent
import android.os.Bundle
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
import com.earthboundtrev.integral.spike.ui.MainAppScreen
import com.earthboundtrev.integral.spike.ui.SetupPassphraseScreen
import com.earthboundtrev.integral.spike.ui.VaultUnlockScreen

class MainActivity : ComponentActivity() {
    private val viewModel: IntegralViewModel by viewModels()

    private val createExport = registerForActivityResult(
        ActivityResultContracts.CreateDocument("application/octet-stream"),
    ) { uri ->
        viewModel.endSafPicker(aborted = uri == null)
        if (uri != null) {
            viewModel.exportSyncTo(uri)
        }
    }

    private val openImport = registerForActivityResult(
        ActivityResultContracts.OpenDocument(),
    ) { uri ->
        if (uri == null) {
            viewModel.clearPendingImportPassphrase()
            viewModel.endSafPicker(aborted = true)
        } else {
            viewModel.endSafPicker(aborted = false)
            val pass = viewModel.consumePendingImportPassphrase()
            if (pass.isNotBlank()) {
                viewModel.importSyncFrom(uri, pass)
            }
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        window.setFlags(WindowManager.LayoutParams.FLAG_SECURE, WindowManager.LayoutParams.FLAG_SECURE)
        viewModel.isInteractive = {
            lifecycle.currentState.isAtLeast(Lifecycle.State.STARTED)
        }
        viewModel.recordColdStart(android.os.Process.getStartElapsedRealtime())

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
                                onPairStub = viewModel::stubPairingMessage,
                                onLock = viewModel::lock,
                            )
                        }
                    }
                }
            }
        }
    }

    override fun onDestroy() {
        if (isFinishing) {
            viewModel.clearPendingImportPassphrase()
        }
        super.onDestroy()
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
    }

    override fun onStop() {
        super.onStop()
        if (isChangingConfigurations) return
        if (isFinishing) {
            viewModel.flushPendingVaultForExit()
        } else {
            viewModel.lockFromBackground()
        }
    }
}