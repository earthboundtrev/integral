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
        val app = context.applicationContext
        if (!ReminderPreferences.isRemindersEnabled(app)) {
            ReminderScheduler.cancelReminders(app)
            return
        }
        ReminderWakeUp.processDueReminderWakeUp(app)
        ReminderScheduler.scheduleNextReminder(app)
    }
}