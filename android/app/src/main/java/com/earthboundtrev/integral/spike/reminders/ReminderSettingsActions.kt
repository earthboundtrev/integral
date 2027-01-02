package com.earthboundtrev.integral.spike.reminders

import android.content.Context

/**
 * User-facing reminder on/off from Settings (#482). Wires prefs to scheduler and notification tray.
 */
object ReminderSettingsActions {
    fun setRemindersEnabled(context: Context, enabled: Boolean) {
        val app = context.applicationContext
        ReminderPreferences.setRemindersEnabled(app, enabled)
        if (enabled) {
            ReminderScheduler.scheduleNextReminder(app)
        } else {
            ReminderScheduler.cancelReminders(app)
            ReminderNotifier.cancelActiveReminder(app)
        }
    }
}