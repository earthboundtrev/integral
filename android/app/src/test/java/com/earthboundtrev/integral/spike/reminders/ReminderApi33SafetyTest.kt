package com.earthboundtrev.integral.spike.reminders

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class ReminderApi33SafetyTest {
    @Test
    fun notificationPostPermitted_false_when_notificationsDisabled() {
        assertFalse(
            ReminderNotifier.notificationPostPermitted(
                remindersEnabled = true,
                areNotificationsEnabled = false,
            ),
        )
    }

    @Test
    fun notificationPostPermitted_false_when_remindersDisabled() {
        assertFalse(
            ReminderNotifier.notificationPostPermitted(
                remindersEnabled = false,
                areNotificationsEnabled = true,
            ),
        )
    }

    @Test
    fun notificationPostPermitted_true_when_bothEnabled() {
        assertTrue(
            ReminderNotifier.notificationPostPermitted(
                remindersEnabled = true,
                areNotificationsEnabled = true,
            ),
        )
    }
}