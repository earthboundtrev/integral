package com.earthboundtrev.integral.spike.reminders

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class ReminderRescheduleActionsTest {
    @Test
    fun systemRescheduleActions_include_reboot_update_and_time_events() {
        val actions = ReminderConstants.SYSTEM_RESCHEDULE_ACTIONS
        assertTrue("android.intent.action.BOOT_COMPLETED" in actions)
        assertTrue("android.intent.action.LOCKED_BOOT_COMPLETED" in actions)
        assertTrue("android.intent.action.MY_PACKAGE_REPLACED" in actions)
        assertTrue("android.intent.action.TIME_SET" in actions)
        assertTrue("android.intent.action.TIMEZONE_CHANGED" in actions)
    }

    @Test
    fun unknown_action_not_allowlisted() {
        assertFalse("com.example.FAKE" in ReminderConstants.SYSTEM_RESCHEDULE_ACTIONS)
    }
}