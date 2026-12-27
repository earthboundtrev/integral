package com.earthboundtrev.integral.spike.reminders

import android.content.Context
import androidx.test.core.app.ApplicationProvider
import com.earthboundtrev.integral.spike.local.PhoneLocalState
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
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
class LoggedTodayMarkerPrivacyTest {
    private lateinit var context: Context

    @Before
    fun setUp() {
        context = ApplicationProvider.getApplicationContext()
        ReminderTestSupport.clearReminderState(context)
        ReminderTestSupport.setFixedNow(LocalDate.of(2026, 6, 1), LocalTime.of(9, 0))
        LoggedTodayMarker.markLoggedToday(context, ReminderTestSupport.zoneId)
    }

    @Test
    fun syncFromVaultWithPersonalData_writesOnlyIsoDateToPrefs() {
        val state = PhoneLocalState.emptyNew()
        val secret = "SECRET-RATING-NOTES-480"
        state.saveDayRating("2026-06-01", "Body & Presence", 9, secret)
        LoggedTodayMarker.syncFromVaultState(context, state, ReminderTestSupport.zoneId)
        val blob = context.getSharedPreferences(ReminderConstants.PREFS_NAME, Context.MODE_PRIVATE).all
            .values
            .joinToString("|")
        assertFalse(blob.contains(secret))
        assertFalse(blob.contains("Body"))
    }

    @Test
    fun prefs_holdOnlyIsoDate_noPersonalFields() {
        val prefs = context.getSharedPreferences(ReminderConstants.PREFS_NAME, Context.MODE_PRIVATE)
        val stored = prefs.getString(ReminderConstants.KEY_LAST_LOGGED_LOCAL_DATE, null)
        assertEquals("2026-06-01", stored)
        val entries = prefs.all
        val forbiddenKeys = listOf(
            "rating",
            "category",
            "notes",
            "workout",
            "todo",
            "journal",
            "count",
            "timestamp",
        )
        for (key in entries.keys) {
            for (bad in forbiddenKeys) {
                assertFalse("Unexpected key fragment: $key", key.contains(bad, ignoreCase = true))
            }
            val value = entries[key].toString()
            assertFalse(value.contains("Body", ignoreCase = true))
            assertFalse(value.contains("/10"))
        }
    }
}