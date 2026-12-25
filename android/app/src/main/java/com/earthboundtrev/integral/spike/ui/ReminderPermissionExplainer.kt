package com.earthboundtrev.integral.spike.ui

import android.Manifest
import android.content.pm.PackageManager
import android.os.Build
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.res.stringResource
import androidx.core.content.ContextCompat
import com.earthboundtrev.integral.spike.R
import com.earthboundtrev.integral.spike.reminders.ReminderPermissionPromptLogic
import com.earthboundtrev.integral.spike.reminders.ReminderPreferences

/**
 * One-time POST_NOTIFICATIONS explainer while the app is unlocked (#482).
 */
@Composable
fun ReminderPermissionExplainer(
    remindersEnabled: Boolean,
    onRequestPostNotifications: () -> Unit,
) {
    val app = LocalContext.current.applicationContext
    var showDialog by remember { mutableStateOf(false) }

    LaunchedEffect(remindersEnabled) {
        if (
            ReminderPermissionPromptLogic.shouldShowPostNotificationExplainer(
                sdkInt = Build.VERSION.SDK_INT,
                remindersEnabled = remindersEnabled,
                promptAlreadyShown = ReminderPreferences.wasPostNotificationPromptShown(app),
                hasPostNotificationPermission = hasPostNotificationPermission(app),
            )
        ) {
            showDialog = true
        }
    }

    if (!showDialog) return

    AlertDialog(
        onDismissRequest = {
            ReminderPreferences.markPostNotificationPromptShown(app)
            showDialog = false
        },
        title = { Text(stringResource(R.string.reminder_permission_dialog_title)) },
        text = { Text(stringResource(R.string.reminder_permission_dialog_body)) },
        confirmButton = {
            TextButton(
                onClick = {
                    ReminderPreferences.markPostNotificationPromptShown(app)
                    showDialog = false
                    onRequestPostNotifications()
                },
            ) {
                Text(stringResource(R.string.reminder_permission_allow))
            }
        },
        dismissButton = {
            TextButton(
                onClick = {
                    ReminderPreferences.markPostNotificationPromptShown(app)
                    showDialog = false
                },
            ) {
                Text(stringResource(R.string.reminder_permission_not_now))
            }
        },
    )
}

internal fun hasPostNotificationPermission(context: android.content.Context): Boolean {
    if (Build.VERSION.SDK_INT < Build.VERSION_CODES.TIRAMISU) return true
    return ContextCompat.checkSelfPermission(
        context,
        Manifest.permission.POST_NOTIFICATIONS,
    ) == PackageManager.PERMISSION_GRANTED
}