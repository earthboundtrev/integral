package com.earthboundtrev.integral.spike.reminders

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent

/**
 * Reschedules reminders after reboot, app update, or clock/time-zone changes.
 * Strictly allowlists [ReminderConstants.SYSTEM_RESCHEDULE_ACTIONS].
 */
class ReminderRescheduleReceiver : BroadcastReceiver() {
  override fun onReceive(context: Context, intent: Intent?) {
    val action = intent?.action ?: return
    if (action !in ReminderConstants.SYSTEM_RESCHEDULE_ACTIONS) return
    if (!ReminderPreferences.isRemindersEnabled(context)) {
      ReminderScheduler.cancelReminders(context)
      return
    }
    ReminderScheduler.scheduleNextReminder(context)
  }
}