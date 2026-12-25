package com.earthboundtrev.integral.spike.reminders

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import java.time.ZoneId
import java.time.ZonedDateTime

/**
 * Fires the next scheduled reminder alarm; posts at most one notification per wake-up.
 */
class ReminderAlarmReceiver : BroadcastReceiver() {
  override fun onReceive(context: Context, intent: Intent?) {
    if (intent?.action != ReminderConstants.ACTION_ALARM) return
    val app = context.applicationContext
    if (!ReminderPreferences.isRemindersEnabled(app)) {
      ReminderScheduler.cancelReminders(app)
      return
    }
    val zoneId = ZoneId.systemDefault()
    val now = ZonedDateTime.now(zoneId)
    val dayState = ReminderDayState.from(app, zoneId)
    val sent = dayState.sentSlotsForToday()
    val collapse = ReminderScheduleLogic.collapseMissedSlots(now, sent)
    if (collapse.postSlotKey != null && ReminderScheduleLogic.shouldPostAtAlarm(now)) {
      val index = ReminderScheduleLogic.messageBodyIndex(collapse.postSlotKey)
      val posted = ReminderNotifier.postReminder(app, index)
      if (posted) {
        dayState.markSlotsSent(collapse.markSentKeys)
      }
    }
    ReminderScheduler.scheduleNextReminder(app)
  }
}