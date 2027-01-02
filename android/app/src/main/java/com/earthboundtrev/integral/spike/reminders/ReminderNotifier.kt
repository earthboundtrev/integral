package com.earthboundtrev.integral.spike.reminders

import android.app.NotificationChannel
import android.app.NotificationManager
import android.content.Context
import android.os.Build
import androidx.core.app.NotificationCompat
import androidx.core.app.NotificationManagerCompat
import com.earthboundtrev.integral.spike.R

object ReminderNotifier {
  private const val NOTIFICATION_ID = 47801

  fun ensureChannel(context: Context) {
    if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) return
    val manager = context.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
    val channel = NotificationChannel(
      ReminderConstants.CHANNEL_ID,
      ReminderConstants.CHANNEL_NAME,
      NotificationManager.IMPORTANCE_DEFAULT,
    ).apply {
      description = context.getString(R.string.reminder_channel_description)
      lockscreenVisibility = NotificationCompat.VISIBILITY_PRIVATE
    }
    manager.createNotificationChannel(channel)
  }

  /**
   * Posts a gentle fixed-copy reminder. Never includes user logging data.
   * No-op (no crash) when notifications are disabled or permission denied (API 33+).
   */
  fun postReminder(context: Context, messageBodyIndex: Int): Boolean {
    if (!ReminderPreferences.isRemindersEnabled(context)) return false
    if (!notificationsPermitted(context)) return false
    ensureChannel(context)
    val bodies = context.resources.getStringArray(R.array.reminder_message_bodies)
    val body = bodies[messageBodyIndex % bodies.size]
    val notification = NotificationCompat.Builder(context, ReminderConstants.CHANNEL_ID)
      .setSmallIcon(R.drawable.ic_stat_reminder)
      .setContentTitle(context.getString(R.string.reminder_notification_title))
      .setContentText(body)
      .setStyle(NotificationCompat.BigTextStyle().bigText(body))
      .setVisibility(NotificationCompat.VISIBILITY_PRIVATE)
      .setContentIntent(ReminderTabNavigation.buildReminderContentPendingIntent(context))
      .setAutoCancel(true)
      .setOnlyAlertOnce(true)
      .build()
    return try {
      NotificationManagerCompat.from(context).notify(NOTIFICATION_ID, notification)
      true
    } catch (_: SecurityException) {
      false
    }
  }

  /**
   * Exposed for unit testing via package-visible checks in JVM tests (duplicate logic).
   */
  fun notificationsPermitted(context: Context): Boolean =
    notificationPostPermitted(
      remindersEnabled = ReminderPreferences.isRemindersEnabled(context),
      areNotificationsEnabled = NotificationManagerCompat.from(context).areNotificationsEnabled(),
    )

  /**
   * Pure gate for unit tests (API 33+ when permission denied → areNotificationsEnabled false).
   */
  fun notificationPostPermitted(
    remindersEnabled: Boolean,
    areNotificationsEnabled: Boolean,
  ): Boolean = remindersEnabled && areNotificationsEnabled

  /** Clears the active logging-reminder notification from the tray (#482). */
  fun cancelActiveReminder(context: Context) {
    NotificationManagerCompat.from(context.applicationContext).cancel(NOTIFICATION_ID)
  }
}