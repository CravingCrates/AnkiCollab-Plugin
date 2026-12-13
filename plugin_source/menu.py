from aqt import mw
from aqt.utils import askUser, showInfo, tooltip
from aqt.qt import *

# Explicit imports to satisfy static analyzers (aqt.qt re-exports Qt classes)
from aqt.qt import (
    QMenu,
    QAction,
    QDialog,
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QTableWidget,
    QTableWidgetItem,
    QGroupBox,
    QLineEdit,
    QComboBox,
    QLabel,
    QPushButton,
    QCheckBox,
    QRadioButton,
    QAbstractItemView,
    QHeaderView,
    QKeySequence,
    QKeySequenceEdit,
    QSizePolicy,
    QToolButton,
    Qt,
)

from datetime import datetime, timezone
from typing import Optional
import webbrowser

from . import config_manager
from . import consent
from . import note_status
from . import startup_sync
from .identifier import subscribe_to_deck, unsubscribe_from_deck
from .var_defs import DEFAULT_PROTECTED_TAGS
from .utils import get_local_deck_from_hash, DeckManager
from .import_manager import *
from .export_manager import handle_export
from .media_import import on_media_btn
from .hooks import (
    async_update,
    refresh_note_status_record,
    update_hooks_for_login_state,
)
from .dialogs import LoginDialog
from .auth_manager import auth_manager
from .notifications_center import (
    init_notification_center,
    refresh_notifications,
    set_notification_visibility,
)
from .sentry_integration import init_sentry
from .impact import init_impact_menu, set_impact_visibility
from .shortcut_validator import Context, Severity, validate_shortcut
from .ui.colors import (
    get_colors,
    get_button_style,
    get_dialog_style,
    get_input_style,
    get_table_style,
    get_groupbox_style,
    get_combobox_style,
)
from anki.utils import is_mac, point_version

collab_menu = QMenu("AnkiCollab", mw)
links_menu = QMenu("Links", mw)

# Main Actions
edit_list_action = QAction("Manage Subscriptions", mw)
push_deck_action = QAction("Publish New Deck", mw)
pull_changes_action = QAction("Update Decks", mw)
pull_changes_action.setToolTip(
    "Download updates from AnkiCollab (does NOT upload your changes)"
)
general_settings_action = QAction("Settings", mw)
general_settings_action.setMenuRole(QAction.MenuRole.NoRole)  # I hate apple
general_settings_action.setToolTip("Configure AnkiCollab settings and sync settings")
login_manager_action = QAction("Login", mw)  # Default text is Login

# Links Actions
community_action = QAction("Join Community (Discord)", mw)
website_action = QAction("Visit Website", mw)
donation_action = QAction("Rate this Add-on", mw)


def force_logout(with_dialog=True):
    auth_manager.logout()
    update_ui_for_login_state()  # Update UI after logout
    if with_dialog:
        showInfo("Your login expired. Please log in again.")
    mw.reset()


def _erase_review_data(deck_hash):
    """Ask the server to schedule deletion of this account's review data."""
    consent.enqueue_erasure(deck_hash)
    op = QueryOp(
        parent=mw,
        op=lambda col: consent.request_erasure(deck_hash),
        success=lambda accepted: _on_erase_finished(deck_hash, accepted),
    )
    if point_version() >= 231000:
        op = op.without_collection()
    op.run_in_background()


def _on_erase_finished(deck_hash, accepted):
    if not accepted:
        return
    consent.clear_erasure(deck_hash)
    tooltip(
        "Review data scheduled for deletion.",
        parent=mw,
        period=5000,
    )


def delete_subscription(deck_hash, parent_dialog=None):
    if deck_hash in ("settings", "auth"):
        return False
    if not askUser(
        f"Are you sure you want to delete the subscription for '{deck_hash}'?",
        title="Delete Subscription",
    ):
        return False

    strings_data = config_manager.get_stored_config()
    if deck_hash not in strings_data:
        showInfo("Subscription not found!")
        return False

    # Uploaded review data outlives the subscription unless we ask for it to be
    # deleted, so give the user the choice while the record still exists.
    also_erase = False
    if consent.has_granted_consent(deck_hash):
        also_erase = askUser(
            "Also schedule the review statistics you've shared with this "
            "deck's maintainers for deletion?",
            title="Delete Review Data",
        )
        if also_erase:
            # Queued before the entry is dropped: the queue is account-level,
            # so a failed request survives this subscription's deletion.
            consent.add_to_queue(strings_data, deck_hash)

    logger.debug(f"Unsubscribing from deck: {deck_hash}")
    op = QueryOp(
        parent=mw,
        op=lambda col: unsubscribe_from_deck(deck_hash),
        success=lambda result: None,
    )
    if point_version() >= 231000:
        op = op.without_collection()
    op.run_in_background()

    strings_data.pop(deck_hash)
    config_manager.write_config(strings_data)

    try:
        store = note_status.CollabNoteStore.for_current_profile()
        if store is not None:
            store.forget_deck(deck_hash)
    except Exception as exc:
        logger.warning(
            f"Could not drop the AnkiCollab note record for {deck_hash}: {exc}"
        )

    if also_erase:
        _erase_review_data(deck_hash)

    if parent_dialog is not None:
        parent_dialog.accept()
        on_edit_list()
    return True


def validate_deck_hash(deck_hash: str) -> bool:
    if not deck_hash:
        return False

    parts = deck_hash.split("-")

    # Validate deck hash format: 3, 5, or 6 words (legacy and standard formats)
    if len(parts) not in (3, 5, 6):
        return False

    # Each part must be alphabetic only (lowercase for standard, mixed case for legacy)
    if not all(part and part.isalpha() for part in parts):
        return False

    return True


def add_to_table(line_edit, table, dialog):

    string = line_edit.text().strip()  # just to prevent issues for copy paste errors
    if not validate_deck_hash(string):
        showInfo(
            "That deck subscription key doesn’t look right. Please double-check it."
        )
        return

    if not askUser(
        (
            "Proceeding will download and install a file from the internet that is potentially malicious!<br>"
            "We are not able to check every upload, so only download and install Decks that you know and trust!<br><br>"
            "Continue with download?"
        ),
        title="AnkiCollab",
    ):
        return
    strings_data = config_manager.get_stored_config()
    if string:
        # Check if already subscribed
        if string in strings_data:
            showInfo(
                f"You're already subscribed to this deck.\n\nUse 'Update Decks' to get the latest changes."
            )
            line_edit.setText("")
            return

        if startup_sync.is_pull_in_progress():
            showInfo(
                "AnkiCollab is currently checking for updates. Please wait a moment and try again.",
                parent=dialog,
            )
            return

        strings_data[string] = {
            "timestamp": "2022-12-31 23:59:59",
            "deckId": 0,
            "optional_tags": {},
            "personal_tags": list(DEFAULT_PROTECTED_TAGS),
            consent.STATS_TIMESTAMP_KEY: 0,
        }
        config_manager.write_config(strings_data)
        line_edit.setText("")
        num_rows = table.rowCount()
        table.insertRow(num_rows)
        table.setItem(num_rows, 0, QTableWidgetItem(string))
        dialog.accept()
        subscribe_to_deck(string)
        handle_pull(string)
        # on_edit_list() # we could reopen the dialog with updated data


def update_local_deck(input_hash, new_deck, popup_dialog, subs_dialog):
    strings_data = config_manager.get_stored_config()
    deck_id = mw.col.decks.id(new_deck)  # Get deck ID # type: ignore
    if input_hash in strings_data:
        strings_data[input_hash]["deckId"] = deck_id
        config_manager.write_config(strings_data)
        popup_dialog.accept()
        subs_dialog.accept()
        on_edit_list()  # Reopen with updated data
    else:
        showInfo(
            f"Error updating local deck for hash: {input_hash}. Configuration not found."
        )
        popup_dialog.accept()


def on_edit_list():
    colors = get_colors()

    dialog = QDialog(mw)
    dialog.setWindowTitle("AnkiCollab - Manage Subscriptions")
    dialog.setMinimumSize(800, 500)
    dialog.setStyleSheet(get_dialog_style())

    layout = QVBoxLayout()
    dialog.setLayout(layout)

    # Header
    header_label = QLabel("Manage Your Subscriptions")
    header_label.setStyleSheet(
        f"font-size: 16px; font-weight: 500; margin: 10px 0; color: {colors['text_primary']};"
    )
    header_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
    layout.addWidget(header_label)

    table = QTableWidget()
    table.setStyleSheet(get_table_style())
    strings_data = config_manager.get_config()

    # Filter out settings/auth keys before counting rows
    filtered_keys = [k for k in strings_data if k not in ["settings", "auth"]]
    table.setRowCount(len(filtered_keys))
    table.setColumnCount(5)
    table.setHorizontalHeaderLabels(
        ["Subscription Key", "Local Deck", "New Notes Deck", "Last Updated", "Actions"]
    )

    # Style the table
    table.setAlternatingRowColors(True)
    table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    table.verticalHeader().setVisible(False)  # type: ignore
    table.verticalHeader().setDefaultSectionSize(  # type: ignore
        36
    )  # Default row height that works across DPI
    table.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)  # type: ignore

    header = table.horizontalHeader()
    assert header is not None
    header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
    header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
    header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
    header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
    header.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)

    row = 0
    decks = DeckManager()
    for deck_hash, details in decks:
        item1 = QTableWidgetItem(deck_hash)
        item1.setFlags(item1.flags() & ~Qt.ItemFlag.ItemIsEditable)
        table.setItem(row, 0, item1)

        # Local Deck
        local_deck_name = get_local_deck_from_hash(deck_hash)
        item2 = QTableWidgetItem(local_deck_name if local_deck_name else "Not Set")
        item2.setFlags(item2.flags() & ~Qt.ItemFlag.ItemIsEditable)
        table.setItem(row, 1, item2)

        # New Notes Deck
        new_notes_deck_id = details.get("new_notes_home_deck", None)
        if new_notes_deck_id and mw.col:
            try:
                new_notes_deck_name = (
                    mw.col.decks.name_if_exists(new_notes_deck_id)
                    or "Same as Local Deck"
                )
            except (KeyError, AttributeError, TypeError):
                # Deck may have been deleted or collection unavailable
                new_notes_deck_name = "Same as Local Deck"
        else:
            new_notes_deck_name = "Same as Local Deck"
        item3 = QTableWidgetItem(new_notes_deck_name)
        item3.setFlags(item3.flags() & ~Qt.ItemFlag.ItemIsEditable)
        table.setItem(row, 2, item3)

        # Last Updated
        timestamp = details.get("timestamp", "Never")
        item4 = QTableWidgetItem(str(timestamp))
        item4.setFlags(item4.flags() & ~Qt.ItemFlag.ItemIsEditable)
        table.setItem(row, 3, item4)

        # Actions menu - compact button that scales with content
        actions_widget = QWidget()
        actions_layout = QHBoxLayout(actions_widget)
        actions_layout.setContentsMargins(2, 0, 2, 0)
        actions_layout.setSpacing(0)

        edit_button = QPushButton("···")
        edit_button.setToolTip("Actions")
        edit_button.setStyleSheet(f"""
            QPushButton {{
                background-color: transparent;
                color: {colors['text_secondary']};
                border: 1px solid {colors['border']};
                padding: 2px 8px;
                border-radius: 3px;
                font-size: 14px;
                font-weight: bold;
                letter-spacing: 1px;
            }}
            QPushButton:hover {{
                background-color: {colors['surface_hover']};
                color: {colors['text_primary']};
            }}
        """)
        edit_button.setCursor(Qt.CursorShape.PointingHandCursor)
        actions_menu = QMenu(edit_button)
        configure_action = actions_menu.addAction("Configure")
        configure_action.triggered.connect(
            lambda checked, h=deck_hash, d=dialog: edit_subscription_details(h, d)
        )
        delete_action = actions_menu.addAction("Delete")
        delete_action.triggered.connect(
            lambda checked, h=deck_hash, d=dialog: delete_subscription(h, d)
        )
        edit_button.setMenu(actions_menu)
        actions_layout.addWidget(edit_button)

        table.setCellWidget(row, 4, actions_widget)

        row += 1

    layout.addWidget(table)

    # Add new subscription section
    add_section = QGroupBox("Add New Subscription")
    add_section.setStyleSheet(get_groupbox_style())
    add_layout = QVBoxLayout(add_section)
    add_layout.setContentsMargins(10, 10, 10, 10)

    add_input_layout = QHBoxLayout()
    line_edit = QLineEdit()
    line_edit.setPlaceholderText(
        "Enter subscription key (e.g. word-word-word-word-word)"
    )
    line_edit.setStyleSheet(get_input_style())
    add_button = QPushButton("Add Subscription")
    add_button.setStyleSheet(get_button_style("primary"))
    add_button.clicked.connect(lambda: add_to_table(line_edit, table, dialog))
    add_input_layout.addWidget(line_edit)
    add_input_layout.addWidget(add_button)
    add_layout.addLayout(add_input_layout)

    disclaimer = QLabel(
        "Note: Adding a subscription may take a moment. Anki might freeze briefly during the initial download."
    )
    disclaimer.setWordWrap(True)
    disclaimer.setStyleSheet(
        f"color: {colors['text_secondary']}; font-style: italic; margin: 5px 0;"
    )
    add_layout.addWidget(disclaimer)

    layout.addWidget(add_section)

    # Bottom buttons
    button_layout = QHBoxLayout()

    settings_button = QPushButton("Global Settings")
    settings_button.setStyleSheet(get_button_style("neutral"))
    settings_button.clicked.connect(lambda: show_global_settings_dialog(dialog))
    button_layout.addWidget(settings_button)

    button_layout.addStretch()

    close_button = QPushButton("Close")
    close_button.setStyleSheet(get_button_style("neutral"))
    close_button.clicked.connect(dialog.accept)
    button_layout.addWidget(close_button)

    layout.addLayout(button_layout)

    dialog.exec()


def _format_consent_date(value):
    """Render a stored ISO timestamp as '29 Oct 2026', or None."""
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).strftime("%d %b %Y")
    except (ValueError, TypeError):
        return None


def _describe_consent_state(deck_hash, record, stats_supported):
    """Human-readable summary of the review-data decision for a subscription."""
    if not stats_supported:
        return "This deck does not collect review statistics, so there is nothing to share."

    if record is None:
        text = "Not sharing yet."
    elif not record.granted:
        decided = _format_consent_date(record.decided_at)
        text = f"Not sharing (declined {decided})." if decided else "Not sharing."
    elif consent.needs_prompt(deck_hash):
        text = (
            "Your earlier consent no longer applies because our wording "
            "changed. Tick the box to share again."
        )
    else:
        decided = _format_consent_date(record.decided_at)
        text = f"Sharing since {decided}." if decided else "Sharing."

    if deck_hash in consent.pending_erasures():
        text += " Your previously shared data is still scheduled for deletion."
    return text


def _apply_subscription_settings(
    deck_hash: str,
    *,
    local_deck_id: int,
    new_notes_home_deck: Optional[int],
    auto_approve: bool,
    consent_update: Optional[tuple] = None,
) -> bool:
    """Persist per-subscription settings against a fresh stored config snapshot.

    Re-reads config at save time so concurrent writes (e.g. background syncs
    or other subscription changes) are preserved and a subscription removed
    while the dialog was open is never resurrected.

    Returns ``True`` if the subscription was updated, ``False`` if it no
    longer exists in config.
    """
    if not deck_hash or deck_hash in ("settings", "auth"):
        return False

    fresh_data = config_manager.get_stored_config()
    if not isinstance(fresh_data, dict):
        return False

    fresh_details = fresh_data.get(deck_hash)
    if not isinstance(fresh_details, dict):
        return False

    fresh_details["deckId"] = local_deck_id
    if new_notes_home_deck is None:
        fresh_details.pop("new_notes_home_deck", None)
    else:
        fresh_details["new_notes_home_deck"] = new_notes_home_deck

    fresh_details["auto_approve"] = bool(auto_approve)

    if consent_update is not None:
        write_consent, record, queue_erasure = consent_update
        if record is None:
            # Turning sharing off must never be blocked: drop the record so
            # nothing can be uploaded, and queue the erase.
            fresh_details.pop(consent.CONSENT_KEY, None)
            fresh_details.pop(consent.LEGACY_KEY, None)
        else:
            fresh_details[consent.CONSENT_KEY] = record
            fresh_details.pop(consent.LEGACY_KEY, None)
        if write_consent is False:
            # Re-sharing later has to send the full history again.
            consent.reset_stats_watermark(fresh_details)
        if queue_erasure:
            consent.add_to_queue(fresh_data, deck_hash)

    config_manager.write_config(fresh_data)
    return True


def edit_subscription_details(deck_hash, parent_dialog):
    """Edit detailed settings for a specific subscription"""
    colors = get_colors()

    strings_data = config_manager.get_stored_config()
    details = strings_data.get(deck_hash) if isinstance(strings_data, dict) else None
    if (
        not deck_hash
        or deck_hash in ("settings", "auth")
        or not isinstance(details, dict)
    ):
        showInfo("Subscription not found!")
        return

    dialog = QDialog(parent_dialog)
    dialog.setWindowTitle("Subscription Settings")
    dialog.setMinimumWidth(400)
    dialog.setStyleSheet(get_dialog_style())

    layout = QVBoxLayout()
    dialog.setLayout(layout)

    # Guard against missing collection to avoid crashes on startup
    if not mw.col:
        showInfo("Anki collection is not available. Please try again.")
        dialog.deleteLater()
        return

    # Header
    header_label = QLabel("Subscription Settings")
    header_label.setStyleSheet(
        f"font-size: 14px; font-weight: 500; margin: 10px 0; color: {colors['text_primary']};"
    )
    header_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
    layout.addWidget(header_label)

    # Subscription Key - larger, monospace, and selectable/copyable
    key_label = QLabel("Subscription Key")
    key_label.setStyleSheet(
        f"font-size: 11px; color: {colors['text_secondary']}; margin-top: 5px;"
    )
    layout.addWidget(key_label)

    key_field = QLineEdit(deck_hash)
    key_field.setReadOnly(True)
    key_field.setStyleSheet(f"""
        QLineEdit {{
            font-family: 'Consolas', 'Courier New', monospace;
            font-size: 13px;
            padding: 8px;
            background-color: {colors['surface']};
            color: {colors['text_primary']};
            border: 1px solid {colors['border']};
            border-radius: 4px;
            margin-bottom: 15px;
        }}
        QLineEdit:focus {{
            border-color: {colors['border_focus']};
        }}
    """)
    key_field.setToolTip("Click to select, Ctrl+C to copy")
    layout.addWidget(key_field)

    # Local Deck Selection
    local_deck_group = QGroupBox("Local Deck (for existing notes)")
    local_deck_layout = QVBoxLayout(local_deck_group)

    local_deck_combo = QComboBox()
    decks = mw.col.decks.all_names_and_ids(skip_empty_default=True)
    deck_names = sorted([d.name for d in decks])
    local_deck_combo.addItems(deck_names)

    # Pre-select current deck
    current_deck_id = details.get("deckId", 0)
    if current_deck_id and mw.col:
        try:
            current_deck_name = mw.col.decks.name_if_exists(current_deck_id)
            if current_deck_name and current_deck_name in deck_names:
                local_deck_combo.setCurrentText(current_deck_name)
        except (KeyError, AttributeError, TypeError):
            # Deck may have been deleted or collection unavailable - leave combo at default
            pass

    local_deck_layout.addWidget(QLabel("Choose where existing notes will be placed:"))
    local_deck_layout.addWidget(local_deck_combo)
    layout.addWidget(local_deck_group)

    # New Notes Deck Selection
    new_notes_group = QGroupBox("New Notes Deck (for notes not in your collection)")
    new_notes_layout = QVBoxLayout(new_notes_group)

    # Option: Same as local deck
    same_deck_radio = QRadioButton("Use same deck as local deck")
    same_deck_radio.setChecked(True)  # Default

    # Option: Custom deck
    custom_deck_radio = QRadioButton("Use a different deck:")
    new_notes_combo = QComboBox()
    new_notes_combo.addItems(deck_names)
    new_notes_combo.setEnabled(False)  # Initially disabled

    # Pre-select current new notes deck if set
    current_new_notes_deck_id = details.get("new_notes_home_deck", None)
    if current_new_notes_deck_id and mw.col:
        try:
            current_new_notes_deck_name = mw.col.decks.name_if_exists(
                current_new_notes_deck_id
            )
            if (
                current_new_notes_deck_name
                and current_new_notes_deck_name in deck_names
            ):
                custom_deck_radio.setChecked(True)
                same_deck_radio.setChecked(False)
                new_notes_combo.setEnabled(True)
                new_notes_combo.setCurrentText(current_new_notes_deck_name)
        except (KeyError, AttributeError, TypeError):
            # Deck may have been deleted or collection unavailable - leave at default
            pass

    # Radio button functionality
    def on_radio_changed():
        new_notes_combo.setEnabled(custom_deck_radio.isChecked())

    same_deck_radio.toggled.connect(on_radio_changed)
    custom_deck_radio.toggled.connect(on_radio_changed)

    new_notes_layout.addWidget(QLabel("Choose where new notes will be placed:"))
    new_notes_layout.addWidget(same_deck_radio)
    new_notes_layout.addWidget(custom_deck_radio)
    new_notes_layout.addWidget(new_notes_combo)
    layout.addWidget(new_notes_group)

    # Review data consent - the only place a recorded decision can be changed
    review_group = QGroupBox("Review data")
    review_group.setStyleSheet(get_groupbox_style())
    review_layout = QVBoxLayout(review_group)

    consent_record = consent.get_consent(deck_hash)
    consent_active = bool(
        consent_record is not None
        and consent_record.granted
        and not consent.needs_prompt(deck_hash)
    )
    # A stale or foreign record renders unchecked: the checkbox shows what is
    # actually in force, not what was once agreed to.
    rendered_consent = consent_active if consent_record is not None else None
    stats_supported = bool(details.get("stats_enabled", False))

    share_checkbox = QCheckBox("Share my review data with this deck's maintainers")
    share_checkbox.setChecked(bool(rendered_consent))
    share_checkbox.setEnabled(stats_supported)
    review_layout.addWidget(share_checkbox)

    review_state = QLabel(
        _describe_consent_state(deck_hash, consent_record, stats_supported)
    )
    review_state.setWordWrap(True)
    review_state.setStyleSheet(f"color: {colors['text_secondary']}; font-size: 12px;")
    review_layout.addWidget(review_state)

    review_link = QLabel(
        f'<a href="{consent.PRIVACY_POLICY_URL}" style="color: {colors["primary"]}; '
        f'text-decoration: none;">Read our Privacy Policy</a>'
    )
    review_link.setOpenExternalLinks(True)
    review_link.setStyleSheet("font-size: 12px;")
    review_layout.addWidget(review_link)

    review_hint = QLabel(
        "Turning this off stops new uploads and schedules the review statistics "
        "you've already shared for deletion. They disappear from statistics "
        "pages within 24 hours."
    )
    review_hint.setWordWrap(True)
    review_hint.setStyleSheet(f"color: {colors['text_muted']}; font-size: 11px;")
    if stats_supported:
        review_layout.addWidget(review_hint)

    layout.addWidget(review_group)

    # Suggestions (per-subscription auto-approve default for maintainers)
    suggestions_group = QGroupBox("Suggestions")
    suggestions_group.setStyleSheet(get_groupbox_style())
    suggestions_layout = QVBoxLayout(suggestions_group)

    auto_approve_cb = QCheckBox("Auto-approve changes by default (maintainers only)")
    auto_approve_cb.setStyleSheet(f"color: {colors['text_primary']};")
    auto_approve_cb.setChecked(bool(details.get("auto_approve", False)))
    suggestions_layout.addWidget(auto_approve_cb)

    auto_approve_hint = QLabel(
        "Pre-checks 'Approve automatically' when you suggest changes to this "
        "deck. Only takes effect if you are a maintainer of this deck."
    )
    auto_approve_hint.setWordWrap(True)
    auto_approve_hint.setStyleSheet(f"color: {colors['text_muted']}; font-size: 11px;")
    suggestions_layout.addWidget(auto_approve_hint)

    layout.addWidget(suggestions_group)

    # Buttons - Cancel on left, Save on right
    button_layout = QHBoxLayout()
    button_layout.addStretch()

    cancel_button = QPushButton("Cancel")
    cancel_button.setStyleSheet(get_button_style("neutral"))

    save_button = QPushButton("Save Changes")
    save_button.setStyleSheet(get_button_style("success"))

    def save_changes():
        try:
            # Check if collection is available
            if not mw.col:
                showInfo("Anki collection is not available. Please try again.")
                return

            # Validate deck selections before prompting for consent erasure
            local_deck_name = local_deck_combo.currentText()
            if not local_deck_name:
                showInfo("Please select a local deck.")
                return

            new_notes_deck_name = None
            if not same_deck_radio.isChecked():
                new_notes_deck_name = new_notes_combo.currentText()
                if not new_notes_deck_name:
                    showInfo("Please select a new notes deck.")
                    return

            # Consent is written only when the user changed it. Writing on
            # every save would let someone record a decline just by opening
            # this window to change a deck.
            erase_requested = False
            consent_update = None
            plan = (
                consent.plan_change(rendered_consent, share_checkbox.isChecked())
                if stats_supported
                else None
            )
            if plan is not None and plan.write is not None:
                if plan.confirm_erasure and not askUser(
                    "Turn off sharing and schedule the review statistics you've "
                    "shared for this deck for deletion?\n\n"
                    "They disappear from statistics pages within 24 hours. This "
                    "cannot be undone.",
                    title="Delete Review Data",
                ):
                    return
                erase_requested = plan.queue_erasure

                record = consent.build_record(plan.write)
                if record is None and plan.write:
                    showInfo(
                        "Could not verify your AnkiCollab account. Please "
                        "log in and try again."
                    )
                    return
                consent_update = (plan.write, record, plan.queue_erasure)

            local_deck_id = mw.col.decks.id(local_deck_name)
            new_notes_deck_id = (
                None
                if same_deck_radio.isChecked()
                else mw.col.decks.id(new_notes_deck_name)
            )

            # Save to config against a fresh snapshot
            if not _apply_subscription_settings(
                deck_hash,
                local_deck_id=local_deck_id,
                new_notes_home_deck=new_notes_deck_id,
                auto_approve=auto_approve_cb.isChecked(),
                consent_update=consent_update,
            ):
                showInfo("Subscription no longer exists.", parent=dialog)
                dialog.reject()
                return

            dialog.accept()
            parent_dialog.accept()  # Close parent dialog
            on_edit_list()  # Reopen with updated data
            if erase_requested:
                _erase_review_data(deck_hash)

        except Exception as e:
            showInfo(f"Error saving changes: {str(e)}")
            logger.exception("Error in save_changes")  # For debugging

    save_button.clicked.connect(save_changes)
    cancel_button.clicked.connect(dialog.reject)

    button_layout.addWidget(cancel_button)
    button_layout.addWidget(save_button)
    layout.addLayout(button_layout)

    dialog.exec()


def edit_local_deck(table, parent_dialog):
    selected_rows = list(
        set(index.row() for index in table.selectedIndexes())
    )  # Get unique selected rows
    if len(selected_rows) != 1:
        showInfo("Please select exactly one subscription to edit.")
        return

    selected_row = selected_rows[0]
    input_hash = table.item(selected_row, 0).text()
    # current_local_deck_name = table.item(selected_row, 1).text() # Not needed directly

    # create popup dialog
    dialog = QDialog(mw)
    dialog.setWindowTitle("Set Local Deck")
    layout = QVBoxLayout()
    dialog.setLayout(layout)

    deck_label = QLabel(f"Choose local deck for subscription:\n'{input_hash}'")
    deck_combo_box = QComboBox()

    # Check if collection is available
    if not mw.col:
        showInfo("Anki collection is not available. Please try again.")
        return

    # Use all_names_and_ids for consistency and potential future use of IDs
    decks = mw.col.decks.all_names_and_ids(
        skip_empty_default=True
    )  # Skip "[Default]" if empty
    deck_names = sorted([d.name for d in decks])
    deck_combo_box.addItems(deck_names)

    # Try to pre-select the current deck
    current_deck_name = get_local_deck_from_hash(input_hash)
    if current_deck_name and current_deck_name in deck_names:
        deck_combo_box.setCurrentText(current_deck_name)
    elif deck_names:
        deck_combo_box.setCurrentIndex(0)  # Default to first if not set or not found

    layout.addWidget(deck_label)
    layout.addWidget(deck_combo_box)

    save_button = QPushButton("Save")
    save_button.clicked.connect(
        lambda: update_local_deck(
            input_hash, deck_combo_box.currentText(), dialog, parent_dialog
        )
    )
    layout.addWidget(save_button)

    dialog.exec()


def on_push_deck_action():
    colors = get_colors()

    dialog = QDialog(mw)
    dialog.setWindowTitle("AnkiCollab - Publish Deck")
    dialog.resize(560, 520)
    dialog.setStyleSheet(get_dialog_style())

    # Check if collection is available
    if not mw.col:
        showInfo("Anki collection is not available. Please try again.")
        return

    # Main layout with proper spacing
    main_layout = QVBoxLayout()
    dialog.setLayout(main_layout)
    main_layout.setSpacing(12)
    main_layout.setContentsMargins(20, 20, 20, 20)

    # Header section
    header_widget = QWidget()
    header_layout = QVBoxLayout(header_widget)
    header_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
    header_layout.setContentsMargins(0, 0, 0, 10)

    title_label = QLabel("Share Your Knowledge")
    title_label.setStyleSheet(f"""
        QLabel {{
            font-size: 18px;
            font-weight: 500;
            color: {colors['text_primary']};
            margin-bottom: 5px;
        }}
    """)
    title_label.setAlignment(Qt.AlignmentFlag.AlignCenter)

    subtitle_label = QLabel("Publish your deck to help other Anki users learn and grow")
    subtitle_label.setStyleSheet(f"""
        QLabel {{
            font-size: 12px;
            color: {colors['text_secondary']};
            margin-bottom: 10px;
        }}
    """)
    subtitle_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
    subtitle_label.setWordWrap(True)

    header_layout.addWidget(title_label)
    header_layout.addWidget(subtitle_label)
    main_layout.addWidget(header_widget)

    # Deck selection section
    deck_section = QGroupBox("Select Deck to Publish")
    deck_section.setStyleSheet(get_groupbox_style())
    deck_layout = QVBoxLayout(deck_section)
    deck_layout.setSpacing(8)

    deck_help_label = QLabel(
        "Choose the deck you want to share with the AnkiCollab community:"
    )
    deck_help_label.setStyleSheet(
        f"color: {colors['text_secondary']}; font-size: 12px; margin-bottom: 8px;"
    )
    deck_help_label.setWordWrap(True)
    deck_layout.addWidget(deck_help_label)

    deck_combo_box = QComboBox()
    deck_combo_box.setStyleSheet(get_combobox_style())

    decks = mw.col.decks.all_names_and_ids(include_filtered=False)
    deck_names = sorted([d.name for d in decks if "::" not in d.name])
    if not deck_names:
        deck_combo_box.addItem("No suitable decks found")
        deck_combo_box.setEnabled(False)
    else:
        deck_combo_box.addItems(deck_names)

    deck_layout.addWidget(deck_combo_box)
    main_layout.addWidget(deck_section)

    # Legal declarations section
    legal_section = QGroupBox("Legal Declarations")
    legal_section.setStyleSheet(get_groupbox_style())
    legal_layout = QVBoxLayout(legal_section)
    legal_layout.setSpacing(15)
    legal_layout.setContentsMargins(
        12, 15, 15, 12
    )  # Extra right margin to prevent cutoff

    # Copyright disclaimer
    disclaimer_container = QWidget()
    disclaimer_layout = QHBoxLayout(disclaimer_container)
    disclaimer_layout.setContentsMargins(0, 0, 0, 0)
    disclaimer_layout.setSpacing(12)  # Increased spacing to prevent overlap
    disclaimer_layout.setAlignment(Qt.AlignmentFlag.AlignTop)

    disclaimer_checkbox = QCheckBox()
    disclaimer_checkbox.setFixedSize(20, 20)  # Fixed size to prevent issues
    disclaimer_checkbox.setStyleSheet(f"""
        QCheckBox::indicator {{
            width: 18px;
            height: 18px;
        }}
        QCheckBox::indicator:unchecked {{
            border: 2px solid {colors['border']};
            border-radius: 3px;
            background: {colors['surface']};
        }}
        QCheckBox::indicator:checked {{
            border: 2px solid {colors['accent']};
            border-radius: 3px;
            background: {colors['accent']};
        }}
    """)

    disclaimer_text = QLabel(
        """I declare under penalty of perjury that the material I am sharing is 
entirely my own work, or I have obtained a license from the 
intellectual property holder(s) to share it on AnkiCollab."""
    )
    disclaimer_text.setWordWrap(True)
    disclaimer_text.setStyleSheet(f"""
        QLabel {{
            color: {colors['text_primary']};
            font-size: 13px;
            line-height: 1.4;
        }}
    """)
    disclaimer_text.setSizePolicy(
        QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum
    )

    disclaimer_layout.addWidget(disclaimer_checkbox)
    disclaimer_layout.addWidget(disclaimer_text, 1)
    legal_layout.addWidget(disclaimer_container)

    # Terms and Privacy Policy
    terms_container = QWidget()
    terms_layout = QHBoxLayout(terms_container)
    terms_layout.setContentsMargins(0, 0, 0, 0)
    terms_layout.setSpacing(12)  # Increased spacing to prevent overlap
    terms_layout.setAlignment(Qt.AlignmentFlag.AlignTop)

    terms_checkbox = QCheckBox()
    terms_checkbox.setFixedSize(20, 20)  # Fixed size to prevent issues
    terms_checkbox.setStyleSheet(f"""
        QCheckBox::indicator {{
            width: 18px;
            height: 18px;
        }}
        QCheckBox::indicator:unchecked {{
            border: 2px solid {colors['border']};
            border-radius: 3px;
            background: {colors['surface']};
        }}
        QCheckBox::indicator:checked {{
            border: 2px solid {colors['accent']};
            border-radius: 3px;
            background: {colors['accent']};
        }}
    """)

    terms_text_widget = QWidget()
    terms_text_layout = QHBoxLayout(terms_text_widget)
    terms_text_layout.setContentsMargins(0, 0, 0, 0)
    terms_text_layout.setSpacing(5)

    terms_text = QLabel("I agree to the")
    terms_text.setStyleSheet(f"color: {colors['text_primary']}; font-size: 13px;")

    # Use theme-aware link colors
    link_color = colors["primary"]
    terms_link = QLabel(
        f'<a href="https://ankicollab.com/terms" style="color: {link_color}; text-decoration: none;">Terms of Service</a>'
    )
    terms_link.setOpenExternalLinks(True)
    terms_link.setStyleSheet("font-size: 13px;")

    and_text = QLabel("and")
    and_text.setStyleSheet(f"color: {colors['text_primary']}; font-size: 13px;")

    privacy_link = QLabel(
        f'<a href="https://ankicollab.com/privacy" style="color: {link_color}; text-decoration: none;">Privacy Policy</a>'
    )
    privacy_link.setOpenExternalLinks(True)
    privacy_link.setStyleSheet("font-size: 13px;")

    terms_text_layout.addWidget(terms_text)
    terms_text_layout.addWidget(terms_link)
    terms_text_layout.addWidget(and_text)
    terms_text_layout.addWidget(privacy_link)
    terms_text_layout.addStretch()

    terms_layout.addWidget(terms_checkbox)
    terms_layout.addWidget(terms_text_widget, 1)
    legal_layout.addWidget(terms_container)

    main_layout.addWidget(legal_section)

    # Action buttons section
    button_section = QWidget()
    button_layout = QHBoxLayout(button_section)
    button_layout.setContentsMargins(0, 20, 0, 0)  # Top margin for spacing
    button_layout.addStretch()

    # Cancel button
    cancel_button = QPushButton("Cancel")
    cancel_button.setStyleSheet(get_button_style("neutral", "large"))
    cancel_button.clicked.connect(dialog.reject)

    # Publish button
    publish_button = QPushButton("Publish Deck")
    publish_button.setStyleSheet(get_button_style("success", "large"))

    def validate_and_enable_publish():
        """Enable publish button only when all requirements are met"""
        deck_selected = bool(
            deck_combo_box.currentText()
            and deck_combo_box.currentText() != "No suitable decks found"
        )
        disclaimer_checked = disclaimer_checkbox.isChecked()
        terms_checked = terms_checkbox.isChecked()

        all_valid = deck_selected and disclaimer_checked and terms_checked
        publish_button.setEnabled(all_valid)

        if all_valid:
            publish_button.setToolTip("Ready to publish your deck!")
        else:
            missing = []
            if not deck_selected:
                missing.append("deck selection")
            if not disclaimer_checked:
                missing.append("copyright declaration")
            if not terms_checked:
                missing.append("terms agreement")
            publish_button.setToolTip(f"Please complete: {', '.join(missing)}")

    # Connect validation to all inputs
    deck_combo_box.currentTextChanged.connect(validate_and_enable_publish)
    disclaimer_checkbox.toggled.connect(validate_and_enable_publish)
    terms_checkbox.toggled.connect(validate_and_enable_publish)

    # Initial validation
    validate_and_enable_publish()

    def on_publish_button_clicked():
        if not disclaimer_checkbox.isChecked() or not terms_checkbox.isChecked():
            showInfo(
                "You must agree to both the copyright declaration and the terms/privacy policy to publish your deck.",
                parent=dialog,
            )
            return

        # Check if collection is available
        if not mw.col:
            showInfo(
                "Anki collection is not available. Please try again.", parent=dialog
            )
            return

        selected_deck_name = deck_combo_box.currentText()

        if not selected_deck_name or selected_deck_name == "No suitable decks found":
            showInfo("Please select a valid deck.", parent=dialog)
            return

        deck_id = mw.col.decks.id(selected_deck_name)
        if not deck_id:
            showInfo(
                f"Could not find deck ID for '{selected_deck_name}'.", parent=dialog
            )
            return

        if not mw.col.decks.card_count(deck_id, include_subdecks=True):
            showInfo(
                "This deck contains no notes.\n\n"
                "Please add at least one note before publishing.",
                parent=dialog,
                title="Empty Deck",
            )
            return

        try:
            # Show confirmation dialog
            if askUser(
                f"Are you ready to publish '{selected_deck_name}' to AnkiCollab?\n\n"
                f"This will make your deck available to the community.",
                title="Confirm Publication",
            ):
                handle_export(deck_id)
                dialog.accept()

        except Exception as e:
            showInfo(
                f"An error occurred during publishing: {e}",
                parent=dialog,
                title="Publication Error",
            )
            logger.exception("Publishing error")

    publish_button.clicked.connect(on_publish_button_clicked)

    button_layout.addStretch()
    button_layout.addWidget(cancel_button)
    button_layout.addWidget(publish_button)

    main_layout.addWidget(button_section)

    # Set dialog properties with beautiful theme-aware background
    dialog.setStyleSheet(f"""
        QDialog {{
            background-color: {colors['background']};
            color: {colors['text_primary']};
        }}
    """)

    dialog.exec()


def _apply_global_settings(settings_updates: dict) -> None:
    """Persist Global Settings against a fresh stored config snapshot.

    Re-reads config at save time so concurrent writes (e.g. background syncs,
    unsubscribes, or per-subscription settings) are preserved and removed decks
    are never resurrected.
    """
    fresh_data = config_manager.get_stored_config()
    if not isinstance(fresh_data, dict):
        fresh_data = {}

    fresh_settings = fresh_data.get("settings")
    if not isinstance(fresh_settings, dict):
        fresh_settings = {}
        fresh_data["settings"] = fresh_settings
    fresh_settings.update(settings_updates)

    config_manager.write_config(fresh_data)


def show_global_settings_dialog(parent_dialog):
    """Show settings dialog (formerly deck structure settings)"""
    colors = get_colors()

    dialog = QDialog(parent_dialog)
    dialog.setWindowTitle("Global Settings")
    dialog.setMinimumSize(460, 480)
    dialog.setStyleSheet(get_dialog_style())

    layout = QVBoxLayout()
    dialog.setLayout(layout)

    # Header
    header_label = QLabel("Manage Your Global Settings")
    header_label.setStyleSheet(
        f"font-size: 16px; font-weight: 500; margin: 10px 0; color: {colors['text_primary']};"
    )
    header_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
    layout.addWidget(header_label)

    # Get current settings
    strings_data = config_manager.get_stored_config()
    if not isinstance(strings_data.get("settings"), dict):
        strings_data["settings"] = {}
    settings = strings_data["settings"]

    # Ensure legacy configs default to preserving deck structure
    if settings.get("preserve_deck_structure") is False:
        settings["preserve_deck_structure"] = True
        config_manager.write_config(strings_data)

    # Subscription setting checkboxes
    global_group = QGroupBox("Global Subscription Settings")
    global_group.setStyleSheet(get_groupbox_style())
    global_layout = QVBoxLayout(global_group)

    checkbox_style = f"color: {colors['text_primary']};"

    pull_on_startup_cb = QCheckBox("Update Decks on startup")
    pull_on_startup_cb.setStyleSheet(checkbox_style)
    pull_on_startup_cb.setChecked(bool(settings.get("pull_on_startup", False)))
    pull_on_startup_cb.setToolTip(
        "Automatically check for AnkiCollab updates in the background"
    )

    suspend_new_cards_cb = QCheckBox("Automatically suspend new Cards")
    suspend_new_cards_cb.setStyleSheet(checkbox_style)
    suspend_new_cards_cb.setChecked(bool(settings.get("suspend_new_cards", False)))
    suspend_new_cards_cb.setToolTip(
        "New cards from updates start suspended - unsuspend them when ready to study"
    )

    move_cards_cb = QCheckBox("Do not move Cards automatically")
    move_cards_cb.setStyleSheet(checkbox_style)
    move_cards_cb.setChecked(bool(settings.get("auto_move_cards", False)))
    move_cards_cb.setToolTip(
        "Keep cards in their current deck even if the maintainer reorganizes them"
    )

    keep_empty_subdecks_cb = QCheckBox("Keep empty subdecks")
    keep_empty_subdecks_cb.setStyleSheet(checkbox_style)
    keep_empty_subdecks_cb.setChecked(bool(settings.get("keep_empty_subdecks", False)))
    keep_empty_subdecks_cb.setToolTip(
        "Don't delete empty subdecks after sync - useful for custom organization"
    )

    error_reporting_cb = QCheckBox("Send error reports (recommended)")
    error_reporting_cb.setStyleSheet(checkbox_style)
    error_reporting_cb.setChecked(bool(settings.get("error_reporting_enabled", False)))
    error_reporting_cb.setToolTip("Help us fix bugs faster")

    remember_suggest_state_cb = QCheckBox(
        "Remember 'Suggest on AnkiCollab' state between sessions"
    )
    remember_suggest_state_cb.setStyleSheet(checkbox_style)
    remember_suggest_state_cb.setChecked(
        bool(settings.get("remember_suggest_state_between_sessions", False))
    )
    remember_suggest_state_cb.setToolTip(
        "When enabled, the add-on will remember whether the 'Suggest on AnkiCollab' checkbox in the Add Cards dialog was last checked or not, even after restarting Anki."
    )

    review_badge_cb = QCheckBox("Show whether a card is on AnkiCollab during review")
    review_badge_cb.setStyleSheet(checkbox_style)
    review_badge_cb.setChecked(bool(settings.get("show_review_status_badge", False)))
    review_badge_cb.setToolTip(
        "Shows a small status label at the top of cards from your subscribed decks during review"
    )

    global_layout.addWidget(pull_on_startup_cb)
    global_layout.addWidget(suspend_new_cards_cb)
    global_layout.addWidget(move_cards_cb)
    global_layout.addWidget(keep_empty_subdecks_cb)
    global_layout.addWidget(remember_suggest_state_cb)
    global_layout.addWidget(review_badge_cb)

    # Add to group
    global_layout.addWidget(error_reporting_cb)
    layout.addWidget(global_group)

    # Keyboard Shortcuts section
    shortcuts_group = QGroupBox("Keyboard Shortcuts")
    shortcuts_group.setStyleSheet(get_groupbox_style())
    shortcuts_group.setMinimumHeight(100)
    shortcuts_layout = QHBoxLayout(shortcuts_group)
    shortcuts_layout.setSpacing(16)

    hint_caption_style = (
        f"color: {colors['text_muted']}; font-size: 11px; margin-top: 2px;"
    )

    def _example_shortcut(letter: str) -> str:
        if is_mac:
            return f"\u2318\u2325{letter}"  # Cmd+Option, e.g. macOS convention
        return f"Ctrl+Alt+{letter}"

    def _make_shortcut_box(title, settings_key, caption_text):
        box = QGroupBox(title)
        box.setStyleSheet(get_groupbox_style())
        box_layout = QVBoxLayout(box)
        box_layout.setSpacing(6)

        field_row = QHBoxLayout()
        field_row.setSpacing(6)

        edit = QKeySequenceEdit()
        edit.setStyleSheet(get_input_style())
        existing = settings.get(settings_key, "")
        if existing:
            edit.setKeySequence(QKeySequence.fromString(existing))

        clear_btn = QToolButton()
        clear_btn.setText("\u2715")
        clear_btn.setAutoRaise(True)
        clear_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        clear_btn.setToolTip("Clear shortcut")
        clear_btn.setStyleSheet(f"""
            QToolButton {{
                color: {colors['text_muted']};
                font-size: 11px;
                padding: 2px;
            }}
            QToolButton:hover {{
                color: {colors['text_primary']};
            }}
        """)

        def _update_clear_visibility():
            clear_btn.setVisible(not edit.keySequence().isEmpty())

        clear_btn.clicked.connect(edit.clear)
        edit.keySequenceChanged.connect(_update_clear_visibility)
        _update_clear_visibility()

        field_row.addWidget(edit, 1)
        field_row.addWidget(clear_btn)
        box_layout.addLayout(field_row)

        caption = QLabel(caption_text)
        caption.setWordWrap(True)
        caption.setStyleSheet(hint_caption_style)
        box_layout.addWidget(caption)

        return box, edit

    update_box, update_shortcut_edit = _make_shortcut_box(
        "Update Decks",
        "shortcut_update_decks",
        f"Two modifiers minimum, e.g. {_example_shortcut('U')}.",
    )
    bulk_box, bulk_shortcut_edit = _make_shortcut_box(
        "Bulk Suggest",
        "shortcut_bulk_suggest",
        f"Two modifiers minimum, e.g. {_example_shortcut('B')}.",
    )

    # Shortcuts container
    shortcuts_container = QWidget()
    shortcuts_row = QHBoxLayout(shortcuts_container)
    shortcuts_row.setContentsMargins(0, 0, 0, 0)
    shortcuts_row.setSpacing(12)
    shortcuts_row.addWidget(update_box, 1)
    shortcuts_row.addWidget(bulk_box, 1)
    layout.addWidget(shortcuts_container)

    # Media and Statistics container
    media_stats_container = QWidget()
    media_stats_layout = QHBoxLayout(media_stats_container)
    media_stats_layout.setContentsMargins(0, 0, 0, 0)
    media_stats_layout.setSpacing(6)

    # Media groupbox
    media_group = QGroupBox("Media Settings")
    media_group.setStyleSheet(get_groupbox_style())
    media_group.setSizePolicy(
        QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred
    )
    media_layout = QVBoxLayout(media_group)
    media_layout.setContentsMargins(6, 6, 6, 6)
    media_layout.setSpacing(6)

    media_import_button = QPushButton("Import Media from Folder")
    media_import_button.setStyleSheet(get_button_style("neutral", "small"))
    media_import_button.setSizePolicy(
        QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed
    )
    media_import_button.clicked.connect(on_media_btn)
    media_layout.addWidget(media_import_button)

    media_info_label = QLabel(
        "Import media files from a folder into your Anki collection."
    )
    media_info_label.setWordWrap(True)
    media_info_label.setStyleSheet(hint_caption_style)
    media_info_label.setSizePolicy(
        QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred
    )
    media_layout.addWidget(media_info_label)

    media_stats_layout.addWidget(media_group, 1)
    layout.addWidget(media_stats_container)

    # Buttons
    button_layout = QHBoxLayout()
    button_layout.setContentsMargins(0, 0, 0, 0)
    button_layout.setSpacing(8)

    cancel_button = QPushButton("Cancel")
    cancel_button.setStyleSheet(get_button_style("neutral"))
    cancel_button.clicked.connect(dialog.reject)

    save_button = QPushButton("Save Settings")
    save_button.setStyleSheet(get_button_style("success"))

    def save_global_settings():
        # Validate shortcuts before saving
        update_seq = update_shortcut_edit.keySequence()
        bulk_seq = bulk_shortcut_edit.keySequence()

        # Update Decks (main window context)
        result = validate_shortcut(update_seq, Context.MAIN_WINDOW)
        if not result.is_valid:
            showInfo(result.message, parent=dialog)
            return
        if result.severity == Severity.WARNING:
            if not askUser(result.message, parent=dialog, title="Shortcut Conflict"):
                return

        # Bulk Suggest (browser context)
        result = validate_shortcut(bulk_seq, Context.BROWSER)
        if not result.is_valid:
            showInfo(result.message, parent=dialog)
            return
        if result.severity == Severity.WARNING:
            if not askUser(result.message, parent=dialog, title="Shortcut Conflict"):
                return

        settings_updates = {
            "preserve_deck_structure": True,
            "pull_on_startup": pull_on_startup_cb.isChecked(),
            "suspend_new_cards": suspend_new_cards_cb.isChecked(),
            "auto_move_cards": move_cards_cb.isChecked(),
            "keep_empty_subdecks": keep_empty_subdecks_cb.isChecked(),
            "remember_suggest_state_between_sessions": (
                remember_suggest_state_cb.isChecked()
            ),
            "error_reporting_enabled": error_reporting_cb.isChecked(),
            "show_review_status_badge": review_badge_cb.isChecked(),
            "shortcut_update_decks": (
                update_seq.toString() if not update_seq.isEmpty() else ""
            ),
            "shortcut_bulk_suggest": (
                bulk_seq.toString() if not bulk_seq.isEmpty() else ""
            ),
        }
        try:
            _apply_global_settings(settings_updates)
        except (config_manager.NoActiveProfileError, OSError) as exc:
            logger.warning("Failed to save global settings: %s", exc)
            showInfo(f"Could not save settings: {exc}", parent=dialog)
            return
        # Apply telemetry setting immediately
        try:
            init_sentry()
        except Exception:
            pass
        showInfo("Settings saved! Changes will apply on the next sync.", parent=dialog)
        dialog.accept()

    save_button.clicked.connect(save_global_settings)

    button_layout.addWidget(cancel_button)
    button_layout.addWidget(save_button)
    layout.addLayout(button_layout)

    dialog.exec()


def on_push_all_stats_action():
    token = auth_manager.get_token()
    if not token:
        return
    from .api_client import api_client

    check = api_client.post_empty("/CheckUserToken")
    if check.status_code != 200 or check.text != "true":
        if check.status_code != 401:
            auth_manager.handle_auth_failure()
        return

    decks = DeckManager()
    shared = [
        deck_hash
        for deck_hash, details in decks
        if details.get("stats_enabled", False)
        and consent.has_granted_consent(deck_hash)
    ]

    if not shared:
        showInfo(
            "No decks are set to share review data.\n\n"
            "Enable it per deck under Manage Subscriptions -> Configure -> "
            "Review data.",
            parent=mw,
        )
        return

    for deck_hash in shared:
        rh = ReviewHistory(deck_hash)
        op = QueryOp(
            parent=mw,
            op=lambda _, rh=rh: rh.upload_review_history(0),
            success=lambda done, deck_hash=deck_hash: on_stats_upload_done(
                done, deck_hash
            ),
        )
        op.with_progress("Uploading Review History...").run_in_background()


def open_community_site():
    webbrowser.open("https://discord.gg/9x4DRxzqwM")


def open_support_site():
    rated_dialog = RateAddonDialog(mw)
    result = rated_dialog.exec()


def open_website():
    webbrowser.open("https://www.ankicollab.com/")


def on_login_manager_btn():
    if auth_manager.has_stored_token():
        force_logout(False)
        showInfo(
            "You've been logged out successfully.\n\nYour subscriptions are still saved locally."
        )
    else:
        # Show Login Dialog
        dialog = LoginDialog(mw)
        result = dialog.exec()
        if auth_manager.has_stored_token():  # Verify login status *after* dialog closes
            showInfo("Welcome back! You're now logged in.")
            update_ui_for_login_state()  # Update UI after successful login
            refresh_note_status_record()


def _on_profile_changed_for_default_config(_profile_name):
    """Seed the newly opened profile's defaults."""
    store_default_config()


def _on_profile_changed_for_ui_update(_profile_name):
    """Update the UI when a new profile is opened."""
    update_ui_for_login_state()


def store_default_config():
    """Ensure the active profile's config has every default key.

    Does nothing when no profile is open: the add-on is imported before a
    profile is chosen, so there is nothing to write to yet. The listener
    registered in menu_init() re-runs this once a profile opens.
    """
    if config_manager.current_profile_name() is None:
        return

    stored = config_manager.get_stored_config()
    auth = config_manager.get_auth()
    is_new_profile = not stored and not auth

    config = stored if isinstance(stored, dict) else {}

    updated = False
    if not isinstance(config.get("settings"), dict):
        config["settings"] = {}
        updated = True

    defaults = {
        "pull_on_startup": is_new_profile,
        "suspend_new_cards": False,
        "auto_move_cards": False,  # Note: Action text is "Do not move", so False means "Do move"
        "keep_empty_subdecks": False,
        "rated_addon": False,
        "last_ratepls": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
        "pull_counter": 0,
        "push_counter": 0,
        # Add Cards: Suggest on AnkiCollab checkbox
        "remember_suggest_state_between_sessions": False,
        "suggest_on_ankicollab_last_state": False,
        # Error reporting (Sentry)
        "error_reporting_enabled": False,
        # Review screen: label showing whether the card is on AnkiCollab
        "show_review_status_badge": False,
        # "My Impact": gates only the once-a-day post-sync line; the menu view is always available.
        "impact_nudge_enabled": True,
        "last_impact_nudge": "",
    }

    settings = config["settings"]
    for key, value in defaults.items():
        if key not in settings:
            settings[key] = value
            updated = True

    if updated:
        config_manager.write_config(config)


def update_ui_for_login_state():
    logged_in = auth_manager.has_stored_token()
    config = config_manager.get_config()
    settings = config.get("settings", {})

    # Update Menu Items Visibility
    edit_list_action.setVisible(logged_in)
    push_deck_action.setVisible(logged_in)
    pull_changes_action.setVisible(logged_in)
    general_settings_action.setVisible(logged_in)
    set_notification_visibility(logged_in)
    set_impact_visibility(logged_in)

    login_manager_action.setText("Logout" if logged_in else "Login")

    # Update Hooks
    update_hooks_for_login_state(logged_in)

    # Ensure menu bar is updated if actions were added/removed/hidden
    # This might not be strictly necessary if only visibility changes, but can help
    mw.form.menubar.repaint()

    if logged_in:
        refresh_notifications()


def _apply_shortcut_hint():
    # Append the configured shortcut in native format to the Update Decks action text.
    config = config_manager.get_config()
    settings = config.get("settings", {})
    raw = settings.get("shortcut_update_decks", "")
    if not raw:
        return
    seq = QKeySequence.fromString(raw)
    if seq.isEmpty():
        return
    display = seq.toString(QKeySequence.SequenceFormat.NativeText)
    if not display:
        return
    # Strip any existing shortcut hint before appending
    label = pull_changes_action.text().split("\t")[0]
    pull_changes_action.setText(f"{label}\t{display}")


def menu_init():
    # The add-on loads before a profile is chosen, so the defaults cannot be
    # stored until one opens.
    config_manager.add_profile_changed_listener(_on_profile_changed_for_default_config)
    config_manager.add_profile_changed_listener(_on_profile_changed_for_ui_update)
    store_default_config()

    mw.form.menubar.addMenu(collab_menu)

    # Show the configured shortcut hint in the menu item label
    _apply_shortcut_hint()

    collab_menu.addAction(pull_changes_action)
    collab_menu.addSeparator()
    collab_menu.addAction(edit_list_action)
    collab_menu.addAction(push_deck_action)
    collab_menu.addSeparator()
    init_notification_center(collab_menu)
    init_impact_menu(collab_menu)
    collab_menu.addAction(general_settings_action)
    collab_menu.addAction(login_manager_action)
    collab_menu.addMenu(links_menu)
    collab_menu.addSeparator()

    links_menu.addAction(community_action)
    links_menu.addAction(website_action)
    links_menu.addAction(donation_action)  # Review link

    edit_list_action.triggered.connect(on_edit_list)
    general_settings_action.triggered.connect(
        lambda: show_global_settings_dialog(parent_dialog=mw)
    )
    push_deck_action.triggered.connect(on_push_deck_action)
    pull_changes_action.triggered.connect(async_update)
    website_action.triggered.connect(open_website)
    donation_action.triggered.connect(open_support_site)
    community_action.triggered.connect(open_community_site)
    login_manager_action.triggered.connect(on_login_manager_btn)

    from aqt import gui_hooks

    gui_hooks.main_window_did_init.append(update_ui_for_login_state)
