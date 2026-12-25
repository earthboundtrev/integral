package com.earthboundtrev.integral.spike.reminders

import android.app.AlarmManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import java.time.ZonedDateTime

/**
 * Schedules a single inexact idle alarm for the next daytime reminder slot.
 */
object ReminderScheduler {
    const val ALARM_REQUEST_CODE = 47800

    /**
     * First launch when no alarm is pending: schedule only (no wake-up notification while
     * the user is opening the app). Does not overwrite an existing pending alarm.
     */
    fun ensureReminderScheduled(context: Context) {
        val app = context.applicationContext
        if (!ReminderPreferences.isRemindersEnabled(app)) {
            cancelReminders(app)
            return
        }
        if (hasPendingReminderAlarm(app)) {
            return
        }
        scheduleNextReminder(app)
    }

    fun scheduleNextReminder(
        context: Context,
        now: ZonedDateTime = ReminderTimeSource.now(),
    ) {
        val app = context.applicationContext
        if (!ReminderPreferences.isRemindersEnabled(app)) {
            cancelReminders(app)
            return
        }
        ReminderNotifier.ensureChannel(app)
        val alarmManager = app.getSystemService(Context.ALARM_SERVICE) as AlarmManager
        val triggerAt = ReminderScheduleLogic.nextAlarmAfter(now)
        val pending = alarmPendingIntent(app, createIfMissing = true) ?: return
        alarmManager.setAndAllowWhileIdle(
            AlarmManager.RTC_WAKEUP,
            triggerAt.toInstant().toEpochMilli(),
            pending,
        )
    }

    fun cancelReminders(context: Context) {
        val app = context.applicationContext
        val alarmManager = app.getSystemService(Context.ALARM_SERVICE) as AlarmManager
        val pending = alarmPendingIntent(app, createIfMissing = true) ?: return
        alarmManager.cancel(pending)
        pending.cancel()
    }

    fun hasPendingReminderAlarm(context: Context): Boolean =
        alarmPendingIntent(context.applicationContext, createIfMissing = false) != null

    internal fun alarmIntent(context: Context): Intent =
        Intent(context, ReminderAlarmReceiver::class.java).apply {
            action = ReminderConstants.ACTION_ALARM
        }

    internal fun alarmPendingIntent(
        context: Context,
        createIfMissing: Boolean,
    ): PendingIntent? {
        val flags = PendingIntent.FLAG_IMMUTABLE or
            (if (createIfMissing) PendingIntent.FLAG_UPDATE_CURRENT else PendingIntent.FLAG_NO_CREATE)
        return PendingIntent.getBroadcast(
            context,
            ALARM_REQUEST_CODE,
            alarmIntent(context),
            flags,
        )
    }
}