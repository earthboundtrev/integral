package com.earthboundtrev.integral.spike.reminders

import android.app.NotificationManager
import android.content.Context
import android.os.Build
import android.provider.Settings
import androidx.test.core.app.ApplicationProvider
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.Shadows
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [33])
class ReminderNotificationSettingsTest {
    private lateinit var context: Context

    @Before
    fun setUp() {
        context = ApplicationProvider.getApplicationContext()
        ReminderTestSupport.resetAll()
        ReminderNotifier.ensureChannel(context)
    }

    @Test
    fun banner_hidden_whenRemindersOff() {
        ReminderPreferences.setRemindersEnabled(context, false)
        assertFalse(
            ReminderNotificationSettings.shouldShowNotificationsOffBanner(
                remindersEnabled = false,
                appNotificationsEnabled = false,
                reminderChannelMuted = true,
            ),
        )
    }

    @Test
    fun banner_shown_whenAppNotificationsDisabled() {
        assertTrue(
            ReminderNotificationSettings.shouldShowNotificationsOffBanner(
                remindersEnabled = true,
                appNotificationsEnabled = false,
                reminderChannelMuted = false,
            ),
        )
    }

    @Test
    fun banner_shown_whenChannelMuted_only() {
        setChannelImportance(NotificationManager.IMPORTANCE_NONE)
        assertTrue(
            ReminderNotificationSettings.shouldShowNotificationsOffBanner(
                remindersEnabled = true,
                appNotificationsEnabled = true,
                reminderChannelMuted = true,
            ),
        )
    }

    @Test
    fun intentTarget_channel_whenOnlyChannelMuted() {
        assertEquals(
            ReminderNotificationSettings.SettingsIntentTarget.ReminderChannel,
            ReminderNotificationSettings.settingsIntentTarget(
                appNotificationsEnabled = true,
                reminderChannelMuted = true,
            ),
        )
    }

    @Test
    fun intentTarget_app_whenNotificationsDisabled() {
        assertEquals(
            ReminderNotificationSettings.SettingsIntentTarget.AppNotifications,
            ReminderNotificationSettings.settingsIntentTarget(
                appNotificationsEnabled = false,
                reminderChannelMuted = true,
            ),
        )
    }

    @Test
    fun buildIntent_usesChannelAction_whenOnlyChannelMuted() {
        ReminderTestSupport.enableNotifications(context)
        setChannelImportance(NotificationManager.IMPORTANCE_NONE)
        val intent = ReminderNotificationSettings.buildNotificationSettingsIntent(context)
        assertEquals(Settings.ACTION_CHANNEL_NOTIFICATION_SETTINGS, intent.action)
        assertEquals(context.packageName, intent.getStringExtra(Settings.EXTRA_APP_PACKAGE))
        assertEquals(ReminderConstants.CHANNEL_ID, intent.getStringExtra(Settings.EXTRA_CHANNEL_ID))
    }

    @Test
    fun buildIntent_usesAppAction_whenAppNotificationsOff() {
        val nm = context.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        Shadows.shadowOf(nm).setNotificationsEnabled(false)
        val intent = ReminderNotificationSettings.buildNotificationSettingsIntent(context)
        assertEquals(Settings.ACTION_APP_NOTIFICATION_SETTINGS, intent.action)
        assertEquals(context.packageName, intent.getStringExtra(Settings.EXTRA_APP_PACKAGE))
    }

    private fun setChannelImportance(importance: Int) {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) return
        val manager = context.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        val channel = manager.getNotificationChannel(ReminderConstants.CHANNEL_ID)
            ?: error("channel missing")
        channel.importance = importance
        manager.createNotificationChannel(channel)
    }
}