package com.earthboundtrev.integral.spike.reminders

import android.os.Build
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class ReminderPermissionPromptLogicTest {
    private val api33 = Build.VERSION_CODES.TIRAMISU
    private val api30 = Build.VERSION_CODES.R

    @Test
    fun showsOnApi33_whenEnabled_andNotShown_andNoPermission() {
        assertTrue(
            ReminderPermissionPromptLogic.shouldShowPostNotificationExplainer(
                sdkInt = api33,
                remindersEnabled = true,
                promptAlreadyShown = false,
                hasPostNotificationPermission = false,
            ),
        )
    }

    @Test
    fun hiddenOnApiBelow33() {
        assertFalse(
            ReminderPermissionPromptLogic.shouldShowPostNotificationExplainer(
                sdkInt = api30,
                remindersEnabled = true,
                promptAlreadyShown = false,
                hasPostNotificationPermission = false,
            ),
        )
    }

    @Test
    fun hidden_whenRemindersDisabled() {
        assertFalse(
            ReminderPermissionPromptLogic.shouldShowPostNotificationExplainer(
                sdkInt = api33,
                remindersEnabled = false,
                promptAlreadyShown = false,
                hasPostNotificationPermission = false,
            ),
        )
    }

    @Test
    fun hidden_afterPromptShown_notNowOrDeny() {
        assertFalse(
            ReminderPermissionPromptLogic.shouldShowPostNotificationExplainer(
                sdkInt = api33,
                remindersEnabled = true,
                promptAlreadyShown = true,
                hasPostNotificationPermission = false,
            ),
        )
    }

    @Test
    fun hidden_whenPermissionAlreadyGranted() {
        assertFalse(
            ReminderPermissionPromptLogic.shouldShowPostNotificationExplainer(
                sdkInt = api33,
                remindersEnabled = true,
                promptAlreadyShown = false,
                hasPostNotificationPermission = true,
            ),
        )
    }
}