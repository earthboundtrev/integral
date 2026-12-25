package com.earthboundtrev.integral.spike.reminders

import android.app.AlarmManager
import android.content.Context
import android.content.Intent
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import java.time.LocalDate
import java.time.LocalTime

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [33])
class ReminderReceiverSchedulerTest {
    private lateinit var context: Context
    private val date = LocalDate.of(2026, 6, 1)

    @Before
    fun setUp() {
        ReminderTestSupport.resetAll()
        context = ReminderTestSupport.appContext()
        ReminderTestSupport.enableNotifications(context)
        ReminderNotifier.ensureChannel(context)
    }

    @After
    fun tearDown() {
        ReminderTestSupport.resetAll()
    }

    @Test
    fun reschedule_at1210_afterMissedNoon_postsOne_andSchedules1500() {
        ReminderTestSupport.setFixedNow(date, LocalTime.of(12, 10))
        ReminderRescheduleReceiver().onReceive(context, Intent(Intent.ACTION_BOOT_COMPLETED))

        assertEquals(1, ReminderTestSupport.notificationCount(context))
        val next = ReminderTestSupport.scheduledInstant(context)
        assertNotNull(next)
        assertEquals(LocalTime.of(15, 0), next!!.toLocalTime())
        assertEquals(date, next.toLocalDate())
    }

    @Test
    fun alarmReceiver_at1210_sameAsReschedule_postsOne_andSchedules1500() {
        ReminderTestSupport.setFixedNow(date, LocalTime.of(12, 10))
        ReminderAlarmReceiver().onReceive(context, Intent(ReminderConstants.ACTION_ALARM))

        assertEquals(1, ReminderTestSupport.notificationCount(context))
        val next = ReminderTestSupport.scheduledInstant(context)
        assertNotNull(next)
        assertEquals(LocalTime.of(15, 0), next!!.toLocalTime())
    }

    @Test
    fun reschedule_at2200_quietHours_postsNone_andSchedulesNext0900() {
        ReminderTestSupport.setFixedNow(date, LocalTime.of(22, 0))
        ReminderRescheduleReceiver().onReceive(context, Intent(Intent.ACTION_TIMEZONE_CHANGED))

        assertEquals(0, ReminderTestSupport.notificationCount(context))
        val next = ReminderTestSupport.scheduledInstant(context)
        assertNotNull(next)
        assertEquals(LocalTime.of(9, 0), next!!.toLocalTime())
        assertEquals(date.plusDays(1), next.toLocalDate())
    }

    @Test
    fun ensureReminderScheduled_firstLaunch_doesNotPostWakeUp_atMissedSlot() {
        ReminderTestSupport.setFixedNow(date, LocalTime.of(12, 10))
        ReminderScheduler.ensureReminderScheduled(context)
        assertEquals(0, ReminderTestSupport.notificationCount(context))
        val next = ReminderTestSupport.scheduledInstant(context)
        assertNotNull(next)
        assertEquals(LocalTime.of(15, 0), next!!.toLocalTime())
    }

    @Test
    fun ensureReminderScheduled_twice_doesNotClobberPendingAlarm() {
        ReminderTestSupport.setFixedNow(date, LocalTime.of(8, 0))
        ReminderScheduler.ensureReminderScheduled(context)
        assertTrue(ReminderScheduler.hasPendingReminderAlarm(context))
        val firstTrigger = ReminderTestSupport.nextScheduledTriggerAt(context)
        assertNotNull(firstTrigger)

        ReminderScheduler.ensureReminderScheduled(context)
        val secondTrigger = ReminderTestSupport.nextScheduledTriggerAt(context)
        assertEquals(firstTrigger, secondTrigger)
    }

    @Test
    fun ensureReminderScheduled_whenDisabled_cancelsAlarms() {
        ReminderTestSupport.setFixedNow(date, LocalTime.of(8, 0))
        ReminderScheduler.scheduleNextReminder(context)
        assertTrue(ReminderScheduler.hasPendingReminderAlarm(context))

        ReminderPreferences.setRemindersEnabled(context, false)
        ReminderScheduler.ensureReminderScheduled(context)
        assertFalse(ReminderScheduler.hasPendingReminderAlarm(context))
    }
}