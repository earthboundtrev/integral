package com.earthboundtrev.integral.spike.reminders

import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test
import java.time.ZoneId
import java.util.TimeZone

class ReminderTimeSourceTest {
    @After
    fun tearDown() {
        ReminderTimeSource.resetForTests()
    }

    @Test
    fun now_usesLiveSystemDefaultZone_whenNoTestOverride() {
        ReminderTimeSource.resetForTests()
        assertNull(ReminderTimeSource.testClockOverride)
        val original = TimeZone.getDefault()
        try {
            TimeZone.setDefault(TimeZone.getTimeZone("America/Los_Angeles"))
            assertEquals(ZoneId.of("America/Los_Angeles"), ReminderTimeSource.now().zone)

            TimeZone.setDefault(TimeZone.getTimeZone("Asia/Tokyo"))
            assertEquals(ZoneId.of("Asia/Tokyo"), ReminderTimeSource.now().zone)
        } finally {
            TimeZone.setDefault(original)
        }
    }

    @Test
    fun slotComputation_followsTimeZoneChange_withoutProcessRestart() {
        ReminderTimeSource.resetForTests()
        val date = java.time.LocalDate.of(2026, 6, 1)
        val original = TimeZone.getDefault()
        try {
            TimeZone.setDefault(TimeZone.getTimeZone("America/Los_Angeles"))
            val la = ReminderTimeSource.now().zone
            val laNext = ReminderScheduleLogic.nextAlarmAfter(
                java.time.ZonedDateTime.of(date, java.time.LocalTime.of(8, 0), la),
            )
            assertEquals(java.time.LocalTime.of(9, 0), laNext.toLocalTime())

            TimeZone.setDefault(TimeZone.getTimeZone("Asia/Tokyo"))
            val tokyo = ReminderTimeSource.now().zone
            val tokyoNext = ReminderScheduleLogic.nextAlarmAfter(
                java.time.ZonedDateTime.of(date, java.time.LocalTime.of(8, 0), tokyo),
            )
            assertEquals(java.time.LocalTime.of(9, 0), tokyoNext.toLocalTime())
            assertEquals(ZoneId.of("Asia/Tokyo"), tokyoNext.zone)
        } finally {
            TimeZone.setDefault(original)
        }
    }
}