package com.earthboundtrev.integral.spike.reminders

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.time.LocalDate
import java.time.LocalTime
import java.time.ZoneId
import java.time.ZonedDateTime

class ReminderScheduleLogicTest {
    private val zone = ZoneId.of("America/Los_Angeles")

    @Test
    fun quietHours_blocks_21_00_through_08_59() {
        assertTrue(ReminderScheduleLogic.isInQuietHours(LocalTime.of(21, 0)))
        assertTrue(ReminderScheduleLogic.isInQuietHours(LocalTime.of(23, 30)))
        assertTrue(ReminderScheduleLogic.isInQuietHours(LocalTime.of(8, 59)))
        assertFalse(ReminderScheduleLogic.isInQuietHours(LocalTime.of(9, 0)))
        assertFalse(ReminderScheduleLogic.isInQuietHours(LocalTime.of(12, 0)))
        assertFalse(ReminderScheduleLogic.isInQuietHours(LocalTime.of(20, 59)))
    }

    @Test
    fun nextAlarmAfter_finds_same_day_slot() {
        val from = ZonedDateTime.of(LocalDate.of(2026, 6, 1), LocalTime.of(10, 30), zone)
        val next = ReminderScheduleLogic.nextAlarmAfter(from, zone)
        assertEquals(LocalTime.of(12, 0), next.toLocalTime())
        assertEquals(LocalDate.of(2026, 6, 1), next.toLocalDate())
    }

    @Test
    fun nextAlarmAfter_rolls_to_next_morning_after_evening() {
        val from = ZonedDateTime.of(LocalDate.of(2026, 6, 1), LocalTime.of(19, 0), zone)
        val next = ReminderScheduleLogic.nextAlarmAfter(from, zone)
        assertEquals(LocalTime.of(9, 0), next.toLocalTime())
        assertEquals(LocalDate.of(2026, 6, 2), next.toLocalDate())
    }

    @Test
    fun defaultSlotTimes_matchWindowsSchedule() {
        val keys = ReminderConstants.SLOT_KEYS
        assertEquals(listOf("09:00", "12:00", "15:00", "18:00"), keys)
    }

    @Test
    fun dueSlotKeys_lists_missed_daytime_slots() {
        val now = ZonedDateTime.of(LocalDate.of(2026, 6, 1), LocalTime.of(16, 0), zone)
        val due = ReminderScheduleLogic.dueSlotKeys(now, emptySet())
        assertEquals(listOf("09:00", "12:00", "15:00"), due)
    }

    @Test
    fun collapseMissedSlots_posts_one_and_marks_all_due() {
        val now = ZonedDateTime.of(LocalDate.of(2026, 6, 1), LocalTime.of(17, 0), zone)
        val collapse = ReminderScheduleLogic.collapseMissedSlots(now, emptySet())
        assertEquals("15:00", collapse.postSlotKey)
        assertEquals(setOf("09:00", "12:00", "15:00"), collapse.markSentKeys)
    }

    @Test
    fun collapseMissedSlots_respects_already_sent() {
        val now = ZonedDateTime.of(LocalDate.of(2026, 6, 1), LocalTime.of(13, 0), zone)
        val collapse = ReminderScheduleLogic.collapseMissedSlots(now, setOf("09:00"))
        assertEquals("12:00", collapse.postSlotKey)
        assertEquals(setOf("12:00"), collapse.markSentKeys)
    }

    @Test
    fun collapseMissedSlots_none_when_before_first_slot() {
        val now = ZonedDateTime.of(LocalDate.of(2026, 6, 1), LocalTime.of(8, 0), zone)
        val collapse = ReminderScheduleLogic.collapseMissedSlots(now, emptySet())
        assertNull(collapse.postSlotKey)
        assertTrue(collapse.markSentKeys.isEmpty())
    }

    @Test
    fun shouldPostAtAlarm_false_during_quiet_hours() {
        val quiet = ZonedDateTime.of(LocalDate.of(2026, 6, 1), LocalTime.of(22, 0), zone)
        assertFalse(ReminderScheduleLogic.shouldPostAtAlarm(quiet))
    }

    @Test
    fun shouldPostAtAlarm_true_at_daytime() {
        val day = ZonedDateTime.of(LocalDate.of(2026, 6, 1), LocalTime.of(12, 5), zone)
        assertTrue(ReminderScheduleLogic.shouldPostAtAlarm(day))
    }

    @Test
    fun late_drift_inside_quiet_hours_posts_nothing() {
        val drift = ZonedDateTime.of(LocalDate.of(2026, 6, 1), LocalTime.of(21, 15), zone)
        val collapse = ReminderScheduleLogic.collapseMissedSlots(drift, setOf("09:00", "12:00", "15:00"))
        assertEquals("18:00", collapse.postSlotKey)
        assertFalse(ReminderScheduleLogic.shouldPostAtAlarm(drift))
    }
}