"""User-facing copy for desktop kept-both review (#390). No Tk imports."""

from __future__ import annotations

REVIEW_CONTEXT_STALE_OLDER = "stale_older_bundle"

REVIEW_PANE_TITLE = "Same entry changed on both devices"
REVIEW_PANE_SUBTITLE = (
    "Nothing was lost. Integral kept both. Choose what you want to end up with."
)
REVIEW_PANE_TITLE_STALE_OLDER = "Older sync file from this device"
REVIEW_PANE_SUBTITLE_STALE_OLDER = (
    "This sync file is older than one you already applied from the same device. "
    "Nothing was lost — both versions were kept. Choose what you want to end up with."
)
SIDE_COMPUTER_PREFIX = "On this computer"
SIDE_PHONE_PREFIX = "On your phone"
SIDE_PAIRED_DEVICE_PREFIX = "On paired device"
SIDE_OLDER_SYNC_FILE_PREFIX = "From older sync file"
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
SOURCE_LINE_SYNC_FILE = "from sync file"


def item_is_stale_older_review(item: dict[str, object] | None) -> bool:
    if not isinstance(item, dict):
        return False
    return str(item.get("review_context") or "") == REVIEW_CONTEXT_STALE_OLDER


def queue_has_stale_older_review(items: list[dict[str, object]] | None) -> bool:
    return any(item_is_stale_older_review(item) for item in (items or []))


def review_pane_title(item: dict[str, object] | None = None) -> str:
    if item_is_stale_older_review(item):
        return REVIEW_PANE_TITLE_STALE_OLDER
    return REVIEW_PANE_TITLE


def review_pane_subtitle(item: dict[str, object] | None = None) -> str:
    if item_is_stale_older_review(item):
        return REVIEW_PANE_SUBTITLE_STALE_OLDER
    return REVIEW_PANE_SUBTITLE


def incoming_side_prefix(item: dict[str, object] | None = None) -> str:
    if item_is_stale_older_review(item):
        return SIDE_OLDER_SYNC_FILE_PREFIX
    return SIDE_PAIRED_DEVICE_PREFIX


def needs_review_banner_text(count: int, *, items: list[dict[str, object]] | None = None) -> str:
    n = max(0, int(count))
    if n <= 0:
        return ""
    stale = queue_has_stale_older_review(items)
    if stale:
        if n == 1:
            return (
                "1 item needs a look. The sync file was older than one already applied "
                "from this device. Nothing was lost — both versions were kept."
            )
        return (
            f"{n} items need a look. The sync file was older than one already applied "
            "from this device. Nothing was lost — both versions were kept."
        )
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


def format_rating_same_line(rating: int) -> str:
    return f"{rating} (same on both)"


def format_rating_radio_label(
    *,
    rating: int,
    side: str,
    is_default: bool,
    default_label: str,
) -> str:
    if side == "sync file":
        if is_default and default_label == "from sync file":
            return f"{rating} from sync file"
        return f"{rating} sync file"
    text = f"{rating} {side}"
    if is_default and default_label and default_label != "same on both":
        text = f"{text}, {default_label}"
    return text


def rating_radio_option_labels(
    *,
    computer: int,
    incoming: int,
    incoming_side: str,
    default_rating: int,
    default_label: str,
) -> tuple[tuple[int, str], tuple[int, str]]:
    """Computer option first, incoming second — each label's number matches its value."""
    computer_label = format_rating_radio_label(
        rating=computer,
        side="computer",
        is_default=default_rating == computer,
        default_label=default_label,
    )
    incoming_label = format_rating_radio_label(
        rating=incoming,
        side=incoming_side,
        is_default=default_rating == incoming,
        default_label=default_label,
    )
    return (computer, computer_label), (incoming, incoming_label)