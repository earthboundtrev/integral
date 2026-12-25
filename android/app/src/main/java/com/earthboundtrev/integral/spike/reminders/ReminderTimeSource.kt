package com.earthboundtrev.integral.spike.reminders

import java.time.Clock
import java.time.ZoneId
import java.time.ZonedDateTime

/** Wall-clock access for scheduling (overridable in unit tests). */
internal object ReminderTimeSource {
    var zoneId: ZoneId = ZoneId.systemDefault()
    var clock: Clock = Clock.system(zoneId)

    fun now(): ZonedDateTime = ZonedDateTime.now(clock)

    fun resetForTests() {
        zoneId = ZoneId.systemDefault()
        clock = Clock.system(zoneId)
    }
}