package com.earthboundtrev.integral.spike.reminders

import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.os.Bundle
import com.earthboundtrev.integral.spike.IntegralViewModel
import com.earthboundtrev.integral.spike.MainActivity

/**
 * Deep-link from logging-reminder notifications into a whitelisted main tab after unlock (#479).
 * Isolated from sync-file [Intent.ACTION_VIEW] handling on [MainActivity].
 */
object ReminderTabNavigation {
    const val EXTRA_OPEN_TAB = "com.earthboundtrev.integral.spike.extra.OPEN_TAB"
    private const val REMINDER_CONTENT_REQUEST_CODE = 47901

    private val ALLOWED_TAB_NAMES: Set<String> =
        IntegralViewModel.MainTab.entries.map { it.name }.toSet()

    fun reminderLoggingTab(): IntegralViewModel.MainTab = IntegralViewModel.MainTab.Today

    /** True when this intent is a sync bundle open, not a launcher/reminder navigation. */
    fun isSyncFileViewIntent(intent: Intent?): Boolean {
        if (intent?.action != Intent.ACTION_VIEW) return false
        if (intent.data != null) return true
        return intent.type == "application/octet-stream"
    }

    /**
     * Parse a whitelisted tab from a reminder/launcher intent.
     * Returns null for sync [ACTION_VIEW] intents, unknown names, or missing extra.
     */
    fun parseOpenTab(intent: Intent?): IntegralViewModel.MainTab? {
        if (intent == null || isSyncFileViewIntent(intent)) return null
        val raw = intent.getStringExtra(EXTRA_OPEN_TAB) ?: return null
        if (raw !in ALLOWED_TAB_NAMES) return null
        return IntegralViewModel.MainTab.valueOf(raw)
    }

    /**
     * On [android.app.Activity.onCreate], deliver tab navigation only on a fresh start — not after rotation.
     */
    fun shouldDeliverTabOnCreate(savedInstanceState: Bundle?, intent: Intent?): Boolean {
        if (savedInstanceState != null) return false
        return parseOpenTab(intent) != null
    }

    fun buildReminderContentIntent(context: Context): Intent =
        Intent(context, MainActivity::class.java).apply {
            action = Intent.ACTION_MAIN
            addCategory(Intent.CATEGORY_LAUNCHER)
            flags = Intent.FLAG_ACTIVITY_SINGLE_TOP
            putExtra(EXTRA_OPEN_TAB, reminderLoggingTab().name)
        }

    fun buildReminderContentPendingIntent(context: Context): PendingIntent =
        PendingIntent.getActivity(
            context,
            REMINDER_CONTENT_REQUEST_CODE,
            buildReminderContentIntent(context),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
        )
}