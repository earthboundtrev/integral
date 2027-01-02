package com.earthboundtrev.integral.spike.ui

import androidx.compose.foundation.clickable
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Add
import androidx.compose.material.icons.filled.FitnessCenter
import androidx.compose.material.icons.filled.Sync
import androidx.compose.material.icons.filled.Settings
import androidx.compose.material.icons.filled.Today
import androidx.compose.material.icons.filled.EditNote
import androidx.compose.material3.Button
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.FilterChip
import androidx.compose.material3.FilledTonalButton
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.NavigationBar
import androidx.compose.material3.NavigationBarItem
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import com.earthboundtrev.integral.spike.IntegralViewModel
import com.earthboundtrev.integral.spike.R
import com.earthboundtrev.integral.spike.local.LocalTodo
import com.earthboundtrev.integral.spike.local.PhoneCategories
import com.earthboundtrev.integral.spike.local.PhoneLocalState
import com.earthboundtrev.integral.spike.reminders.ReminderPreferences

private val PassphraseKeyboardOptions =
    KeyboardOptions(keyboardType = KeyboardType.Password, autoCorrect = false)

@Composable
fun SetupPassphraseScreen(
    error: String?,
    saving: Boolean,
    onComplete: (String, String) -> Unit,
) {
    var pass by remember { mutableStateOf("") }
    var confirm by remember { mutableStateOf("") }
    Column(
        modifier = Modifier
            .fillMaxSize()
            .padding(24.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        Text("Choose a passphrase", style = MaterialTheme.typography.headlineSmall)
        Text(
            "This encrypts everything on your phone. You'll need it after each time the app locks.",
            style = MaterialTheme.typography.bodyMedium,
        )
        OutlinedTextField(
            value = pass,
            onValueChange = { pass = it },
            modifier = Modifier.fillMaxWidth(),
            label = { Text("Passphrase") },
            visualTransformation = PasswordVisualTransformation(),
            keyboardOptions = PassphraseKeyboardOptions,
            singleLine = true,
        )
        OutlinedTextField(
            value = confirm,
            onValueChange = { confirm = it },
            modifier = Modifier.fillMaxWidth(),
            label = { Text("Confirm passphrase") },
            visualTransformation = PasswordVisualTransformation(),
            keyboardOptions = PassphraseKeyboardOptions,
            singleLine = true,
        )
        error?.let { Text(it, color = MaterialTheme.colorScheme.error) }
        if (saving) {
            CircularProgressIndicator()
            Text(stringResource(R.string.unlocking_data), modifier = Modifier.padding(top = 8.dp))
        } else {
            Button(
                onClick = { onComplete(pass, confirm) },
                enabled = pass.isNotBlank() && confirm.isNotBlank(),
                modifier = Modifier.fillMaxWidth(),
            ) {
                Text("Save and continue")
            }
        }
    }
}

@Composable
fun VaultUnlockScreen(
    error: String?,
    unlocking: Boolean,
    onUnlock: (String) -> Unit,
) {
    var passphrase by remember { mutableStateOf("") }
    Column(
        modifier = Modifier
            .fillMaxSize()
            .padding(24.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        Text("Integral", style = MaterialTheme.typography.headlineSmall)
        OutlinedTextField(
            value = passphrase,
            onValueChange = { passphrase = it },
            modifier = Modifier.fillMaxWidth(),
            label = { Text("Passphrase") },
            visualTransformation = PasswordVisualTransformation(),
            keyboardOptions = PassphraseKeyboardOptions,
            singleLine = true,
        )
        if (!error.isNullOrBlank()) {
            Text(text = error, color = MaterialTheme.colorScheme.error)
        }
        if (unlocking) {
            Column(horizontalAlignment = Alignment.CenterHorizontally, modifier = Modifier.fillMaxWidth()) {
                CircularProgressIndicator()
                Text(
                    text = stringResource(R.string.unlocking_data),
                    modifier = Modifier.padding(top = 8.dp),
                )
            }
        } else {
            Button(
                onClick = { onUnlock(passphrase) },
                enabled = passphrase.isNotBlank(),
                modifier = Modifier.fillMaxWidth(),
            ) {
                Text(stringResource(R.string.unlock))
            }
        }
    }
}

@Composable
fun MainAppScreen(
    main: IntegralViewModel.UiState.Main,
    onTab: (IntegralViewModel.MainTab) -> Unit,
    onAddCapture: (String, String, String) -> Unit,
    onFinishTodo: (String) -> Unit,
    onFinishTodoWithCategory: (String, String) -> Unit,
    onSaveRating: (String, Int, String) -> Unit,
    onRepDelta: (Int) -> Unit,
    onRepeatWorkout: () -> String?,
    onSaveWorkout: () -> String?,
    onExport: () -> Unit,
    onImport: (String) -> Unit,
    onPairInvite: (String) -> Unit,
    onConfirmPairing: () -> Unit,
    onCancelPairing: () -> Unit,
    onUnpair: () -> Unit,
    onSyncHostPort: (String, String) -> Unit,
    onWifiSync: () -> Unit,
    onLaunchQrScan: () -> Unit,
    onLock: () -> Unit,
    onRequestPostNotifications: () -> Unit,
) {
    var workoutError by remember { mutableStateOf<String?>(null) }
    val interactionsEnabled = !main.importInProgress
    ReminderPermissionExplainer(
        remindersEnabled = ReminderPreferences.isRemindersEnabled(
            LocalContext.current.applicationContext,
        ),
        onRequestPostNotifications = onRequestPostNotifications,
    )
    Scaffold(
        bottomBar = {
            NavigationBar {
                NavigationBarItem(
                    selected = main.selectedTab == IntegralViewModel.MainTab.Capture,
                    enabled = interactionsEnabled,
                    onClick = { onTab(IntegralViewModel.MainTab.Capture) },
                    icon = { Icon(Icons.Default.EditNote, contentDescription = null) },
                    label = { Text("Capture") },
                )
                NavigationBarItem(
                    selected = main.selectedTab == IntegralViewModel.MainTab.Workout,
                    enabled = interactionsEnabled,
                    onClick = { onTab(IntegralViewModel.MainTab.Workout) },
                    icon = { Icon(Icons.Default.FitnessCenter, contentDescription = null) },
                    label = { Text("Workout") },
                )
                NavigationBarItem(
                    selected = main.selectedTab == IntegralViewModel.MainTab.Today,
                    enabled = interactionsEnabled,
                    onClick = { onTab(IntegralViewModel.MainTab.Today) },
                    icon = { Icon(Icons.Default.Today, contentDescription = null) },
                    label = { Text("Today") },
                )
                NavigationBarItem(
                    selected = main.selectedTab == IntegralViewModel.MainTab.Sync,
                    enabled = interactionsEnabled,
                    onClick = { onTab(IntegralViewModel.MainTab.Sync) },
                    icon = { Icon(Icons.Default.Sync, contentDescription = null) },
                    label = { Text("Sync") },
                )
                NavigationBarItem(
                    selected = main.selectedTab == IntegralViewModel.MainTab.Settings,
                    enabled = interactionsEnabled,
                    onClick = { onTab(IntegralViewModel.MainTab.Settings) },
                    icon = { Icon(Icons.Default.Settings, contentDescription = null) },
                    label = { Text("Settings") },
                )
            }
        },
    ) { padding ->
        Box(
            modifier = Modifier
                .fillMaxSize()
                .padding(padding),
        ) {
            Column(
                modifier = Modifier
                    .fillMaxSize()
                    .padding(horizontal = 16.dp),
            ) {
            when (main.selectedTab) {
                IntegralViewModel.MainTab.Capture -> CaptureTab(
                    state = main.state,
                    onAdd = onAddCapture,
                    onFinish = onFinishTodo,
                    onFinishWithCategory = onFinishTodoWithCategory,
                )
                IntegralViewModel.MainTab.Workout -> WorkoutTab(
                    state = main.state,
                    error = workoutError,
                    onRepDelta = onRepDelta,
                    onRepeat = {
                        workoutError = onRepeatWorkout()
                    },
                    onSave = {
                        workoutError = onSaveWorkout()
                    },
                )
                IntegralViewModel.MainTab.Today -> TodayTab(
                    state = main.state,
                    onSaveRating = onSaveRating,
                )
                IntegralViewModel.MainTab.Sync -> SyncTab(
                    main = main,
                    syncActionsEnabled = interactionsEnabled && !main.pairingBusy,
                    onExport = onExport,
                    onImport = onImport,
                    onPairInvite = onPairInvite,
                    onConfirmPairing = onConfirmPairing,
                    onCancelPairing = onCancelPairing,
                    onUnpair = onUnpair,
                    onSyncHostPort = onSyncHostPort,
                    onWifiSync = onWifiSync,
                    onLaunchQrScan = onLaunchQrScan,
                    onLock = onLock,
                )
                IntegralViewModel.MainTab.Settings -> SettingsTab()
            }
            }
            if (main.importInProgress) {
                val blockInput = remember { MutableInteractionSource() }
                Box(
                    modifier = Modifier
                        .fillMaxSize()
                        .clickable(
                            indication = null,
                            interactionSource = blockInput,
                            onClick = {},
                        ),
                    contentAlignment = Alignment.Center,
                ) {
                    Column(horizontalAlignment = Alignment.CenterHorizontally) {
                        CircularProgressIndicator()
                        Text(
                            stringResource(R.string.unlocking_data),
                            modifier = Modifier.padding(top = 8.dp),
                        )
                    }
                }
            }
        }
    }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun CaptureTab(
    state: PhoneLocalState,
    onAdd: (String, String, String) -> Unit,
    onFinish: (String) -> Unit,
    onFinishWithCategory: (String, String) -> Unit,
) {
    var text by remember { mutableStateOf("") }
    var pendingTodoId by remember { mutableStateOf<String?>(null) }
    var chipCategory by remember { mutableStateOf("") }
    val today = state.todayIso()
    val openTodos = state.openCaptureTodos()

    Column(modifier = Modifier.fillMaxSize()) {
        OutlinedTextField(
            value = text,
            onValueChange = { text = it },
            modifier = Modifier
                .fillMaxWidth()
                .padding(top = 8.dp),
            placeholder = { Text("Capture a thought or todo…") },
            singleLine = true,
            keyboardOptions = KeyboardOptions(imeAction = ImeAction.Done),
            keyboardActions = KeyboardActions(
                onDone = {
                    if (text.isNotBlank()) {
                        pendingTodoId = null
                        onAdd(text, today, chipCategory.ifBlank { state.lastCaptureCategory })
                        text = ""
                    }
                },
            ),
        )
        FlowRow(
            horizontalArrangement = Arrangement.spacedBy(8.dp),
            modifier = Modifier.padding(vertical = 8.dp),
        ) {
            FilterChip(
                selected = chipCategory == PhoneCategories.TODAY_CHIP,
                onClick = { chipCategory = PhoneCategories.TODAY_CHIP },
                label = { Text(PhoneCategories.TODAY_CHIP) },
            )
            if (state.lastCaptureCategory.isNotBlank()) {
                FilterChip(
                    selected = chipCategory == state.lastCaptureCategory,
                    onClick = { chipCategory = state.lastCaptureCategory },
                    label = { Text(state.lastCaptureCategory) },
                )
            }
            PhoneCategories.ALL.take(4).forEach { cat ->
                FilterChip(
                    selected = chipCategory == cat,
                    onClick = { chipCategory = cat },
                    label = { Text(cat.take(12)) },
                )
            }
        }
        Button(
            onClick = {
                if (text.isNotBlank()) {
                    onAdd(text, today, chipCategory.ifBlank { state.lastCaptureCategory })
                    text = ""
                }
            },
            modifier = Modifier
                .fillMaxWidth()
                .heightIn(min = 48.dp),
        ) {
            Icon(Icons.Default.Add, contentDescription = null)
            Text("Add", modifier = Modifier.padding(start = 8.dp))
        }
        LazyColumn(
            modifier = Modifier
                .weight(1f)
                .fillMaxWidth(),
            contentPadding = PaddingValues(bottom = 72.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            items(openTodos, key = { it.id }) { todo ->
                TodoRow(
                    todo = todo,
                    todayIso = today,
                    showChips = pendingTodoId == todo.id,
                    onFinish = {
                        if (todo.category.isBlank()) {
                            pendingTodoId = todo.id
                        } else {
                            onFinish(todo.id)
                        }
                    },
                    onChipFinish = { cat ->
                        onFinishWithCategory(todo.id, cat)
                        pendingTodoId = null
                    },
                )
            }
        }
    }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun TodoRow(
    todo: LocalTodo,
    todayIso: String,
    showChips: Boolean,
    onFinish: () -> Unit,
    onChipFinish: (String) -> Unit,
) {
    Column {
        if (todo.workDate.isNotBlank() && todo.workDate < todayIso) {
            Text(
                "From ${todo.workDate}",
                style = MaterialTheme.typography.labelSmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.SpaceBetween,
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Text(todo.text, modifier = Modifier.weight(1f))
            FilledTonalButton(onClick = onFinish, modifier = Modifier.heightIn(min = 48.dp)) {
                Text("Finish")
            }
        }
        if (showChips) {
            Text("Pick an area:", style = MaterialTheme.typography.labelMedium)
            FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                PhoneCategories.ALL.forEach { cat ->
                    FilterChip(
                        selected = false,
                        onClick = { onChipFinish(cat) },
                        label = { Text(cat) },
                    )
                }
            }
        }
    }
}

@Composable
private fun WorkoutTab(
    state: PhoneLocalState,
    error: String?,
    onRepDelta: (Int) -> Unit,
    onRepeat: () -> Unit,
    onSave: () -> Unit,
) {
    Column(
        modifier = Modifier
            .fillMaxSize()
            .padding(vertical = 8.dp),
        verticalArrangement = Arrangement.spacedBy(16.dp),
    ) {
        OutlinedButton(
            onClick = onRepeat,
            modifier = Modifier
                .fillMaxWidth()
                .heightIn(min = 48.dp),
        ) {
            Text("Repeat last session")
        }
        Text(state.lastWorkoutExerciseName, style = MaterialTheme.typography.titleMedium)
        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.SpaceEvenly,
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Button(
                onClick = { onRepDelta(-1) },
                modifier = Modifier.heightIn(min = 48.dp),
            ) { Text("−", style = MaterialTheme.typography.headlineMedium) }
            Text(
                "${state.lastWorkoutReps} reps",
                style = MaterialTheme.typography.headlineMedium,
            )
            Button(
                onClick = { onRepDelta(1) },
                modifier = Modifier.heightIn(min = 48.dp),
            ) { Text("+", style = MaterialTheme.typography.headlineMedium) }
        }
        error?.let { Text(it, color = MaterialTheme.colorScheme.error) }
        Spacer(modifier = Modifier.weight(1f))
        Button(
            onClick = onSave,
            modifier = Modifier
                .fillMaxWidth()
                .heightIn(min = 48.dp),
        ) {
            Text("Save workout")
        }
    }
}

@Composable
private fun TodayTab(
    state: PhoneLocalState,
    onSaveRating: (String, Int, String) -> Unit,
) {
    val today = state.todayIso()
    var expanded by remember { mutableStateOf<String?>(null) }
  var rating by remember { mutableIntStateOf(5) }
    var notes by remember { mutableStateOf("") }
    val rows = PhoneCategories.ALL.map { cat ->
        cat to state.dayEntryFor(today, cat)
    }.sortedBy { (_, entry) -> if (entry == null || entry.rating <= 0) 0 else 1 }

    Column(modifier = Modifier.fillMaxSize()) {
        Text(
            "Today — one honest pass through your areas.",
            style = MaterialTheme.typography.titleMedium,
            modifier = Modifier.padding(vertical = 8.dp),
        )
        Text(
            "Checklists and extra numbers stay on desktop in v1.",
            style = MaterialTheme.typography.bodySmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
        LazyColumn(
            modifier = Modifier
                .weight(1f)
                .fillMaxWidth(),
            contentPadding = PaddingValues(bottom = 72.dp),
        ) {
            items(rows, key = { it.first }) { (category, entry) ->
                val logged = entry != null && entry.rating > 0
                Column(modifier = Modifier.padding(vertical = 6.dp)) {
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.SpaceBetween,
                    ) {
                        Text(category)
                        Text(if (logged) "${entry!!.rating}/10" else "Not logged")
                    }
                    OutlinedButton(
                        onClick = {
                            expanded = if (expanded == category) null else category
                            rating = entry?.rating?.coerceIn(1, 10) ?: 5
                            notes = entry?.notes.orEmpty()
                        },
                        modifier = Modifier.fillMaxWidth(),
                    ) {
                        Text(if (expanded == category) "Close" else "Rate")
                    }
                    if (expanded == category) {
                        RatingPicker(selected = rating, onSelect = { rating = it })
                        OutlinedTextField(
                            value = notes,
                            onValueChange = { notes = it },
                            modifier = Modifier.fillMaxWidth(),
                            label = { Text("Note (optional)") },
                        )
                        Button(
                            onClick = {
                                onSaveRating(category, rating, notes)
                                expanded = null
                            },
                            modifier = Modifier
                                .fillMaxWidth()
                                .heightIn(min = 48.dp),
                        ) {
                            Text("Save $category")
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun RatingPicker(selected: Int, onSelect: (Int) -> Unit) {
    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            (1..5).forEach { n ->
                FilledTonalButton(
                    onClick = { onSelect(n) },
                    modifier = Modifier
                        .weight(1f)
                        .heightIn(min = 48.dp),
                ) {
                    Text("$n")
                }
            }
        }
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            (6..10).forEach { n ->
                FilledTonalButton(
                    onClick = { onSelect(n) },
                    modifier = Modifier
                        .weight(1f)
                        .heightIn(min = 48.dp),
                ) {
                    Text("$n")
                }
            }
        }
    }
}

@Composable
private fun SyncTab(
    main: IntegralViewModel.UiState.Main,
    syncActionsEnabled: Boolean,
    onExport: () -> Unit,
    onImport: (String) -> Unit,
    onPairInvite: (String) -> Unit,
    onConfirmPairing: () -> Unit,
    onCancelPairing: () -> Unit,
    onUnpair: () -> Unit,
    onSyncHostPort: (String, String) -> Unit,
    onWifiSync: () -> Unit,
    onLaunchQrScan: () -> Unit,
    onLock: () -> Unit,
) {
    var importPass by remember { mutableStateOf("") }
    var inviteText by remember { mutableStateOf("") }
    var syncHost by remember(main.syncHost) { mutableStateOf(main.syncHost) }
    var syncPort by remember(main.syncPort) { mutableStateOf(main.syncPort) }
    Column(
        modifier = Modifier
            .fillMaxSize()
            .padding(vertical = 8.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        Text("Sync", style = MaterialTheme.typography.titleLarge)
        main.pairedDesktopLabel?.let {
            Text("Paired: $it", style = MaterialTheme.typography.bodyMedium)
        }
        if (main.pairingMatchCode != null) {
            Text("Match code: ${main.pairingMatchCode}", style = MaterialTheme.typography.headlineSmall)
            Text(
                "Confirm this code on your computer, then tap Done here.",
                style = MaterialTheme.typography.bodySmall,
            )
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Button(onClick = onConfirmPairing, enabled = syncActionsEnabled) { Text("Done") }
                OutlinedButton(onClick = onCancelPairing, enabled = syncActionsEnabled) { Text("Cancel") }
            }
        } else {
            OutlinedTextField(
                value = inviteText,
                onValueChange = { inviteText = it },
                modifier = Modifier.fillMaxWidth(),
                enabled = syncActionsEnabled,
                label = { Text("Pairing code from computer") },
                minLines = 2,
            )
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                OutlinedButton(
                    onClick = onLaunchQrScan,
                    enabled = syncActionsEnabled,
                    modifier = Modifier.weight(1f),
                ) { Text("Scan QR") }
                Button(
                    onClick = { onPairInvite(inviteText) },
                    enabled = syncActionsEnabled && inviteText.isNotBlank(),
                    modifier = Modifier.weight(1f),
                ) { Text("Connect") }
            }
        }
        if (!main.pairedDesktopLabel.isNullOrBlank()) {
            OutlinedTextField(
                value = syncHost,
                onValueChange = {
                    syncHost = it
                    onSyncHostPort(syncHost, syncPort)
                },
                modifier = Modifier.fillMaxWidth(),
                enabled = syncActionsEnabled,
                label = { Text("Computer IP") },
                singleLine = true,
            )
            OutlinedTextField(
                value = syncPort,
                onValueChange = {
                    syncPort = it
                    onSyncHostPort(syncHost, syncPort)
                },
                modifier = Modifier.fillMaxWidth(),
                enabled = syncActionsEnabled,
                label = { Text("Port (from computer Sync screen)") },
                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
                singleLine = true,
            )
            Button(
                onClick = onWifiSync,
                enabled = syncActionsEnabled,
                modifier = Modifier
                    .fillMaxWidth()
                    .heightIn(min = 48.dp),
            ) {
                Text("Sync now (Wi-Fi)")
            }
            OutlinedButton(
                onClick = onUnpair,
                enabled = syncActionsEnabled,
                modifier = Modifier.fillMaxWidth(),
            ) { Text("Unpair this computer") }
        }
        if (main.pairingBusy) {
            CircularProgressIndicator()
        }
        Button(
            onClick = onExport,
            enabled = syncActionsEnabled,
            modifier = Modifier
                .fillMaxWidth()
                .heightIn(min = 48.dp),
        ) {
            Text("Export sync file")
        }
        OutlinedTextField(
            value = importPass,
            onValueChange = { importPass = it },
            modifier = Modifier.fillMaxWidth(),
            enabled = syncActionsEnabled,
            label = { Text("Passphrase for import file") },
            visualTransformation = PasswordVisualTransformation(),
            keyboardOptions = PassphraseKeyboardOptions,
            singleLine = true,
        )
        Button(
            onClick = { onImport(importPass) },
            enabled = syncActionsEnabled && importPass.isNotBlank(),
            modifier = Modifier
                .fillMaxWidth()
                .heightIn(min = 48.dp),
        ) {
            Text("Import sync file")
        }
        main.syncMessage?.let { Text(it, style = MaterialTheme.typography.bodyMedium) }
        Text(
            stringResource(R.string.sync_strength_note),
            style = MaterialTheme.typography.bodySmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
        Spacer(modifier = Modifier.weight(1f))
        OutlinedButton(
            onClick = onLock,
            enabled = syncActionsEnabled,
            modifier = Modifier.fillMaxWidth(),
        ) {
            Text("Lock now")
        }
    }
}