"""Shows in the Browser and the reviewer whether a note is on AnkiCollab.

Everything here reads the local note record in ``note_status``, so nothing
asks the server while browsing or reviewing:

* an "AnkiCollab" column in the Browser,
* ``ankicollab:yes``, ``ankicollab:no``, ``ankicollab:deleted`` and
  ``ankicollab:unknown`` search terms, which are swapped for the matching
  note ids before Anki runs the search, so they combine with ``-``, ``OR``
  and every other search term,
* an optional badge on the card during review.

A note's status comes from its first card's deck, the same as the editor
buttons. Notes outside a subscribed deck have no status.
"""

from __future__ import annotations

import html
import re
from types import SimpleNamespace
from typing import Dict, Iterable, List, Optional, Tuple

from aqt import gui_hooks, mw

from . import config_manager, note_status
from .note_status import NoteStatus
from .utils import get_deck_hash_from_card, get_logger

logger = get_logger("ankicollab.collab_status_view")

COLUMN_KEY = "ankicollab_status"
BADGE_SETTING = "show_review_status_badge"

_CELL_TEXT = {
    NoteStatus.ON_COLLAB: "Yes",
    NoteStatus.NOT_ON_COLLAB: "No",
    NoteStatus.DELETED: "Deleted",
    NoteStatus.UNKNOWN: "Unknown",
}

_SEARCH_VALUES = {
    "yes": NoteStatus.ON_COLLAB,
    "no": NoteStatus.NOT_ON_COLLAB,
    "deleted": NoteStatus.DELETED,
    "unknown": NoteStatus.UNKNOWN,
}

_COLUMN_TOOLTIP = (
    "Whether the note is on AnkiCollab, as of your last update. Blank for "
    "notes outside your subscribed decks. Search with ankicollab:yes, "
    "ankicollab:no, ankicollab:deleted or ankicollab:unknown."
)

_BADGE_TEXT = {
    NoteStatus.ON_COLLAB: "On AnkiCollab",
    NoteStatus.NOT_ON_COLLAB: "Not on AnkiCollab",
    NoteStatus.DELETED: "Deleted from AnkiCollab",
}

_REVIEW_KINDS = ("reviewQuestion", "reviewAnswer")

# Only bare terms: Anki keeps "ankicollab:no" as it was typed when it
# normalises the search, and a field search can't contain these characters.
_SEARCH_TERM = re.compile(r"(?<![^\s(\-])ankicollab:([A-Za-z]+)(?![^\s)])", re.I)

# Each note's first card, matching the card the editor buttons use.
_FIRST_CARDS_SQL = (
    "SELECT n.id, n.guid, c.did, c.odid FROM cards c "
    "JOIN notes n ON n.id = c.nid {where} ORDER BY c.nid, c.ord"
)


def _deck_hash(did: int, odid: int, cache: Dict[Tuple[int, int], Optional[str]]):
    key = (did, odid)
    if key not in cache:
        cache[key], _error = get_deck_hash_from_card(
            SimpleNamespace(did=did, odid=odid)
        )
    return cache[key]


def _statuses_for_rows(
    rows: Iterable[Tuple[int, str, int, int]],
) -> Dict[int, NoteStatus]:
    """The status of each note in ``(nid, guid, did, odid)`` rows, ordered so
    each note's first card comes first. Notes outside a subscribed deck are
    left out."""
    store = note_status.CollabNoteStore.for_current_profile()
    if store is None:
        return {}
    decks: Dict[Tuple[int, int], Optional[str]] = {}
    notes: Dict[int, Tuple[str, str]] = {}
    seen = set()
    for nid, guid, did, odid in rows:
        if nid in seen:
            continue
        seen.add(nid)
        deck_hash = _deck_hash(did, odid, decks)
        if deck_hash is not None:
            notes[nid] = (guid, deck_hash)
    statuses = store.statuses(notes.values())
    return {nid: statuses[pair] for nid, pair in notes.items()}


def status_of_note(nid: int) -> Optional[NoteStatus]:
    rows = mw.col.db.all(_FIRST_CARDS_SQL.format(where="WHERE c.nid = ?"), nid)
    return _statuses_for_rows(rows[:1]).get(nid)


# --- Browser column ---


def add_column(columns: dict) -> None:
    from anki.collection import BrowserColumns

    columns[COLUMN_KEY] = BrowserColumns.Column(
        key=COLUMN_KEY,
        cards_mode_label="AnkiCollab",
        notes_mode_label="AnkiCollab",
        sorting_cards=BrowserColumns.SORTING_NONE,
        sorting_notes=BrowserColumns.SORTING_NONE,
        uses_cell_font=False,
        alignment=BrowserColumns.ALIGNMENT_CENTER,
        cards_mode_tooltip=_COLUMN_TOOLTIP,
        notes_mode_tooltip=_COLUMN_TOOLTIP,
    )


def fill_column(item_id: int, is_notes_mode: bool, row, active_columns) -> None:
    try:
        index = list(active_columns).index(COLUMN_KEY)
    except ValueError:
        return
    try:
        nid = (
            item_id
            if is_notes_mode
            else mw.col.db.scalar("SELECT nid FROM cards WHERE id = ?", item_id)
        )
        status = status_of_note(nid) if nid else None
    except Exception as e:
        logger.warning(f"Could not read the AnkiCollab status of a note: {e}")
        status = None
    row.cells[index].text = _CELL_TEXT.get(status, "")


# --- Search ---


def matching_note_ids(wanted: NoteStatus) -> List[int]:
    rows = mw.col.db.all(_FIRST_CARDS_SQL.format(where=""))
    return sorted(
        nid for nid, status in _statuses_for_rows(rows).items() if status is wanted
    )


def rewrite_search(search: str) -> Tuple[str, List[str]]:
    """Swaps each ``ankicollab:`` term for the ids of the notes it matches.

    Returns the new search and any values that weren't recognised, which are
    left in place.
    """
    unknown: List[str] = []
    cache: Dict[NoteStatus, str] = {}

    def replace(match: re.Match) -> str:
        wanted = _SEARCH_VALUES.get(match.group(1).lower())
        if wanted is None:
            unknown.append(match.group(1))
            return match.group(0)
        if wanted not in cache:
            ids = matching_note_ids(wanted)
            # "nid:0" matches nothing, as an empty list would be a syntax error.
            cache[wanted] = "nid:" + (",".join(map(str, ids)) or "0")
        return cache[wanted]

    return _SEARCH_TERM.sub(replace, search), unknown


def on_browser_will_search(context) -> None:
    if "ankicollab:" not in context.search.lower():
        return
    try:
        context.search, unknown = rewrite_search(context.search)
    except Exception as e:
        logger.warning(f"Could not search by AnkiCollab status: {e}")
        return
    if unknown:
        from aqt.utils import tooltip

        tooltip(
            "AnkiCollab searches are ankicollab:yes, ankicollab:no, "
            "ankicollab:deleted and ankicollab:unknown.",
            parent=getattr(context, "browser", None),
        )


# --- Review badge ---


def badge_enabled() -> bool:
    settings = config_manager.get_config().get("settings")
    return isinstance(settings, dict) and bool(settings.get(BADGE_SETTING, False))


def add_review_badge(text: str, card, kind: str) -> str:
    if kind not in _REVIEW_KINDS:
        return text
    try:
        if not badge_enabled():
            return text
        badge = _BADGE_TEXT.get(status_of_note(card.nid))
    except Exception as e:
        logger.warning(f"Could not show the AnkiCollab status of a card: {e}")
        return text
    if badge is None:
        return text
    # Part of the card rather than pinned to the window, so it sits below any
    # bar another add-on pins over the reviewer instead of under it.
    return (
        '<div id="ankicollab-status-badge" style="text-align: right; '
        'margin: 0 0 4px; pointer-events: none;"><span style="display: '
        "inline-block; padding: 1px 8px; border-radius: 9px; "
        "font: 11px/1.5 -apple-system, system-ui, sans-serif; "
        "background: rgba(128, 128, 128, 0.18); color: inherit; "
        f'opacity: 0.75;">{html.escape(badge)}</span></div>' + text
    )


def register_hooks() -> None:
    gui_hooks.browser_did_fetch_columns.append(add_column)
    gui_hooks.browser_did_fetch_row.append(fill_column)
    gui_hooks.browser_will_search.append(on_browser_will_search)
    gui_hooks.card_will_show.append(add_review_badge)
