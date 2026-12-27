package com.earthboundtrev.integral.spike.reminders

import android.content.Context
import com.earthboundtrev.integral.spike.local.PhoneLocalState
import java.time.LocalDate
import java.time.ZoneId
import java.time.format.DateTimeParseException

/**
 * App-private marker for whether the user logged today (#480).
 * Single `YYYY-MM-DD` in reminder prefs — no vault read while locked.
 */
object LoggedTodayMarker {
    private val ISO_DATE = Regex("^\\d{4}-\\d{2}-\\d{2}$")

    fun markLoggedToday(
        context: Context,
        zoneId: ZoneId = ZoneId.systemDefault(),
    ) {
        val today = todayInZone(zoneId).toString()
        prefs(context).edit()
            .putString(ReminderConstants.KEY_LAST_LOGGED_LOCAL_DATE, today)
            .apply()
    }

    fun clear(context: Context) {
        prefs(context).edit()
            .remove(ReminderConstants.KEY_LAST_LOGGED_LOCAL_DATE)
            .apply()
    }

    /**
     * @return stored date when valid and not in the future; otherwise null (not logged).
     */
    fun readValidatedLocalDate(
        context: Context,
        zoneId: ZoneId = ZoneId.systemDefault(),
    ): LocalDate? {
        val raw = prefs(context).getString(ReminderConstants.KEY_LAST_LOGGED_LOCAL_DATE, null)
        return parseStrictLocalDate(raw, todayInZone(zoneId))
    }

    fun isLoggedToday(
        context: Context,
        zoneId: ZoneId = ZoneId.systemDefault(),
    ): Boolean {
        val today = todayInZone(zoneId)
        return readValidatedLocalDate(context, zoneId) == today
    }

    /** Align marker with vault after unlock or sync import; clear stale same-day marker when empty. */
    fun syncFromVaultState(
        context: Context,
        state: PhoneLocalState,
        zoneId: ZoneId = ZoneId.systemDefault(),
    ) {
        val today = todayInZone(zoneId).toString()
        if (state.hasLoggedOnLocalDate(today)) {
            markLoggedToday(context, zoneId)
        } else if (readValidatedLocalDate(context, zoneId)?.toString() == today) {
            clear(context)
        }
    }

    internal fun parseStrictLocalDate(
        raw: String?,
        today: LocalDate,
    ): LocalDate? {
        if (raw.isNullOrBlank() || !ISO_DATE.matches(raw)) {
            return null
        }
        val parsed = try {
            LocalDate.parse(raw)
        } catch (_: DateTimeParseException) {
            return null
        }
        if (parsed.isAfter(today)) {
            return null
        }
        return parsed
    }

    private fun todayInZone(zoneId: ZoneId): LocalDate =
        ReminderTimeSource.now().withZoneSameInstant(zoneId).toLocalDate()

    private fun prefs(context: Context) =
        context.applicationContext.getSharedPreferences(
            ReminderConstants.PREFS_NAME,
            Context.MODE_PRIVATE,
        )
}