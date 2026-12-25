package com.earthboundtrev.integral.spike.reminders

import android.app.AlarmManager
import android.app.NotificationManager
import android.content.Context
import androidx.test.core.app.ApplicationProvider
import org.robolectric.Shadows
import org.robolectric.shadows.ShadowAlarmManager
import java.time.Clock
import java.time.LocalDate
import java.time.LocalTime
import java.time.ZoneId
import java.time.ZonedDateTime

internal object ReminderTestSupport {
    val zoneId: ZoneId = ZoneId.of("America/Los_Angeles")

    fun appContext(): Context = ApplicationProvider.getApplicationContext()

    fun clearReminderState(context: Context = appContext()) {
        context.applicationContext.getSharedPreferences(ReminderConstants.PREFS_NAME, Context.MODE_PRIVATE)
            .edit()
            .clear()
            .commit()
    }

    fun setFixedNow(date: LocalDate, time: LocalTime) {
        ReminderTimeSource.zoneId = zoneId
        val zdt = ZonedDateTime.of(date, time, zoneId)
        ReminderTimeSource.clock = Clock.fixed(zdt.toInstant(), zoneId)
    }

    fun enableNotifications(context: Context = appContext()) {
        val nm = context.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        Shadows.shadowOf(nm).setNotificationsEnabled(true)
    }

    fun nextScheduledTriggerAt(context: Context = appContext()): Long? {
        val am = context.getSystemService(Context.ALARM_SERVICE) as AlarmManager
        val shadow = Shadows.shadowOf(am) as ShadowAlarmManager
        return shadow.peekNextScheduledAlarm()?.triggerAtTime
    }

    fun scheduledInstant(context: Context = appContext()): ZonedDateTime? {
        val trigger = nextScheduledTriggerAt(context) ?: return null
        return ZonedDateTime.ofInstant(java.time.Instant.ofEpochMilli(trigger), zoneId)
    }

    fun notificationCount(context: Context = appContext()): Int {
        val nm = context.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        return Shadows.shadowOf(nm).size()
    }

    fun resetAll() {
        ReminderTimeSource.resetForTests()
        val ctx = appContext()
        clearReminderState(ctx)
        ReminderScheduler.cancelReminders(ctx)
    }
}