"""User-facing copy for desktop kept-both review (#390). No Tk imports."""

from __future__ import annotations

REVIEW_PANE_TITLE = "Same entry changed on both devices"
REVIEW_PANE_SUBTITLE = (
    "Nothing was lost. Integral kept both. Choose what you want to end up with."
)
SIDE_COMPUTER_PREFIX = "On this computer"
SIDE_PHONE_PREFIX = "On your phone"
EDITED_DURING_SYNC = "edited during sync"

KEEP_BOTH_LABEL = "Keep both"
KEEP_COMPUTER_LABEL = "Keep computer version"
KEEP_PHONE_LABEL = "Keep phone version"
EDIT_BY_HAND_LABEL = "Edit by hand"
DECIDE_LATER_LABEL = "Decide later"
BACK_TO_COMPARE_LABEL = "Back to comparison"
BACK_TO_SYNC_LABEL = "Back to Sync"

CONFIRM_KEEP_ONE_TITLE = "Keep one version?"
CONFIRM_KEEP_BOTH_INSTEAD_LABEL = "Keep both instead"
CONFIRM_REMOVE_COMPUTER_BODY = (
    "This will keep only the phone version in your journal. "
    "The computer version will be removed from this entry."
)
CONFIRM_REMOVE_PHONE_BODY = (
    "This will keep only the computer version in your journal. "
    "The phone version will be removed from this entry."
)
BACKUP_STILL_AVAILABLE = " The removed version is still in your backup."

RATING_PICKER_LABEL = "Rating to use (one number only):"

SOURCE_LINE_COMPUTER = "from computer"
SOURCE_LINE_PHONE = "from phone"


def needs_review_banner_text(count: int) -> str:
    n = max(0, int(count))
    if n <= 0:
        return ""
    if n == 1:
        return (
            "1 item needs a look. You changed the same entry on both devices. "
            "Nothing was lost — both versions were kept."
        )
    return (
        f"{n} items need a look. You changed the same entry on both devices. "
        "Nothing was lost — both versions were kept."
    )


def kept_both_success_message(*, rating: int) -> str:
    return (
        "Kept both. The two notes are now one entry (computer first, then phone). "
        f"Rating: {rating}."
    )


def kept_one_success_message(*, side: str) -> str:
    if side == "phone":
        return "Kept the phone version."
    return "Kept the computer version."


def format_rating_choice_line(*, computer: int, phone: int, default_label: str) -> str:
    return f"{computer} computer / {phone} phone, {default_label}"