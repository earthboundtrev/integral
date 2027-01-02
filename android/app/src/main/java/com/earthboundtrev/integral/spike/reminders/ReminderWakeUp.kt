package com.earthboundtrev.integral.spike.reminders

import android.content.Context
import java.time.ZonedDateTime

/**
 * Collapses missed daytime slots and posts at most one gentle reminder (anti-burst).
 * Does not schedule alarms — callers run [ReminderScheduler] afterward.
 */
object ReminderWakeUp {
    /**
     * @return `true` if a notification was posted successfully
     */
    fun processDueReminderWakeUp(
        context: Context,
        now: ZonedDateTime = ReminderTimeSource.now(),
    ): Boolean {
        val app = context.applicationContext
        if (!ReminderPreferences.isRemindersEnabled(app)) {
            return false
        }
        val zoneId = now.zone
        if (LoggedTodayMarker.isLoggedToday(app, zoneId)) {
            return false
        }
        val dayState = ReminderDayState.from(app, zoneId)
        val sent = dayState.sentSlotsForToday()
        val collapse = ReminderScheduleLogic.collapseMissedSlots(now, sent)
        if (collapse.postSlotKey == null) {
            return false
        }
        if (!ReminderScheduleLogic.shouldPostAtAlarm(now)) {
            return false
        }
        val index = ReminderScheduleLogic.messageBodyIndex(collapse.postSlotKey)
        val posted = ReminderNotifier.postReminder(app, index)
        if (posted) {
            dayState.markSlotsSent(collapse.markSentKeys)
        }
        return posted
    }
}