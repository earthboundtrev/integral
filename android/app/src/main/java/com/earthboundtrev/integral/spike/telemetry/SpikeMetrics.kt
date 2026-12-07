package com.earthboundtrev.integral.spike.telemetry

import android.content.Context
import android.os.SystemClock

/**
 * Local-only timing notes for ADR / Trevor hand-check (not sent anywhere).
 */
class SpikeMetrics(context: Context) {
    private val prefs = context.applicationContext.getSharedPreferences(PREFS, Context.MODE_PRIVATE)

    fun recordColdStartMs(ms: Long) {
        prefs.edit().putLong(KEY_COLD_START_MS, ms).apply()
    }

    fun recordUnlockMs(ms: Long) {
        prefs.edit().putLong(KEY_UNLOCK_MS, ms).apply()
    }

    fun recordUnlockToListMs(ms: Long) {
        prefs.edit().putLong(KEY_UNLOCK_TO_LIST_MS, ms).apply()
    }

    fun snapshot(): Map<String, Long> = mapOf(
        KEY_COLD_START_MS to prefs.getLong(KEY_COLD_START_MS, -1L),
        KEY_UNLOCK_MS to prefs.getLong(KEY_UNLOCK_MS, -1L),
        KEY_UNLOCK_TO_LIST_MS to prefs.getLong(KEY_UNLOCK_TO_LIST_MS, -1L),
    )

    companion object {
        private const val PREFS = "spike_metrics_local"
        const val KEY_COLD_START_MS = "cold_start_ms"
        const val KEY_UNLOCK_MS = "unlock_ms"
        const val KEY_UNLOCK_TO_LIST_MS = "unlock_to_list_ms"

        fun coldStartSince(elapsedRealtimeAtCreate: Long): Long =
            SystemClock.elapsedRealtime() - elapsedRealtimeAtCreate
    }
}