package com.earthboundtrev.integral.spike.reminders

import java.time.LocalDate
import java.time.LocalDateTime
import java.time.LocalTime
import java.time.ZoneId
import java.time.ZonedDateTime

/**
 * Pure scheduling rules: next alarm, quiet hours, missed-slot collapse (at most one post).
 */
object ReminderScheduleLogic {
    fun isInQuietHours(time: LocalTime): Boolean {
        val start = ReminderConstants.QUIET_START
        val end = ReminderConstants.QUIET_END
        return if (start.isAfter(end)) {
            // Overnight: quiet from 21:00 through before 09:00
            !time.isBefore(start) || time.isBefore(end)
        } else {
            !time.isBefore(start) && time.isBefore(end)
        }
    }

    fun slotKeyForIndex(index: Int): String = ReminderConstants.SLOT_KEYS[index]

    fun indexForSlotKey(key: String): Int = ReminderConstants.SLOT_KEYS.indexOf(key)

    /**
     * Next alarm instant strictly after [from] at one of the default daytime slots,
     * skipping times that fall inside quiet hours (none of the default slots do).
     */
    fun nextAlarmAfter(
        from: ZonedDateTime,
        zoneId: ZoneId = from.zone,
    ): ZonedDateTime {
        var cursor = from
        repeat(366 * ReminderConstants.DEFAULT_SLOT_TIMES.size) {
            val candidates = slotTimesOnDate(cursor.toLocalDate(), zoneId)
            for (candidate in candidates) {
                if (candidate.isAfter(from)) {
                    return candidate
                }
            }
            cursor = cursor.toLocalDate().plusDays(1).atStartOfDay(zoneId)
        }
        error("Could not find next reminder slot")
    }

    fun slotTimesOnDate(date: LocalDate, zoneId: ZoneId): List<ZonedDateTime> =
        ReminderConstants.DEFAULT_SLOT_TIMES.map { time ->
            ZonedDateTime.of(date, time, zoneId)
        }

    /**
     * Slots whose scheduled time is at or before [now] today and not yet in [sentSlots].
     */
    fun dueSlotKeys(now: ZonedDateTime, sentSlots: Set<String>): List<String> {
        val today = now.toLocalDate()
        val zoneId = now.zone
        val due = mutableListOf<String>()
        ReminderConstants.DEFAULT_SLOT_TIMES.forEachIndexed { index, slotTime ->
            val key = slotKeyForIndex(index)
            if (key in sentSlots) return@forEachIndexed
            val slotInstant = ZonedDateTime.of(today, slotTime, zoneId)
            if (!slotInstant.isAfter(now)) {
                due.add(key)
            }
        }
        return due
    }

    /**
     * When one or more slots were missed, return the single slot to post (latest due),
     * and all slot keys to mark sent to prevent a burst.
     */
    data class WakeCollapse(
        val postSlotKey: String?,
        val markSentKeys: Set<String>,
    )

    fun collapseMissedSlots(
        now: ZonedDateTime,
        sentSlots: Set<String>,
    ): WakeCollapse {
        val due = dueSlotKeys(now, sentSlots)
        if (due.isEmpty()) {
            return WakeCollapse(postSlotKey = null, markSentKeys = emptySet())
        }
        val postKey = due.last()
        return WakeCollapse(postSlotKey = postKey, markSentKeys = due.toSet())
    }

    fun shouldPostAtAlarm(now: ZonedDateTime): Boolean =
        !isInQuietHours(now.toLocalTime())

    fun messageBodyIndex(slotKey: String): Int {
        val index = indexForSlotKey(slotKey)
        return if (index >= 0) index else 0
    }
}