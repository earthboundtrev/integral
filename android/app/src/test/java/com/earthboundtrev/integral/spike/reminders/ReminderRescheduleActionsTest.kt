package com.earthboundtrev.integral.spike.reminders

import android.content.Intent
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class ReminderRescheduleActionsTest {
    @Test
    fun systemRescheduleActions_include_reboot_update_and_time_events() {
        val actions = ReminderConstants.SYSTEM_RESCHEDULE_ACTIONS
        assertTrue(Intent.ACTION_BOOT_COMPLETED in actions)
        assertTrue(Intent.ACTION_LOCKED_BOOT_COMPLETED in actions)
        assertTrue(Intent.ACTION_MY_PACKAGE_REPLACED in actions)
        assertTrue(Intent.ACTION_TIME_CHANGED in actions)
        assertTrue(Intent.ACTION_TIMEZONE_CHANGED in actions)
    }

    @Test
    fun unknown_action_not_allowlisted() {
        assertFalse("com.example.FAKE" in ReminderConstants.SYSTEM_RESCHEDULE_ACTIONS)
    }
}