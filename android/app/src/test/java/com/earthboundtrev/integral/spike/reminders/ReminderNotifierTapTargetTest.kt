package com.earthboundtrev.integral.spike.reminders

import android.app.NotificationManager
import android.content.Context
import androidx.test.core.app.ApplicationProvider
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.Shadows
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [33])
class ReminderNotifierTapTargetTest {
  @Before
  fun setUp() {
    ReminderTestSupport.resetAll()
    ReminderTestSupport.enableNotifications()
    ReminderPreferences.setRemindersEnabled(ReminderTestSupport.appContext(), true)
  }

  @Test
  fun postReminder_attachesContentIntent() {
    val context: Context = ApplicationProvider.getApplicationContext()
    assertTrue(ReminderNotifier.postReminder(context, 0))
    val nm = context.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
    val shadow = Shadows.shadowOf(nm)
    assertEquals(1, shadow.size())
    val notification = shadow.allNotifications.first()
    assertNotNull(notification.contentIntent)
  }
}