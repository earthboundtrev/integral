package com.earthboundtrev.integral.spike.reminders

import android.app.NotificationManager
import android.content.Context
import android.content.Intent
import android.os.Build
import android.provider.Settings
import androidx.core.app.NotificationManagerCompat

/**
 * System notification / channel state for the Reminders settings card (#482).
 */
object ReminderNotificationSettings {

    enum class SettingsIntentTarget {
        AppNotifications,
        ReminderChannel,
    }

    fun isReminderChannelMuted(context: Context): Boolean {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) return false
        val manager =
            context.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        val channel = manager.getNotificationChannel(ReminderConstants.CHANNEL_ID) ?: return false
        return channel.importance == NotificationManager.IMPORTANCE_NONE
    }

    fun shouldShowNotificationsOffBanner(
        remindersEnabled: Boolean,
        appNotificationsEnabled: Boolean,
        reminderChannelMuted: Boolean,
    ): Boolean {
        if (!remindersEnabled) return false
        return !appNotificationsEnabled || reminderChannelMuted
    }

    fun shouldShowNotificationsOffBanner(context: Context): Boolean {
        val app = context.applicationContext
        if (!ReminderPreferences.isRemindersEnabled(app)) return false
        val compat = NotificationManagerCompat.from(app)
        return shouldShowNotificationsOffBanner(
            remindersEnabled = true,
            appNotificationsEnabled = compat.areNotificationsEnabled(),
            reminderChannelMuted = isReminderChannelMuted(app),
        )
    }

    fun settingsIntentTarget(
        appNotificationsEnabled: Boolean,
        reminderChannelMuted: Boolean,
    ): SettingsIntentTarget =
        if (appNotificationsEnabled && reminderChannelMuted) {
            SettingsIntentTarget.ReminderChannel
        } else {
            SettingsIntentTarget.AppNotifications
        }

    fun buildNotificationSettingsIntent(
        context: Context,
        packageName: String = context.packageName,
    ): Intent {
        val compat = NotificationManagerCompat.from(context.applicationContext)
        val appEnabled = compat.areNotificationsEnabled()
        val channelMuted = isReminderChannelMuted(context.applicationContext)
        return when (settingsIntentTarget(appEnabled, channelMuted)) {
            SettingsIntentTarget.ReminderChannel -> Intent(
                Settings.ACTION_CHANNEL_NOTIFICATION_SETTINGS,
            ).apply {
                putExtra(Settings.EXTRA_APP_PACKAGE, packageName)
                putExtra(Settings.EXTRA_CHANNEL_ID, ReminderConstants.CHANNEL_ID)
            }
            SettingsIntentTarget.AppNotifications -> Intent(
                Settings.ACTION_APP_NOTIFICATION_SETTINGS,
            ).apply {
                putExtra(Settings.EXTRA_APP_PACKAGE, packageName)
            }
        }
    }
}