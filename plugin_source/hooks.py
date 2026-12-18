import sys
import webbrowser
from urllib.parse import urlparse
from aqt import gui_hooks, mw
from aqt.browser import Browser, SidebarTreeView, SidebarItem, SidebarItemType
from anki.decks import DeckId
from anki.notes import NoteId
from aqt.qt import *
from aqt.qt import (
    QAction,
    QMenu,
    QModelIndex,
    QCheckBox,
    QDialogButtonBox,
    QApplication,
    QInputDialog,
    QKeySequence,
)
from aqt.utils import askUser, showInfo
from aqt.operations import QueryOp

import json
from typing import Sequence, List, Tuple, Optional

from . import collab_status_view
from . import config_manager
from . import consent
from . import note_status
from . import startup_sync
from .media_manager import MediaManager  # Import List

from .export_manager import *
from .import_manager import *

from .gear_menu_setup import (
    add_browser_menu_item,
    on_deck_browser_will_show_options_menu,
)
from .dialogs import AddChangelogDialog, ProtectFieldsDialog
from .var_defs import API_BASE_URL, PREFIX_PROTECTED_FIELDS, WEBSITE_BASE_URL

from .auth_manager import auth_manager
from .notifications_center import refresh_notifications, register_sync_refresh_hook
from .utils import (
    DeckManager,
    get_logger,
    get_guids_from_noteids,
    get_deck_hash_from_card,
)
import requests

logger = get_logger("ankicollab.hooks")

added_editor_buttons = []  # Keep track of buttons added to editors
added_addcards_widgets = []  # Keep track of widgets added to AddCards


def add_sidebar_context_menu(
    sidebar: SidebarTreeView, menu: QMenu, item: SidebarItem, index: QModelIndex
) -> None:
    if auth_manager.is_logged_in():
        menu.addSeparator()
        menu.addAction("Add new Changelog", lambda: changelog_context_handler(item))


def changelog_context_handler(item: SidebarItem):
    # Redundant check
    if not auth_manager.is_logged_in():
        return
    if item.item_type == SidebarItemType.DECK:
        selected_did = DeckId(item.id)
        hash_val = get_deck_hash_from_did(selected_did)
        if hash_val is None:
            aqt.utils.tooltip("This deck is not published or not linked.")
            return
        dialog = AddChangelogDialog(hash_val, mw)
        dialog.exec()
    else:
        aqt.utils.tooltip("Please select a deck")


def bulk_suggest_handler(browser: Browser, nids: Sequence[NoteId]) -> None:
    if not auth_manager.is_logged_in():
        showInfo("Please log in to suggest notes.", parent=browser)
        return
    if len(nids) < 2:
        showInfo(
            "Please use the regular suggest button for single notes", parent=browser
        )
        return
    suggest_notes(nids, 9)  # type: ignore


def trigger_bulk_suggest_from_browser(browser: Browser) -> None:
    bulk_suggest_handler(browser, browser.selected_notes())


def remove_notes(nids: Sequence[NoteId], window=None) -> None:
    if not aqt.mw.col:
        return

    if not auth_manager.is_logged_in():
        showInfo(
            "Please log in to remove notes.",
            parent=window if window is not None else mw,
        )
        return

    if not nids:
        return  # Nothing to remove

    # Check if all notes belong to the *same* published deck
    valid_nids = []
    skipped_missing = 0
    for nid in nids:
        note = aqt.mw.col.get_note(nid)
        if not note or not note.cards():
            skipped_missing += 1
            continue
        valid_nids.append(nid)

    if not valid_nids:
        showInfo(
            "The selected note(s) do not belong to a published AnkiCollab deck.",
            parent=window if window is not None else mw,
        )
        return

    first_note_card = aqt.mw.col.get_note(valid_nids[0]).cards()[0]
    deckHash, error = get_deck_hash_from_card(first_note_card)

    if deckHash is None:
        showInfo(
            error
            or "The selected note(s) do not belong to a published AnkiCollab deck.",
            parent=window if window is not None else mw,
        )
        return

    for nid in valid_nids[
        1:
    ]:  # Check subsequent notes against the first one's deck hash
        note = aqt.mw.col.get_note(nid)
        current_hash, _ = get_deck_hash_from_card(note.cards()[0])
        if current_hash != deckHash:
            showInfo(
                "Please only select cards from the same published deck.",
                parent=window if window is not None else mw,
            )
            return

    guids = get_guids_from_noteids(logger, valid_nids)
    if not guids:
        showInfo(
            "Could not retrieve unique identifiers for the selected notes.",
            parent=window if window is not None else mw,
        )
        return

    rationale, commit_text, _ = get_commit_info(11, parent=window)
    if rationale is None:
        return  # User cancelled

    payload = {
        "remote_deck": deckHash,
        "note_guids": guids,
        "commit_text": commit_text,
        "force_overwrite": False,  # not implemented on the backend yet so we pass false welp
    }

    # TODO: Background threading
    try:
        from .api_client import api_client

        response = api_client.post_json("/requestRemoval", payload, timeout=30)
        response.raise_for_status()
        logger.debug(f"Removal request response: {response.text}")
        if askUser(
            f"Successfully requested removal of {len(valid_nids)} note(s) from AnkiCollab.\nDo you want to delete them locally now?",
            parent=window if window is not None else mw,
        ):
            delete_notes(valid_nids)
    except requests.exceptions.RequestException as e:
        showInfo(
            f"Error requesting note removal: {e}",
            parent=window if window is not None else mw,
        )
        logger.exception("Removal request failed")
        try:
            import sentry_sdk

            sentry_sdk.capture_exception(e)
        except Exception:
            pass
    except Exception as e:
        showInfo(
            f"An unexpected error occurred: {e}",
            parent=window if window is not None else mw,
        )
        logger.exception("Unexpected error during removal request")
        try:
            import sentry_sdk

            sentry_sdk.capture_exception(e)
        except Exception:
            pass


def request_note_removal(browser: Browser, nids: Sequence[NoteId]) -> None:
    # Guard is inside remove_notes
    if len(nids) < 1:
        showInfo("Please select at least one note to remove.", parent=browser)
        return
    remove_notes(nids, browser)


def protect_fields_handler(browser: Browser, nids: Sequence[NoteId]) -> None:
    """Handler for protecting fields of selected notes using tags."""
    if not nids:
        showInfo("Please select at least one note.", parent=browser)
        return

    # Get the note types (mids) of selected notes
    mids = set()
    for nid in nids:
        note = aqt.mw.col.get_note(nid)  # type: ignore
        if note:
            mids.add(note.mid)

    if len(mids) != 1:
        showInfo(
            "Please select notes of only one note type.",
            parent=browser,
        )
        return

    # Get field names from the first note
    first_note = aqt.mw.col.get_note(nids[0])  # type: ignore
    field_names = list(first_note.keys())

    # Get currently protected fields from tags (for single note selection)
    current_protected = []
    if len(nids) == 1:
        current_protected = _get_protected_fields_from_tags(first_note)

    # Show dialog
    dialog = ProtectFieldsDialog(field_names, current_protected, parent=browser)
    if dialog.exec() != QDialog.DialogCode.Accepted:
        return

    result = dialog.get_selected_fields()
    if result is None:
        return

    selected_fields, protect_tags = result

    # Determine which tags to apply
    new_protect_tags = []

    if selected_fields:
        if set(selected_fields) == set(field_names):
            # All fields selected - use the All tag
            new_protect_tags.append(f"{PREFIX_PROTECTED_FIELDS}::All")
        else:
            # Individual fields - create tag for each
            for field in selected_fields:
                # Replace spaces with underscores (spaces not allowed in tags)
                safe_field = field.replace(" ", "_")
                new_protect_tags.append(f"{PREFIX_PROTECTED_FIELDS}::{safe_field}")

    if protect_tags:
        new_protect_tags.append(f"{PREFIX_PROTECTED_FIELDS}::Tags")

    def update_notes_task():
        """Background task to update note tags."""

        if not aqt.mw.col:
            return  # pointless, but to silence the static python analyzer

        protect_exact_lower = PREFIX_PROTECTED_FIELDS.lower()
        protect_sub_lower = f"{protect_exact_lower}::"
        notes = [aqt.mw.col.get_note(nid) for nid in nids]
        for note in notes:
            # Remove existing protection tags (without clobbering unrelated AnkiCollab_Protect_* user tags)
            note.tags = [
                tag
                for tag in note.tags
                if not (
                    tag.lower() == protect_exact_lower
                    or tag.lower().startswith(protect_sub_lower)
                )
            ]
            # Add new protection tags
            note.tags.extend(new_protect_tags)

        # Update notes with undo support
        undo_id = aqt.mw.col.add_custom_undo_entry("Protect fields of note(s)")
        aqt.mw.col.update_notes(notes)
        aqt.mw.col.merge_undo_entries(undo_id)

    def on_done(future):
        """Callback when task completes."""
        try:
            future.result()
        except Exception as e:
            showInfo(f"Error updating notes: {e}", parent=browser)
            logger.exception("Error protecting fields")
            return

        aqt.mw.update_undo_actions()
        browser.table.reset()

        if new_protect_tags:
            aqt.utils.tooltip(
                f"Protected {len(new_protect_tags)} field(s)/tag(s) on {len(nids)} note(s)"
            )
        else:
            aqt.utils.tooltip(f"Removed field protection from {len(nids)} note(s)")

        logger.info(
            f"Updated protection tags for {len(nids)} notes: {new_protect_tags}"
        )

    aqt.mw.taskman.with_progress(
        task=update_notes_task,
        on_done=on_done,
        label="Updating field protection tags",
    )


def _get_protected_fields_from_tags(note) -> List[str]:
    """Extract currently protected field names from note tags."""
    protected = []
    prefix_lower = PREFIX_PROTECTED_FIELDS.lower()

    for tag in note.tags:
        tag_lower = tag.lower()
        if tag_lower.startswith(prefix_lower + "::"):
            # Extract the field name part
            field_part = tag[
                len(PREFIX_PROTECTED_FIELDS) + 2 :
            ]  # Skip "AnkiCollab_Protect::"
            if not field_part:
                continue
            if field_part.lower() == "all":
                # If "All" tag exists, return all field names
                return list(note.keys()) + ["Tags"]
            elif field_part.lower() == "tags":
                protected.append("Tags")
            else:
                # Convert underscores back to spaces for display
                protected.append(field_part.replace("_", " "))

    return protected


def context_menu_bulk_suggest(browser: Browser, context_menu: QMenu) -> None:
    if not aqt.mw.col:
        return  # pointless, but to silence the static python analyzer

    if not auth_manager.is_logged_in():
        return  # Don't add menu items if not logged in

    selected_nids = browser.selected_notes()
    if not selected_nids:
        return  # Don't add if no notes selected

    # Build bulk-suggest label with shortcut hint if configured
    bulk_label = "AnkiCollab: Bulk suggest notes"
    bulk_shortcut = _shortcut_display(SHORTCUT_BULK_SUGGEST)
    if bulk_shortcut:
        bulk_label += "\t" + bulk_shortcut

    context_menu.addSeparator()
    context_menu.addAction(
        bulk_label,
        lambda: bulk_suggest_handler(browser, nids=selected_nids),
    )
    context_menu.addAction(
        "AnkiCollab: Request note removal",
        lambda: request_note_removal(browser, nids=selected_nids),
    )
    context_menu.addAction(
        "AnkiCollab: Protect fields of note(s)",
        lambda: protect_fields_handler(browser, nids=selected_nids),
    )

    # Conditionally add note link creation if deck is subscribed and linked to one or more base decks
    try:
        first_note = aqt.mw.col.get_note(selected_nids[0])
        if first_note and first_note.cards():
            subscriber_hash, _ = get_deck_hash_from_card(first_note.cards()[0])
            if subscriber_hash:
                linked_hashes = _get_linked_base_hashes(subscriber_hash)
                if linked_hashes:
                    # Ensure all selected notes are from this same deck
                    same_deck = True
                    for nid in selected_nids[1:]:
                        note = aqt.mw.col.get_note(nid)
                        if not note or not note.cards():
                            continue
                        note_hash, _ = get_deck_hash_from_card(note.cards()[0])
                        if note_hash != subscriber_hash:
                            same_deck = False
                            break
                    if same_deck:
                        context_menu.addAction(
                            "AnkiCollab: Create note link(s)",
                            lambda: create_note_links_handler(
                                browser, selected_nids, subscriber_hash
                            ),
                        )
    except Exception:
        pass


def add_browser_bulk_suggest_action(browser: Browser) -> None:
    shortcut_str = _get_shortcut(SHORTCUT_BULK_SUGGEST)
    shortcut_display = _shortcut_display(SHORTCUT_BULK_SUGGEST)
    label = "AnkiCollab: Bulk suggest notes"
    if shortcut_display:
        label += "\t" + shortcut_display

    action = QAction(label, browser)
    if shortcut_str:
        seq = QKeySequence.fromString(shortcut_str)
        if not seq.isEmpty():
            action.setShortcut(seq)
            action.setShortcutContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
    action.triggered.connect(lambda: trigger_bulk_suggest_from_browser(browser))
    browser.form.menu_Notes.addAction(action)


def create_note_links_handler(
    browser: Browser,
    nids: Sequence[NoteId],
    subscriber_hash: str,
    base_hash: Optional[str] = None,
) -> None:
    if not auth_manager.is_logged_in():
        showInfo("Please log in to link notes.", parent=browser)
        return
    if not nids:
        showInfo("Please select at least one note.", parent=browser)
        return

    # Validate all notes belong to the subscriber deck
    for nid in nids:
        note = aqt.mw.col.get_note(nid)  # type: ignore
        if not note or not note.cards():
            continue
        note_hash, _ = get_deck_hash_from_card(note.cards()[0])
        if note_hash != subscriber_hash:
            showInfo(
                "Please select notes from the same subscribed deck.", parent=browser
            )
            return

    # Resolve base deck hash if not provided, allowing multiple linked base decks
    if base_hash is None:
        linked_hashes = _get_linked_base_hashes(subscriber_hash)
        if not linked_hashes:
            showInfo(
                "This subscribed deck has no linked base decks configured.",
                parent=browser,
            )
            return
        if len(linked_hashes) == 1:
            base_hash = linked_hashes[0]
        else:
            # Ask the user to pick which base deck these notes belong to
            label = (
                "Multiple base decks are linked to this deck.\n\n"
                "Select the base deck that contains ALL of the selected notes to avoid partial linking mistakes.\n"
                "Do not pick a deck if only some of these notes belong to it."
            )
            base_hash, ok = QInputDialog.getItem(
                browser,
                "Select Base Deck for Note Links",
                label,
                linked_hashes,
                0,
                False,
            )
            if not ok or not base_hash:
                return

    guids = get_guids_from_noteids(logger, nids)
    if not guids:
        showInfo("Could not retrieve note GUIDs.", parent=browser)
        return

    token = auth_manager.get_token()
    if not token:
        showInfo("You're not logged in.", parent=browser)
        return

    def _op(_: object):
        from .api_client import api_client

        payload = {
            "subscriber_deck_hash": subscriber_hash,
            "base_deck_hash": base_hash,
            "note_guids": guids,
        }
        try:
            resp = api_client.post_json("/CreateNewNoteLink", payload, timeout=30)
            return resp.status_code, resp.text
        except Exception as e:
            return -1, str(e)

    def _on_success(result):
        status, text = result
        if status == 200:
            # Expecting a JSON string like: {"linked": <usize>, "skipped": [guid, ...]}
            linked = 0
            skipped = []
            try:
                payload = json.loads(text or "{}")
                linked = int(payload.get("linked", 0))
                skipped = payload.get("skipped", []) or []
            except Exception:
                # Fallback if server returned plain text
                pass

            if linked or skipped:
                if skipped:
                    skipped_list = ", ".join(map(str, skipped))
                    showInfo(
                        f"Linked {linked} note(s). Skipped {len(skipped)} note(s):\n{skipped_list}",
                        parent=browser,
                    )
                    # Offer to show skipped notes in the Browser
                    if askUser("Open skipped notes in Browser?", parent=browser):
                        nids = []
                        for g in skipped:
                            try:
                                nid = get_note_id_from_guid(g)
                                if nid:
                                    nids.append(nid)
                            except Exception:
                                continue
                        if nids:
                            open_browser_with_nids(nids)
                        else:
                            showInfo(
                                "Could not find the skipped notes locally.",
                                parent=browser,
                            )
                else:
                    showInfo(f"Linked {linked} note(s) successfully.", parent=browser)
                return
            # If we couldn't parse, just show generic success
            showInfo("Note link(s) created.", parent=browser)
        elif status == 403 or (text or "").upper().find("FORBIDDEN") != -1:
            showInfo(
                "Forbidden: you don't have permission to link these notes.",
                parent=browser,
            )
        elif status == -1:
            showInfo(
                f"Network error while creating note link(s):\n{text}", parent=browser
            )
        else:
            showInfo(
                f"Failed to create note link(s) (status {status}).\n{text}",
                parent=browser,
            )

    QueryOp(parent=browser, op=_op, success=_on_success).with_progress(
        "Creating note link(s)..."
    ).run_in_background()


def _get_linked_base_hashes(subscriber_hash: str) -> List[str]:
    """Return list of linked base deck hashes for a subscribed deck.
    Migrates old single-value config (linked_deck_hash) to a list (linked_deck_hashes) on read.
    """
    try:
        strings_data = config_manager.get_stored_config()
        details = strings_data.get(subscriber_hash)
        if not isinstance(details, dict):
            return []
        hashes = details.get("linked_deck_hashes")
        if isinstance(hashes, list) and hashes:
            return [str(h) for h in hashes if h]
        # Fallback to migrate from legacy single hash
        legacy = details.get("linked_deck_hash")
        if isinstance(legacy, str) and legacy:
            details["linked_deck_hashes"] = [legacy]
            # Optionally remove legacy key to avoid confusion
            try:
                del details["linked_deck_hash"]
            except Exception:
                pass
            config_manager.write_config(strings_data)
            return [legacy]
        return []
    except Exception:
        return []


def _open_note_on_ankicollab(note_id: NoteId, editor=None) -> None:
    note = mw.col.get_note(note_id)  # type: ignore
    if not note or not note.cards():
        showInfo(
            "Could not find the note or its cards.",
            parent=editor.parentWindow if editor and editor.parentWindow else mw,
        )
        return
    note_guid = get_note_guid_from_id(note_id)
    card = note.cards()[0]
    deck_hash, error = get_deck_hash_from_card(card)

    if deck_hash is None:
        aqt.utils.showInfo(
            error or "Cannot find the Cloud Deck for these notes.",
            parent=editor.parentWindow if editor and editor.parentWindow else mw,
        )
        return

    payload = {
        "deck_hash": deck_hash,
        "guid": note_guid,
    }

    from .api_client import api_client

    response = api_client.post_json("/ResolveNoteReview", payload, timeout=30)
    response.raise_for_status()

    target_url = response.json()["url"]
    parsed = urlparse(target_url) if isinstance(target_url, str) else None
    trusted_parsed = urlparse(WEBSITE_BASE_URL)
    trusted_host = trusted_parsed.netloc.lower()
    allowed_schemes = (
        ("https",) if trusted_parsed.scheme.lower() == "https" else ("http", "https")
    )
    if (
        not parsed
        or parsed.scheme.lower() not in allowed_schemes
        or not parsed.netloc
        or (
            parsed.netloc.lower() != trusted_host
            and not parsed.netloc.lower().endswith("." + trusted_host)
        )
    ):
        logger.warning(f"Blocked untrusted review URL: {target_url}")
        return
    webbrowser.open(target_url)


def _suggest_from_editor(editor) -> None:
    note = getattr(editor, "note", None)
    if note is None or not note.id:
        return
    try:
        status = _note_status_for_editor(note)
    except Exception as e:
        logger.warning(f"Could not read the AnkiCollab status of a note: {e}")
        status = None
    rationale = 6 if status is note_status.NoteStatus.NOT_ON_COLLAB else 2
    suggest_notes([note.id], rationale, editor=editor)


def init_editor_card(buttons: List[str], editor):
    if not auth_manager.is_logged_in():
        return

    # Avoid duplicates in the "Add" Window
    if isinstance(editor.parentWindow, aqt.addcards.AddCards):  # type: ignore
        return

    b = editor.addButton(
        icon=None,
        cmd="AnkiCollab_Suggestion",
        func=lambda editor=editor: _suggest_from_editor(editor),
        tip=_SUGGEST_CHANGES_TIP,
        label=_SUGGEST_CHANGES_LABEL,
        id=_SUGGEST_BUTTON_ID,
        keys=None,
        disables=False,
    )

    b2 = editor.addButton(
        icon=None,
        cmd="AnkiCollab_OpenNote",
        func=lambda editor=editor: _open_note_on_ankicollab(
            editor.note.id, editor=editor
        ),
        tip=_OPEN_NOTE_TIP,
        label="AC: ↗ Open",
        id=_OPEN_BUTTON_ID,
        keys=None,
        disables=False,
    )

    buttons.append(b)
    buttons.append(b2)


_SUGGEST_BUTTON_ID = "ankicollab-suggest"
_OPEN_BUTTON_ID = "ankicollab-open"
_SUGGEST_CHANGES_LABEL = "AC: Suggest changes"
_SUGGEST_CHANGES_TIP = "AnkiCollab: Suggest changes for this note"
_OPEN_NOTE_TIP = "AnkiCollab: Open this note on the website"

# (suggest label, suggest tip, suggest enabled, open tip, open enabled).
# An unknown status keeps the buttons as they were before the record existed.
_DEFAULT_BUTTON_STATE = (
    _SUGGEST_CHANGES_LABEL,
    _SUGGEST_CHANGES_TIP,
    True,
    _OPEN_NOTE_TIP,
    True,
)
# A note outside every subscribed deck can be neither suggested nor opened
_NOT_IN_SUBSCRIBED_DECK = "not_in_subscribed_deck"
_NOT_IN_SUBSCRIBED_DECK_TIP = (
    "AnkiCollab: This note isn't in a deck you're subscribed to"
)

_BUTTON_STATES = {
    note_status.NoteStatus.NOT_ON_COLLAB: (
        "AC: Suggest new note",
        "AnkiCollab: This note isn't on AnkiCollab yet. Suggest it as a new note",
        True,
        "AnkiCollab: This note isn't on AnkiCollab yet",
        False,
    ),
    note_status.NoteStatus.DELETED: (
        _SUGGEST_CHANGES_LABEL,
        "AnkiCollab: This note was deleted from the deck on AnkiCollab",
        False,
        "AnkiCollab: This note was deleted from the deck on AnkiCollab",
        False,
    ),
    _NOT_IN_SUBSCRIBED_DECK: (
        _SUGGEST_CHANGES_LABEL,
        _NOT_IN_SUBSCRIBED_DECK_TIP,
        False,
        _NOT_IN_SUBSCRIBED_DECK_TIP,
        False,
    ),
}


def _set_editor_button(editor, button_id: str, label, tip: str, enabled: bool):
    # The editor adds its toolbar buttons after the first note has loaded, so
    # keep looking for the button for up to 2 seconds before giving up.
    # A per-button generation counter keeps a late retry from overwriting a
    # newer note's state.
    script = (
        "var id = %s;"
        " var g = (window._acBtnGen = window._acBtnGen || {});"
        " var gen = (g[id] = (g[id] || 0) + 1);"
        " (function apply(tries) {"
        " if (g[id] !== gen) return;"
        " var b = document.getElementById(id);"
        " if (!b) { if (tries > 0) setTimeout(function () { apply(tries - 1); }, 100); return; }"
        "%s b.title = %s; b.disabled = %s;"
        " })(20);"
        % (
            json.dumps(button_id),
            f" b.textContent = {json.dumps(label)};" if label is not None else "",
            json.dumps(tip),
            "false" if enabled else "true",
        )
    )
    editor.web.eval(f"(function () {{ {script} }})();")


def _note_status_for_editor(note):
    """The note's ``NoteStatus``, ``_NOT_IN_SUBSCRIBED_DECK``, or ``None``
    when it cannot be told."""
    if note is None or not note.id:
        return None
    cards = note.cards()
    if not cards:
        return None
    store = note_status.CollabNoteStore.for_current_profile()
    if store is None:
        return None
    deck_hash, _error = get_deck_hash_from_card(cards[0])
    if deck_hash is None:
        return _NOT_IN_SUBSCRIBED_DECK
    return store.status(note.guid, deck_hash)


def update_editor_note_status(editor) -> None:
    """Shows on the editor buttons whether the note is already on AnkiCollab.

    The editor is reused for every note opened in the browser, so the buttons
    are set on each load, including back to their default state.
    """
    if getattr(editor, "web", None) is None:
        return
    try:
        status = _note_status_for_editor(getattr(editor, "note", None))
    except Exception as e:
        logger.warning(f"Could not read the AnkiCollab status of a note: {e}")
        status = None

    suggest_label, suggest_tip, suggest_enabled, open_tip, open_enabled = (
        _BUTTON_STATES.get(status, _DEFAULT_BUTTON_STATE)
    )
    _set_editor_button(
        editor, _SUGGEST_BUTTON_ID, suggest_label, suggest_tip, suggest_enabled
    )
    _set_editor_button(editor, _OPEN_BUTTON_ID, None, open_tip, open_enabled)


def refresh_note_status_record() -> None:
    """Fills the note record of subscribed decks that do not have one yet."""
    try:
        store = note_status.CollabNoteStore.for_current_profile()
        if store is None:
            return
        deck_hashes = [deck_hash for deck_hash, _details in DeckManager()]
    except Exception as e:
        logger.warning(f"Could not prepare the AnkiCollab note record: {e}")
        return

    from .api_client import api_client

    def post(endpoint, payload, timeout):
        return api_client.post_json(endpoint, payload, timeout=timeout, auth=True)

    def fill():
        try:
            if not auth_manager.is_logged_in():
                store.forget_decks_except(deck_hashes)
                return
            note_status.fill_missing_decks(store, deck_hashes, post)
        except Exception as e:
            logger.warning(f"Could not fill the AnkiCollab note record: {e}")

    mw.taskman.run_in_background(fill)


def init_add_card(addCardsDialog):
    if not auth_manager.is_logged_in():
        return

    # Avoid adding multiple times if the hook fires unexpectedly often
    if hasattr(addCardsDialog, "ankicollab_suggest_checkbox"):
        return

    cfg = config_manager.get_config()
    settings = cfg.get("settings", {})
    if not isinstance(settings, dict):
        settings = {}
    remember_between_sessions = bool(
        settings.get("remember_suggest_state_between_sessions", False)
    )

    checkbox = QCheckBox("Suggest on AnkiCollab")
    if remember_between_sessions:
        checkbox.setChecked(
            bool(settings.get("suggest_on_ankicollab_last_state", True))
        )
    else:
        checkbox.setChecked(False)

    def _persist_suggest_checkbox_state(checked: bool) -> None:
        # Keep the config read/write localized to this opt-in setting.
        if not remember_between_sessions:
            return
        try:
            current_cfg = config_manager.get_stored_config()
            current_settings = current_cfg.get("settings")
            if not isinstance(current_settings, dict):
                current_settings = {}
                current_cfg["settings"] = current_settings
            current_settings["suggest_on_ankicollab_last_state"] = bool(checked)
            config_manager.write_config(current_cfg)
        except Exception:
            # Never fail UI init due to settings persistence.
            pass

    checkbox.toggled.connect(_persist_suggest_checkbox_state)
    addCardsDialog.ankicollab_suggest_checkbox = (
        checkbox  # Store reference on the dialog instance
    )

    button_box = None
    if hasattr(addCardsDialog.form, "buttonBox"):
        button_box = addCardsDialog.form.buttonBox
    else:
        # Fallback search if needed (less robust)
        for widget in addCardsDialog.findChildren(QDialogButtonBox):
            button_box = widget
            break

    if button_box:
        button_box.layout().insertWidget(0, checkbox)  # Insert at the beginning
        added_addcards_widgets.append(checkbox)  # Store reference if needed later
    else:
        # Fallback: add to the main layout if button box not found
        addCardsDialog.layout().addWidget(checkbox)
        logger.debug(
            "Could not find buttonBox in AddCards dialog, added checkbox to main layout."
        )


def make_new_card(note: NoteId):
    """Called after a note is added via AddCards."""
    # Check if the checkbox exists and is checked
    if not auth_manager.is_logged_in():
        return  # Should not be reachable if checkbox wasn't added, but safe check

    # Access the checkbox via the main window's AddCards instance (if available)
    add_cards_window = getattr(
        mw, "add_cards_dialog", None
    )  # Assuming you store the ref somewhere, or find it
    if not add_cards_window:
        # Try finding the active AddCards window (less reliable)
        for widget in QApplication.topLevelWidgets():
            if isinstance(widget, aqt.addcards.AddCards):  # type: ignore
                add_cards_window = widget
                break

    checkbox = (
        getattr(add_cards_window, "ankicollab_suggest_checkbox", None)
        if add_cards_window
        else None
    )

    if checkbox and checkbox.isChecked():
        # New card rationale
        suggest_notes([note.id], 6, add_cards_window=add_cards_window)  # type: ignore


def request_update(silent) -> None:
    if not auth_manager.has_stored_token():
        if not silent:
            aqt.utils.tooltip("Log in to AnkiCollab to check for updates.")
        return

    handle_pull(None, silent, validate_token=True)


def async_update(silent: bool = False) -> None:
    """Asynchronous update check. This is called when the user clicks the update button."""
    request_update(silent)


def autoUpdate():
    startup_sync.on_profile_opened()


import struct

original_get_image_dimensions_ioe = None
ioe_imghdr = None


def hk_get_image_dimensions(image_path: str) -> Tuple[int, int]:
    global original_get_image_dimensions_ioe
    if image_path.endswith(".webp"):
        height = -1
        width = -1
        with open(image_path, "rb") as fhandle:
            head = fhandle.read(31)
            size = len(head)
            if size >= 12 and head.startswith(b"RIFF") and head[8:12] == b"WEBP":
                if head[12:16] == b"VP8 " and size >= 30:
                    w_raw, h_raw = struct.unpack("<HH", head[26:30])
                    width, height = w_raw & 0x3FFF, h_raw & 0x3FFF
                elif head[12:16] == b"VP8X" and size >= 30:
                    width = struct.unpack("<I", head[24:27] + b"\0")[0] + 1
                    height = struct.unpack("<I", head[27:30] + b"\0")[0] + 1
                elif head[12:16] == b"VP8L" and size >= 25:
                    b = head[21:25]
                    width = (((b[1] & 63) << 8) | b[0]) + 1
                    height = (
                        ((b[3] & 15) << 10) | (b[2] << 2) | ((b[1] & 192) >> 6)
                    ) + 1
                else:
                    raise ValueError("Unsupported WebP file")
                return width, height
    return original_get_image_dimensions_ioe(image_path)  # type: ignore


def patch_image_occlusion_enhanced():
    utils_module = "1374772155.utils"
    add_module = "1374772155.add"
    ioe_utils = sys.modules.get(utils_module)
    ioe_add = sys.modules.get(add_module)
    if ioe_utils is None or ioe_add is None:
        logger.warning("Image Occlusion Enhanced Add-on not loaded, skipping patch.")
        return False
    global original_get_image_dimensions_ioe
    original_get_image_dimensions_ioe = ioe_utils.get_image_dimensions
    ioe_utils.get_image_dimensions = hk_get_image_dimensions  # type: ignore
    ioe_add.get_image_dimensions = hk_get_image_dimensions  # type: ignore
    return True


def retry_pending_erasures():
    """Retry review-data deletions the server has not confirmed yet."""
    try:
        if not consent.pending_erasures():
            return
    except Exception as exc:
        logger.warning(f"AnkiCollab: could not read the erasure queue: {exc}")
        return

    try:
        mw.taskman.run_in_background(consent.flush_pending_erasures)
    except Exception as exc:
        logger.warning(f"AnkiCollab: could not schedule erasure retry: {exc}")


def onProfileLoaded():
    """Called when the Anki profile finishes loading."""
    from . import main

    if not main.media_manager.is_manager_available():  # re-init after profile switching
        main.media_manager = MediaManager(api_base_url=API_BASE_URL, media_folder="")
    assert mw.col is not None
    main.media_manager.set_media_folder(mw.col.media.dir())

    autoUpdate()
    refresh_notifications()
    retry_pending_erasures()
    # Note status record refresh is handled by config_manager's profile_changed listener
    patch_successful = patch_image_occlusion_enhanced()
    logger.info(f"Image Occlusion Enhanced patch: {patch_successful}")


def onProfileWillClose():
    """Called when the Anki profile is about to close."""
    startup_sync.on_profile_will_close()

    import asyncio
    from . import main

    # Create a task to close the media manager
    async def close_media_manager():
        await main.media_manager.close()

    # Run the close operation
    try:
        # Try to get the current event loop
        loop = asyncio.get_running_loop()
        # If we're in an async context, create a task
        loop.create_task(close_media_manager())
    except RuntimeError:
        # No running loop, run synchronously
        asyncio.run(close_media_manager())


def update_hooks_for_login_state(logged_in: bool):
    # placeholder for future use
    pass


# ── Keyboard Shortcuts ────────────────────────────────────────────────

SHORTCUT_UPDATE_DECKS = "update_decks"
SHORTCUT_BULK_SUGGEST = "bulk_suggest"


def _get_shortcut(key: str) -> str:
    """Return the configured shortcut string, or empty if not set."""
    config = config_manager.get_config()
    settings = config.get("settings", {})
    return settings.get(f"shortcut_{key}", "")


def _shortcut_display(key: str) -> str:
    """Return the shortcut in the native platform display format (e.g. ⌃⌥B on macOS), or empty."""
    raw = _get_shortcut(key)
    if not raw:
        return ""
    seq = QKeySequence.fromString(raw)
    if seq.isEmpty():
        return ""
    return seq.toString(QKeySequence.SequenceFormat.NativeText)


def register_update_decks_shortcut() -> None:
    """Register the Update Decks shortcut on the main window."""
    shortcut_str = _get_shortcut(SHORTCUT_UPDATE_DECKS)
    if not shortcut_str:
        return
    seq = QKeySequence.fromString(shortcut_str)
    if seq.isEmpty():
        return
    action = QAction("AnkiCollab: Update Decks", mw)
    action.setShortcut(seq)
    action.setShortcutContext(Qt.ShortcutContext.WindowShortcut)
    action.triggered.connect(lambda: async_update(silent=False))
    mw.addAction(action)


def _on_profile_changed_for_note_status(_profile_name: str) -> None:
    """Refresh the note status record whenever a profile is activated."""
    refresh_note_status_record()


# --- Hook Registration ---
def hooks_init():
    """Registers all hooks. Internal checks within callbacks manage behavior."""
    startup_sync.register_hooks()
    gui_hooks.profile_did_open.append(onProfileLoaded)
    config_manager.add_profile_changed_listener(_on_profile_changed_for_note_status)
    gui_hooks.profile_will_close.append(onProfileWillClose)
    register_sync_refresh_hook()
    register_update_decks_shortcut()

    # Add Cards related
    gui_hooks.add_cards_did_init.append(init_add_card)
    gui_hooks.add_cards_did_add_note.append(make_new_card)

    # Editor related
    gui_hooks.editor_did_init_buttons.append(init_editor_card)
    gui_hooks.editor_did_load_note.append(update_editor_note_status)

    # Browser column, search terms and review badge
    collab_status_view.register_hooks()

    # Browser related
    gui_hooks.deck_browser_will_show_options_menu.append(
        on_deck_browser_will_show_options_menu
    )
    gui_hooks.browser_menus_did_init.append(add_browser_menu_item)
    gui_hooks.browser_menus_did_init.append(add_browser_bulk_suggest_action)

    # Context Menus (callbacks have internal checks)
    gui_hooks.browser_sidebar_will_show_context_menu.append(add_sidebar_context_menu)
    gui_hooks.browser_will_show_context_menu.append(context_menu_bulk_suggest)
