package com.earthboundtrev.integral.spike.reminders

import android.os.Build

/**
 * Pure gating for the one-time POST_NOTIFICATIONS explainer (#482).
 */
object ReminderPermissionPromptLogic {
    const val MIN_SDK_FOR_RUNTIME_PROMPT = Build.VERSION_CODES.TIRAMISU

    fun shouldShowPostNotificationExplainer(
        sdkInt: Int,
        remindersEnabled: Boolean,
        promptAlreadyShown: Boolean,
        hasPostNotificationPermission: Boolean,
    ): Boolean {
        if (sdkInt < MIN_SDK_FOR_RUNTIME_PROMPT) return false
        if (!remindersEnabled) return false
        if (promptAlreadyShown) return false
        if (hasPostNotificationPermission) return false
        return true
    }
}