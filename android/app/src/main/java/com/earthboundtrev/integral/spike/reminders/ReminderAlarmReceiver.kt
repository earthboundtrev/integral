package com.earthboundtrev.integral.spike.reminders

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent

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
        ReminderWakeUp.processDueReminderWakeUp(app)
        ReminderScheduler.scheduleNextReminder(app)
    }
}