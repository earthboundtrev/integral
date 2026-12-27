package com.earthboundtrev.integral.spike.reminders

import android.content.Intent
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import java.time.LocalDate
import java.time.LocalTime

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [33])
class ReminderLoggedTodaySkipTest {
    private val context get() = ReminderTestSupport.appContext()
    private val date = LocalDate.of(2026, 6, 1)

    @Before
    fun setUp() {
        ReminderTestSupport.resetAll()
        ReminderTestSupport.enableNotifications(context)
        ReminderNotifier.ensureChannel(context)
    }

    @After
    fun tearDown() {
        ReminderTestSupport.resetAll()
    }

    @Test
    fun alarmReceiver_whenLoggedToday_postsNone_butSchedulesNextSlot() {
        ReminderTestSupport.setFixedNow(date, LocalTime.of(12, 10))
        LoggedTodayMarker.markLoggedToday(context, ReminderTestSupport.zoneId)

        ReminderAlarmReceiver().onReceive(context, Intent(ReminderConstants.ACTION_ALARM))

        assertEquals(0, ReminderTestSupport.notificationCount(context))
        val next = ReminderTestSupport.scheduledInstant(context)
        assertNotNull(next)
        assertEquals(LocalTime.of(15, 0), next!!.toLocalTime())
    }

    @Test
    fun rebootReschedule_whenLoggedToday_postsNone_andStillSchedulesTomorrow() {
        ReminderTestSupport.setFixedNow(date, LocalTime.of(22, 0))
        LoggedTodayMarker.markLoggedToday(context, ReminderTestSupport.zoneId)

        ReminderRescheduleReceiver().onReceive(context, Intent(Intent.ACTION_BOOT_COMPLETED))

        assertEquals(0, ReminderTestSupport.notificationCount(context))
        val next = ReminderTestSupport.scheduledInstant(context)
        assertNotNull(next)
        assertEquals(LocalTime.of(9, 0), next!!.toLocalTime())
        assertEquals(date.plusDays(1), next.toLocalDate())
    }

    @Test
    fun wakeUp_withoutMarker_postsAsBefore() {
        ReminderTestSupport.setFixedNow(date, LocalTime.of(12, 10))
        val posted = ReminderWakeUp.processDueReminderWakeUp(context)
        assertEquals(true, posted)
        assertEquals(1, ReminderTestSupport.notificationCount(context))
    }

    @Test
    fun markLoggedToday_clearsActiveReminderFromTray() {
        ReminderTestSupport.setFixedNow(date, LocalTime.of(12, 10))
        ReminderWakeUp.processDueReminderWakeUp(context)
        assertEquals(1, ReminderTestSupport.notificationCount(context))

        LoggedTodayMarker.markLoggedToday(context, ReminderTestSupport.zoneId)
        ReminderNotifier.cancelActiveReminder(context)

        assertEquals(0, ReminderTestSupport.notificationCount(context))
    }
}