package com.earthboundtrev.integral.spike.reminders

import android.content.Intent
import android.net.Uri
import android.os.Bundle
import android.content.Context
import androidx.test.core.app.ApplicationProvider
import com.earthboundtrev.integral.spike.IntegralViewModel
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [33])
class ReminderTabNavigationTest {
    private val context: Context = ApplicationProvider.getApplicationContext()

    @Test
    fun parseOpenTab_acceptsWhitelistedTodayOnLauncherIntent() {
        val intent = ReminderTabNavigation.buildReminderContentIntent(context)
        assertEquals(IntegralViewModel.MainTab.Today, ReminderTabNavigation.parseOpenTab(intent))
    }

    @Test
    fun parseOpenTab_ignoresUnknownTabName() {
        val intent = ReminderTabNavigation.buildReminderContentIntent(context).apply {
            putExtra(ReminderTabNavigation.EXTRA_OPEN_TAB, "Evil")
        }
        assertNull(ReminderTabNavigation.parseOpenTab(intent))
    }

    @Test
    fun parseOpenTab_ignoresExtraOnSyncFileView() {
        val intent = Intent(Intent.ACTION_VIEW).apply {
            setDataAndType(
                Uri.parse("content://test/sync.integral-sync.enc"),
                "application/octet-stream",
            )
            putExtra(ReminderTabNavigation.EXTRA_OPEN_TAB, IntegralViewModel.MainTab.Today.name)
        }
        assertTrue(ReminderTabNavigation.isSyncFileViewIntent(intent))
        assertNull(ReminderTabNavigation.parseOpenTab(intent))
    }

    @Test
    fun shouldDeliverTabOnCreate_falseAfterRotation() {
        val intent = ReminderTabNavigation.buildReminderContentIntent(context)
        assertFalse(
            ReminderTabNavigation.shouldDeliverTabOnCreate(Bundle.EMPTY, intent),
        )
    }

    @Test
    fun shouldDeliverTabOnCreate_trueOnColdStart() {
        val intent = ReminderTabNavigation.buildReminderContentIntent(context)
        assertTrue(ReminderTabNavigation.shouldDeliverTabOnCreate(null, intent))
    }

    @Test
    fun reminderContentIntent_usesSingleTopAndTodayExtra() {
        val intent = ReminderTabNavigation.buildReminderContentIntent(context)
        assertTrue(intent.flags and Intent.FLAG_ACTIVITY_SINGLE_TOP != 0)
        assertEquals(IntegralViewModel.MainTab.Today.name, intent.getStringExtra(ReminderTabNavigation.EXTRA_OPEN_TAB))
    }

    @Test
    fun reminderContentPendingIntent_builds() {
        assertNotNull(ReminderTabNavigation.buildReminderContentPendingIntent(context))
    }
}