package com.earthboundtrev.integral.spike.storage

import android.content.Context
import androidx.test.core.app.ApplicationProvider
import com.earthboundtrev.integral.spike.reminders.LoggedTodayMarker
import com.earthboundtrev.integral.spike.reminders.ReminderConstants
import com.earthboundtrev.integral.spike.reminders.ReminderScheduler
import com.earthboundtrev.integral.spike.reminders.ReminderTestSupport
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import java.time.LocalDate
import java.time.LocalTime
import java.time.ZoneId

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [33])
class PhoneVaultStoreMarkerTest {
    @Before
    fun setUp() {
        ReminderTestSupport.clearReminderState()
        ReminderTestSupport.setFixedNow(LocalDate.of(2026, 6, 1), LocalTime.of(8, 0))
        LoggedTodayMarker.markLoggedToday(appContext(), ZoneId.of("UTC"))
    }

    @Test
    fun vaultClear_clearsLoggedTodayMarker() {
        val context = appContext()
        PhoneVaultStore(context).clear()
        assertFalse(LoggedTodayMarker.isLoggedToday(context, ZoneId.of("UTC")))
        val prefs = context.getSharedPreferences(ReminderConstants.PREFS_NAME, Context.MODE_PRIVATE)
        assertFalse(prefs.contains(ReminderConstants.KEY_LAST_LOGGED_LOCAL_DATE))
    }

    @Test
    fun vaultClear_stillSchedulesNextReminderSlot() {
        val context = appContext()
        ReminderScheduler.scheduleNextReminder(context)
        assertTrue(ReminderScheduler.hasPendingReminderAlarm(context))
        PhoneVaultStore(context).clear()
        ReminderScheduler.scheduleNextReminder(context)
        assertTrue(ReminderScheduler.hasPendingReminderAlarm(context))
    }

    private fun appContext(): Context = ApplicationProvider.getApplicationContext()
}