package com.earthboundtrev.integral.spike

import android.content.Intent
import android.net.Uri
import android.os.Bundle
import android.view.WindowManager
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.result.contract.ActivityResultContracts
import androidx.activity.viewModels
import androidx.lifecycle.Lifecycle
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.darkColorScheme
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.ui.Modifier
import com.earthboundtrev.integral.spike.ui.NeedFileScreen
import com.earthboundtrev.integral.spike.ui.UnlockScreen
import com.earthboundtrev.integral.spike.ui.UnlockedScreen

class MainActivity : ComponentActivity() {
    private val viewModel: SpikeViewModel by viewModels()

    private val openSyncFile = registerForActivityResult(
        ActivityResultContracts.OpenDocument(),
    ) { uri ->
        if (uri != null) {
            try {
                contentResolver.takePersistableUriPermission(
                    uri,
                    android.content.Intent.FLAG_GRANT_READ_URI_PERMISSION,
                )
            } catch (_: SecurityException) {
                // One-shot read grant is enough for spike unlock.
            }
            viewModel.onSyncFilePicked(uri)
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        window.setFlags(WindowManager.LayoutParams.FLAG_SECURE, WindowManager.LayoutParams.FLAG_SECURE)
        viewModel.isInteractive = {
            lifecycle.currentState.isAtLeast(Lifecycle.State.STARTED)
        }
        viewModel.recordColdStart(android.os.Process.getStartElapsedRealtime())
        if (savedInstanceState == null) {
            handleViewIntent(intent)
        }

        setContent {
            MaterialTheme(colorScheme = darkColorScheme()) {
                Surface(modifier = Modifier.fillMaxSize()) {
                    val state by viewModel.uiState.collectAsState()
                    Box(Modifier.fillMaxSize()) {
                        when (val s = state) {
                            SpikeViewModel.UiState.NeedFile,
                            SpikeViewModel.UiState.LoadingFile,
                            -> NeedFileScreen { openSyncFile.launch(arrayOf("*/*")) }

                            is SpikeViewModel.UiState.NeedPassphrase -> UnlockScreen(
                                fileLabel = s.fileLabel,
                                error = s.error,
                                unlocking = false,
                                onUnlock = viewModel::unlock,
                                onPickFile = if (s.pickedNewFile && s.error == null) {
                                    null
                                } else {
                                    { openSyncFile.launch(arrayOf("*/*")) }
                                },
                            )

                            SpikeViewModel.UiState.Unlocking -> UnlockScreen(
                                fileLabel = "…",
                                error = null,
                                unlocking = true,
                                onUnlock = {},
                                onPickFile = null,
                            )

                            is SpikeViewModel.UiState.Unlocked -> UnlockedScreen(
                                bundle = s.bundle,
                                onLock = viewModel::lock,
                            )
                        }
                    }
                }
            }
        }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        handleViewIntent(intent)
    }

    private fun handleViewIntent(intent: Intent?) {
        if (intent?.action != Intent.ACTION_VIEW) return
        val uri: Uri = intent.data ?: return
        viewModel.onSyncFilePicked(uri)
    }

    override fun onStop() {
        super.onStop()
        if (!isChangingConfigurations && !isFinishing) {
            viewModel.lockFromBackground()
        }
    }

}