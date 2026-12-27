package com.earthboundtrev.integral.spike

/**
 * Pending tab target from notification taps; applied once in [IntegralViewModel.openUnlocked].
 * Extracted for unit tests (#479).
 */
internal class IntegralOpenTabState {
    var pendingTab: IntegralViewModel.MainTab? = null
        private set

    /**
     * @return Tab to show immediately when already unlocked, or null when stored for after unlock.
     */
    fun onReminderTab(
        tab: IntegralViewModel.MainTab,
        isUnlockedMain: Boolean,
        importInProgress: Boolean,
    ): IntegralViewModel.MainTab? {
        if (isUnlockedMain && !importInProgress) {
            return tab
        }
        pendingTab = tab
        return null
    }

    fun consumePendingForUnlock(): IntegralViewModel.MainTab {
        val tab = pendingTab ?: IntegralViewModel.MainTab.Capture
        pendingTab = null
        return tab
    }
}