package com.earthboundtrev.integral.spike.reminders

import android.content.Context
import androidx.test.core.app.ApplicationProvider
import com.earthboundtrev.integral.spike.local.PhoneLocalState
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import java.time.LocalDate
import java.time.ZoneId

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [33])
class LoggedTodayMarkerTest {
    private lateinit var context: Context
    private val zone = ReminderTestSupport.zoneId
    private val today = LocalDate.of(2026, 6, 15)

    @Before
    fun setUp() {
        context = ApplicationProvider.getApplicationContext()
        ReminderTestSupport.clearReminderState(context)
        ReminderTestSupport.setFixedNow(today, java.time.LocalTime.of(10, 0))
    }

    @Test
    fun isLoggedToday_false_whenMarkerMissing() {
        assertFalse(LoggedTodayMarker.isLoggedToday(context, zone))
    }

    @Test
    fun isLoggedToday_true_afterMark() {
        LoggedTodayMarker.markLoggedToday(context, zone)
        assertTrue(LoggedTodayMarker.isLoggedToday(context, zone))
    }

    @Test
    fun isLoggedToday_false_whenMarkerYesterday() {
        prefs().edit().putString(ReminderConstants.KEY_LAST_LOGGED_LOCAL_DATE, "2026-06-14").commit()
        assertFalse(LoggedTodayMarker.isLoggedToday(context, zone))
    }

    @Test
    fun invalidMarker_treatedAsNotLogged() {
        prefs().edit().putString(ReminderConstants.KEY_LAST_LOGGED_LOCAL_DATE, "not-a-date").commit()
        assertNull(LoggedTodayMarker.readValidatedLocalDate(context, zone))
        assertFalse(LoggedTodayMarker.isLoggedToday(context, zone))
    }

    @Test
    fun futureMarker_treatedAsNotLogged() {
        prefs().edit().putString(ReminderConstants.KEY_LAST_LOGGED_LOCAL_DATE, "2026-06-16").commit()
        assertNull(LoggedTodayMarker.readValidatedLocalDate(context, zone))
        assertFalse(LoggedTodayMarker.isLoggedToday(context, zone))
    }

    @Test
    fun syncFromVaultState_setsMarkerWhenTodayHasRating() {
        val state = PhoneLocalState.emptyNew()
        state.saveDayRating(today.toString(), "Body & Presence", 7, "note")
        LoggedTodayMarker.syncFromVaultState(context, state, zone)
        assertTrue(LoggedTodayMarker.isLoggedToday(context, zone))
    }

    @Test
    fun syncFromVaultState_clearsStaleTodayMarkerWhenVaultEmpty() {
        LoggedTodayMarker.markLoggedToday(context, zone)
        LoggedTodayMarker.syncFromVaultState(context, PhoneLocalState.emptyNew(), zone)
        assertFalse(LoggedTodayMarker.isLoggedToday(context, zone))
    }

    @Test
    fun clear_removesMarker() {
        LoggedTodayMarker.markLoggedToday(context, zone)
        LoggedTodayMarker.clear(context)
        assertFalse(LoggedTodayMarker.isLoggedToday(context, zone))
    }

  private fun prefs() =
        context.applicationContext.getSharedPreferences(
            ReminderConstants.PREFS_NAME,
            Context.MODE_PRIVATE,
        )
}