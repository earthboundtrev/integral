package com.earthboundtrev.integral.spike.reminders

import android.content.Context
import android.content.SharedPreferences
import java.time.LocalDate
import java.time.ZoneId

/** Per-day sent-slot tracking for anti-burst behavior. */
internal class ReminderDayState(
    private val prefs: SharedPreferences,
    private val zoneId: ZoneId,
) {
    fun today(): LocalDate = LocalDate.now(zoneId)

    fun sentSlotsForToday(): Set<String> {
        val dateKey = prefs.getString(ReminderConstants.KEY_STATE_DATE, null)
        val today = today().toString()
        if (dateKey != today) {
            return emptySet()
        }
        return prefs.getStringSet(ReminderConstants.KEY_SENT_SLOTS, emptySet())?.toSet() ?: emptySet()
    }

    fun markSlotsSent(slotKeys: Collection<String>) {
        if (slotKeys.isEmpty()) return
        val today = today().toString()
        val merged = sentSlotsForToday().toMutableSet()
        merged.addAll(slotKeys)
        prefs.edit()
            .putString(ReminderConstants.KEY_STATE_DATE, today)
            .putStringSet(ReminderConstants.KEY_SENT_SLOTS, merged)
            .apply()
    }

    companion object {
        fun from(context: Context, zoneId: ZoneId = ZoneId.systemDefault()): ReminderDayState {
            val prefs = context.applicationContext.getSharedPreferences(
                ReminderConstants.PREFS_NAME,
                Context.MODE_PRIVATE,
            )
            return ReminderDayState(prefs, zoneId)
        }
    }
}