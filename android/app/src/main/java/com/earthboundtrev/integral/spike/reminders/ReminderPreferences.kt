package com.earthboundtrev.integral.spike.reminders

import android.content.Context

/**
 * App-private reminder settings (enabled flag only). Missing pref counts as enabled.
 * Used by #482 settings UI via [isRemindersEnabled] / [setRemindersEnabled].
 */
object ReminderPreferences {
    fun isRemindersEnabled(context: Context): Boolean {
        val prefs = context.applicationContext.getSharedPreferences(
            ReminderConstants.PREFS_NAME,
            Context.MODE_PRIVATE,
        )
        return prefs.getBoolean(ReminderConstants.KEY_ENABLED, true)
    }

    fun setRemindersEnabled(context: Context, enabled: Boolean) {
        context.applicationContext.getSharedPreferences(
            ReminderConstants.PREFS_NAME,
            Context.MODE_PRIVATE,
        ).edit()
            .putBoolean(ReminderConstants.KEY_ENABLED, enabled)
            .apply()
    }

    fun wasPostNotificationPromptShown(context: Context): Boolean =
        prefs(context).getBoolean(ReminderConstants.KEY_POST_NOTIFICATION_PROMPT_SHOWN, false)

    fun markPostNotificationPromptShown(context: Context) {
        prefs(context).edit()
            .putBoolean(ReminderConstants.KEY_POST_NOTIFICATION_PROMPT_SHOWN, true)
            .apply()
    }

    private fun prefs(context: Context) =
        context.applicationContext.getSharedPreferences(
            ReminderConstants.PREFS_NAME,
            Context.MODE_PRIVATE,
        )
}