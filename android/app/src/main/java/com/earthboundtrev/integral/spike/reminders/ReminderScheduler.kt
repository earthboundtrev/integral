package com.earthboundtrev.integral.spike.reminders

import android.app.AlarmManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import java.time.ZoneId
import java.time.ZonedDateTime

/**
 * Schedules a single inexact idle alarm for the next daytime reminder slot.
 */
object ReminderScheduler {
  private const val ALARM_REQUEST_CODE = 47800

  fun scheduleNextReminder(context: Context) {
    val app = context.applicationContext
    if (!ReminderPreferences.isRemindersEnabled(app)) {
      cancelReminders(app)
      return
    }
    ReminderNotifier.ensureChannel(app)
    val alarmManager = app.getSystemService(Context.ALARM_SERVICE) as AlarmManager
    val triggerAt = ReminderScheduleLogic.nextAlarmAfter(ZonedDateTime.now(ZoneId.systemDefault()))
    val pending = alarmPendingIntent(app)
    alarmManager.setAndAllowWhileIdle(
      AlarmManager.RTC_WAKEUP,
      triggerAt.toInstant().toEpochMilli(),
      pending,
    )
  }

  fun cancelReminders(context: Context) {
    val app = context.applicationContext
    val alarmManager = app.getSystemService(Context.ALARM_SERVICE) as AlarmManager
    alarmManager.cancel(alarmPendingIntent(app))
  }

  internal fun alarmIntent(context: Context): Intent =
    Intent(context, ReminderAlarmReceiver::class.java).apply {
      action = ReminderConstants.ACTION_ALARM
    }

  private fun alarmPendingIntent(context: Context): PendingIntent =
    PendingIntent.getBroadcast(
      context,
      ALARM_REQUEST_CODE,
      alarmIntent(context),
      PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
    )
}