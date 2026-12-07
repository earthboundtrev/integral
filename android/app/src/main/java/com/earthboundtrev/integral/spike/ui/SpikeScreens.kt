package com.earthboundtrev.integral.spike.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.Button
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.ui.unit.dp
import com.earthboundtrev.integral.spike.R
import com.earthboundtrev.integral.spike.sync.SyncBundle

@Composable
fun NeedFileScreen(onPickFile: () -> Unit) {
    Column(
        modifier = Modifier
            .fillMaxSize()
            .padding(24.dp),
        verticalArrangement = Arrangement.Center,
        horizontalAlignment = Alignment.CenterHorizontally,
    ) {
        Text(stringResource(R.string.read_only_hint))
        Button(onClick = onPickFile, modifier = Modifier.padding(top = 16.dp)) {
            Text(stringResource(R.string.choose_sync_file))
        }
    }
}

@Composable
fun UnlockScreen(
    fileLabel: String,
    error: String?,
    unlocking: Boolean,
    onUnlock: (String) -> Unit,
    onPickFile: (() -> Unit)?,
) {
    var passphrase by remember { mutableStateOf("") }
    Column(
        modifier = Modifier
            .fillMaxSize()
            .padding(24.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        Text(text = fileLabel, style = MaterialTheme.typography.titleMedium)
        OutlinedTextField(
            value = passphrase,
            onValueChange = { passphrase = it },
            modifier = Modifier.fillMaxWidth(),
            label = { Text("Passphrase") },
            visualTransformation = PasswordVisualTransformation(),
            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Password),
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
        onPickFile?.let { pick ->
            Button(onClick = pick, modifier = Modifier.fillMaxWidth()) {
                Text(stringResource(R.string.choose_sync_file))
            }
        }
        Text(stringResource(R.string.read_only_hint), style = MaterialTheme.typography.bodySmall)
    }
}

@Composable
fun UnlockedScreen(bundle: SyncBundle, onLock: () -> Unit) {
    LazyColumn(
        modifier = Modifier.fillMaxSize(),
        contentPadding = PaddingValues(16.dp),
        verticalArrangement = Arrangement.spacedBy(16.dp),
    ) {
        item {
            Text("Exported ${bundle.exportedAt}", style = MaterialTheme.typography.labelMedium)
            Button(onClick = onLock) { Text("Lock") }
        }
        item { Text(stringResource(R.string.day_entries), style = MaterialTheme.typography.titleMedium) }
        if (bundle.dayEntries.isEmpty()) {
            item { Text("—") }
        } else {
            items(bundle.dayEntries) { entry ->
                Text("${entry.date} · ${entry.category} · ${entry.rating}\n${entry.notes}")
            }
        }
        item { Text(stringResource(R.string.todos), style = MaterialTheme.typography.titleMedium) }
        if (bundle.todos.isEmpty()) {
            item { Text("—") }
        } else {
            items(bundle.todos) { todo ->
                val mark = if (todo.completed) "✓" else "○"
                Text("$mark ${todo.title}")
            }
        }
        item { Text(stringResource(R.string.workouts), style = MaterialTheme.typography.titleMedium) }
        if (bundle.workoutSessions.isEmpty()) {
            item { Text("—") }
        } else {
            items(bundle.workoutSessions) { session ->
                Text("${session.startedAt} · ${session.label} (${session.id})")
            }
        }
    }
}