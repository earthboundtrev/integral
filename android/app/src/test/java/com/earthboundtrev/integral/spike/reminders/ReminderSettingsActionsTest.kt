package com.earthboundtrev.integral.spike.reminders

import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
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
class ReminderSettingsActionsTest {
    private val context = ReminderTestSupport.appContext()

    @Before
    fun setUp() {
        ReminderTestSupport.resetAll()
        ReminderTestSupport.enableNotifications(context)
        ReminderTestSupport.setFixedNow(LocalDate.of(2026, 6, 1), LocalTime.of(8, 0))
        ReminderNotifier.ensureChannel(context)
    }

    @After
    fun tearDown() {
        ReminderTestSupport.resetAll()
    }

    @Test
    fun defaultOn_beforeUserTouchesSwitch() {
        assertTrue(ReminderPreferences.isRemindersEnabled(context))
    }

    @Test
    fun toggleOff_cancelsAlarm_persistsDisabled() {
        ReminderScheduler.scheduleNextReminder(context)
        assertNotNull(ReminderTestSupport.nextScheduledTriggerAt(context))

        ReminderSettingsActions.setRemindersEnabled(context, false)

        assertFalse(ReminderPreferences.isRemindersEnabled(context))
        assertNull(ReminderTestSupport.nextScheduledTriggerAt(context))
    }

    @Test
    fun toggleOn_schedulesAlarm_persistsEnabled() {
        ReminderSettingsActions.setRemindersEnabled(context, false)
        ReminderSettingsActions.setRemindersEnabled(context, true)

        assertTrue(ReminderPreferences.isRemindersEnabled(context))
        assertNotNull(ReminderTestSupport.nextScheduledTriggerAt(context))
    }

    @Test
    fun toggleOff_clearsActiveNotification() {
        ReminderPreferences.setRemindersEnabled(context, true)
        ReminderNotifier.postReminder(context, 0)
        assertTrue(ReminderTestSupport.notificationCount(context) > 0)

        ReminderSettingsActions.setRemindersEnabled(context, false)
        assertEquals(0, ReminderTestSupport.notificationCount(context))
    }
}