package com.earthboundtrev.integral.spike.reminders

import android.content.Context
import androidx.test.core.app.ApplicationProvider
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [33])
class ReminderPreferencesTest {
    private lateinit var context: Context

    @Before
    fun setUp() {
        context = ApplicationProvider.getApplicationContext()
        context.getSharedPreferences(ReminderConstants.PREFS_NAME, Context.MODE_PRIVATE)
            .edit()
            .clear()
            .commit()
    }

    @Test
    fun freshInstall_missingKey_defaultsOn() {
        assertTrue(ReminderPreferences.isRemindersEnabled(context))
    }

    @Test
    fun setRemindersEnabled_persists() {
        ReminderPreferences.setRemindersEnabled(context, false)
        assertFalse(ReminderPreferences.isRemindersEnabled(context))
        ReminderPreferences.setRemindersEnabled(context, true)
        assertTrue(ReminderPreferences.isRemindersEnabled(context))
    }

    @Test
    fun postNotificationPromptShown_persists() {
        assertFalse(ReminderPreferences.wasPostNotificationPromptShown(context))
        ReminderPreferences.markPostNotificationPromptShown(context)
        assertTrue(ReminderPreferences.wasPostNotificationPromptShown(context))
    }
}