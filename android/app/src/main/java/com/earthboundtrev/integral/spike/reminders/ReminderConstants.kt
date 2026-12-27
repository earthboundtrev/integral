package com.earthboundtrev.integral.spike.reminders

import java.time.LocalTime

object ReminderConstants {
    const val PREFS_NAME = "integral_logging_reminders"
    const val KEY_ENABLED = "reminders_enabled"
    const val KEY_POST_NOTIFICATION_PROMPT_SHOWN = "post_notification_prompt_shown"
    const val KEY_STATE_DATE = "reminder_state_date"
    const val KEY_SENT_SLOTS = "reminder_sent_slots"
    const val KEY_LAST_LOGGED_LOCAL_DATE = "last_logged_local_date"

    const val CHANNEL_ID = "logging_reminders"
    const val CHANNEL_NAME = "Logging reminders"

    const val ACTION_ALARM = "com.earthboundtrev.integral.spike.action.REMINDER_ALARM"

    val DEFAULT_SLOT_TIMES: List<LocalTime> = listOf(
        LocalTime.of(9, 0),
        LocalTime.of(12, 0),
        LocalTime.of(15, 0),
        LocalTime.of(18, 0),
    )

    /** Quiet hours [21:00, 09:00) — no notifications posted in this window. */
    val QUIET_START: LocalTime = LocalTime.of(21, 0)
    val QUIET_END: LocalTime = LocalTime.of(9, 0)

    val SLOT_KEYS: List<String> = listOf("09:00", "12:00", "15:00", "18:00")

    /** Mirrors manifest intent-filter actions (string literals avoid JVM unit-test NPE on Intent stubs). */
    val SYSTEM_RESCHEDULE_ACTIONS: Set<String> = setOf(
        "android.intent.action.BOOT_COMPLETED",
        "android.intent.action.LOCKED_BOOT_COMPLETED",
        "android.intent.action.MY_PACKAGE_REPLACED",
        "android.intent.action.TIME_SET",
        "android.intent.action.TIMEZONE_CHANGED",
    )
}