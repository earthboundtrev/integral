package com.earthboundtrev.integral.spike.reminders

import org.junit.Assert.assertFalse
import org.junit.Test

/**
 * Notification copy must stay generic — no life-area names or logging fields.
 */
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

    private val bodies = listOf(
        "Integral is here when you want it — one quick rating is enough.",
        "No pressure to fill every domain. A single honest check-in counts.",
        "Whenever you're ready: open Integral and capture whatever matters today.",
        "Light days are valid. Log one thing — or skip — without guilt.",
    )

    @Test
    fun reminderBodies_contain_no_personal_data_tokens() {
        val title = "Integral"
        val all = bodies + title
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