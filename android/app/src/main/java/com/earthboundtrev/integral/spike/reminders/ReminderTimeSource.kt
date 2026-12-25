package com.earthboundtrev.integral.spike.reminders

import java.time.Clock
import java.time.ZoneId
import java.time.ZonedDateTime

/**
 * Wall-clock access for scheduling. Production uses [Clock.systemDefaultZone] on each call so
 * live time-zone changes apply without process restart. Tests may set [testClockOverride].
 */
internal object ReminderTimeSource {
    @Volatile
    var testClockOverride: Clock? = null

    fun clock(): Clock = testClockOverride ?: Clock.systemDefaultZone()

    fun zoneId(): ZoneId = clock().zone

    fun now(): ZonedDateTime = ZonedDateTime.now(clock())

    fun resetForTests() {
        testClockOverride = null
    }
}