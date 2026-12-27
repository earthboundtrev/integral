package com.earthboundtrev.integral.spike

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class IntegralOpenTabStateTest {
  private val today = IntegralViewModel.MainTab.Today
  private val capture = IntegralViewModel.MainTab.Capture

  @Test
  fun coldStart_storesPendingUntilUnlock() {
    val state = IntegralOpenTabState()
    assertNull(state.onReminderTab(today, isUnlockedMain = false, importInProgress = false))
    assertEquals(today, state.pendingTab)
    assertEquals(today, state.consumePendingForUnlock())
    assertNull(state.pendingTab)
  }

  @Test
  fun wrongPassphrase_pendingSurvivesUntilConsumed() {
    val state = IntegralOpenTabState()
    state.onReminderTab(today, isUnlockedMain = false, importInProgress = false)
    assertEquals(today, state.pendingTab)
    assertEquals(today, state.pendingTab)
    assertEquals(today, state.consumePendingForUnlock())
  }

  @Test
  fun foregroundUnlocked_appliesImmediatelyWithoutPending() {
    val state = IntegralOpenTabState()
    assertEquals(today, state.onReminderTab(today, isUnlockedMain = true, importInProgress = false))
    assertNull(state.pendingTab)
    assertEquals(capture, state.consumePendingForUnlock())
  }

  @Test
  fun afterConsumed_relockUnlock_defaultsCapture() {
    val state = IntegralOpenTabState()
    state.onReminderTab(today, isUnlockedMain = false, importInProgress = false)
    state.consumePendingForUnlock()
    assertEquals(capture, state.consumePendingForUnlock())
  }

  @Test
  fun rotationStyle_secondUnlockDoesNotReplayTab() {
    val state = IntegralOpenTabState()
    state.onReminderTab(today, isUnlockedMain = false, importInProgress = false)
    assertEquals(today, state.consumePendingForUnlock())
    assertEquals(capture, state.consumePendingForUnlock())
  }

  @Test
  fun importInProgress_storesPendingNotImmediate() {
    val state = IntegralOpenTabState()
    assertNull(state.onReminderTab(today, isUnlockedMain = true, importInProgress = true))
    assertEquals(today, state.pendingTab)
  }
}