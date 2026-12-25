package com.earthboundtrev.integral.spike.reminders

import android.content.Context
import androidx.test.core.app.ApplicationProvider
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import java.time.ZoneId

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [33])
class ReminderDayStateTest {
    private lateinit var context: Context
    private val zone = ZoneId.of("UTC")

    @Before
    fun setUp() {
        context = ApplicationProvider.getApplicationContext()
        context.getSharedPreferences(ReminderConstants.PREFS_NAME, Context.MODE_PRIVATE)
            .edit()
            .clear()
            .commit()
    }

    @Test
    fun markSlotsSent_tracks_anti_burst_state_per_day() {
        val state = ReminderDayState.from(context, zone)
        assertTrue(state.sentSlotsForToday().isEmpty())
        state.markSlotsSent(listOf("09:00", "12:00"))
        assertEquals(setOf("09:00", "12:00"), state.sentSlotsForToday())
    }
}