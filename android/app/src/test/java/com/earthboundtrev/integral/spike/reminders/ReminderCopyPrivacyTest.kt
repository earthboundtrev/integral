package com.earthboundtrev.integral.spike.reminders

import android.content.Context
import androidx.test.core.app.ApplicationProvider
import com.earthboundtrev.integral.spike.R
import org.junit.Assert.assertFalse
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

/**
 * Notification copy must stay generic — no life-area names or logging fields.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [33])
class ReminderCopyPrivacyTest {
    private val forbidden = listOf(
        "Money/Freedom",
        "Body & Presence",
        "Burnout Prevention",
        "Creative/Mental",
        "Family/Logistics",
        "Search Practice",
        "Spiritual Development",
        "Emotional Wellbeing",
        "workout",
        "todo",
        "journal",
        "vault",
        "passphrase",
        "medication",
        "weight",
        "mood",
        "7/10",
        "reps",
    )

    @Test
    fun reminderBodies_fromResources_contain_no_personal_data_tokens() {
        val context: Context = ApplicationProvider.getApplicationContext()
        val bodies = context.resources.getStringArray(R.array.reminder_message_bodies)
        val title = context.getString(R.string.reminder_notification_title)
        val all = bodies.toList() + title
        for (text in all) {
            val lower = text.lowercase()
            for (token in forbidden) {
                assertFalse(
                    "Unexpected token \"$token\" in reminder copy: $text",
                    lower.contains(token.lowercase()),
                )
            }
        }
    }
}