"""Shows in the Browser and the reviewer whether a note is on AnkiCollab.

Everything here reads the local note record in ``note_status``, so nothing
asks the server while browsing or reviewing:

* an "AnkiCollab" column in the Browser,
* ``ankicollab:yes``, ``ankicollab:no``, ``ankicollab:deleted`` and
  ``ankicollab:unknown`` search terms, which are swapped for the matching
  note ids before Anki runs the search, so they combine with ``-``, ``OR``
  and every other search term,
* an optional subtle status label on the card during review.

A note's status comes from its first card's deck, the same as the editor
buttons. Notes outside a subscribed deck have no status.
"""

from __future__ import annotations

import html
from types import SimpleNamespace
from typing import Dict, Iterable, Iterator, List, Optional, Tuple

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
    None: "No",
}

_SORT_RANK = {
    NoteStatus.ON_COLLAB: 0,
    NoteStatus.NOT_ON_COLLAB: 1,
    None: 2,
    NoteStatus.DELETED: 3,
    NoteStatus.UNKNOWN: 4,
}

_SEARCH_VALUES = {
    "yes": NoteStatus.ON_COLLAB,
    "no": NoteStatus.NOT_ON_COLLAB,
    "deleted": NoteStatus.DELETED,
    "unknown": NoteStatus.UNKNOWN,
}

_COLUMN_TOOLTIP = (
    "Whether the note is on AnkiCollab, as of your last update. "
    "Search subscribed decks with ankicollab:yes, ankicollab:no, "
    "ankicollab:deleted or ankicollab:unknown."
)

_BADGE_TEXT = {
    NoteStatus.ON_COLLAB: "On AnkiCollab",
    NoteStatus.NOT_ON_COLLAB: "Not on AnkiCollab",
    NoteStatus.DELETED: "Deleted from AnkiCollab",
}

_BADGE_ICONS = {
    NoteStatus.ON_COLLAB: '<path d="M2.5 6.3 5 8.8 9.5 3.5"/>',
    NoteStatus.NOT_ON_COLLAB: '<circle cx="6" cy="6" r="3.8"/>',
    NoteStatus.DELETED: '<path d="M3.2 3.2 8.8 8.8M8.8 3.2 3.2 8.8"/>',
}

_REVIEW_KINDS = frozenset(("reviewQuestion", "reviewAnswer"))
_SEARCH_PREFIX = "ankicollab:"

# Each note's first card, matching the card the editor buttons use.
_FIRST_CARD_FOR_NOTE_SQL = (
    "SELECT n.guid, c.did, c.odid FROM cards c "
    "JOIN notes n ON n.id = c.nid WHERE c.nid = ? ORDER BY c.ord LIMIT 1"
)
_FIRST_CARD_FOR_CARD_SQL = (
    "SELECT n.guid, c.did, c.odid FROM cards c "
    "JOIN notes n ON n.id = c.nid "
    "WHERE c.nid = (SELECT nid FROM cards WHERE id = ?) ORDER BY c.ord LIMIT 1"
)
_ALL_CARDS_SQL = (
    "SELECT n.id, n.guid, c.did, c.odid FROM cards c "
    "JOIN notes n ON n.id = c.nid ORDER BY c.nid, c.ord"
)
_ALL_CARDS_WITH_CID_SQL = (
    "SELECT c.id, n.id, n.guid, c.did, c.odid FROM cards c "
    "JOIN notes n ON n.id = c.nid ORDER BY c.nid, c.ord"
)


def _deck_hash(
    did: int, odid: int, cache: Dict[Tuple[int, int], Optional[str]]
) -> Optional[str]:
    key = (did, odid)
    if key not in cache:
        cache[key], _error = get_deck_hash_from_card(
            SimpleNamespace(did=did, odid=odid)
        )
    return cache[key]


def _status_for_first_card(
    row: Optional[Tuple[str, int, int]],
) -> Optional[NoteStatus]:
    """Point-lookup status for a single note's first ``(guid, did, odid)`` row."""
    if row is None:
        return None
    guid, did, odid = row
    deck_hash, _error = get_deck_hash_from_card(SimpleNamespace(did=did, odid=odid))
    if deck_hash is None:
        return None
    store = note_status.CollabNoteStore.for_current_profile()
    if store is None:
        return None
    return store.status(guid, deck_hash)


def status_of_note(nid: int) -> Optional[NoteStatus]:
    if not nid or mw is None or mw.col is None or mw.col.db is None:
        return None
    row = mw.col.db.first(_FIRST_CARD_FOR_NOTE_SQL, nid)
    return _status_for_first_card(row)


def status_of_card(cid: int) -> Optional[NoteStatus]:
    if not cid or mw is None or mw.col is None or mw.col.db is None:
        return None
    row = mw.col.db.first(_FIRST_CARD_FOR_CARD_SQL, cid)
    return _status_for_first_card(row)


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
    if not notes:
        return {}
    statuses = store.statuses(notes.values())
    return {nid: statuses[pair] for nid, pair in notes.items()}


def _all_note_statuses() -> Dict[int, NoteStatus]:
    if mw is None or mw.col is None or mw.col.db is None:
        return {}
    rows = mw.col.db.all(_ALL_CARDS_SQL)
    return _statuses_for_rows(rows)


def _all_note_statuses_with_card_map() -> Tuple[Dict[int, NoteStatus], Dict[int, int]]:
    if mw is None or mw.col is None or mw.col.db is None:
        return {}, {}
    rows = mw.col.db.all(_ALL_CARDS_WITH_CID_SQL)
    card_to_note = {cid: nid for cid, nid, _guid, _did, _odid in rows}
    statuses = _statuses_for_rows(
        (nid, guid, did, odid) for _cid, nid, guid, did, odid in rows
    )
    return statuses, card_to_note


# --- Browser column ---


def add_column(columns: dict) -> None:
    try:
        from anki.collection import BrowserColumns

        kwargs = dict(
            key=COLUMN_KEY,
            cards_mode_label="AnkiCollab",
            notes_mode_label="AnkiCollab",
            sorting_cards=BrowserColumns.SORTING_ASCENDING,
            sorting_notes=BrowserColumns.SORTING_ASCENDING,
            uses_cell_font=False,
            alignment=BrowserColumns.ALIGNMENT_CENTER,
        )
        try:
            col = BrowserColumns.Column(
                **kwargs,
                cards_mode_tooltip=_COLUMN_TOOLTIP,
                notes_mode_tooltip=_COLUMN_TOOLTIP,
            )
        except (ValueError, TypeError):
            # Older Anki builds (2.1.50-23.06) do not define tooltip fields on
            # BrowserColumns.Column.
            col = BrowserColumns.Column(**kwargs)
        columns[COLUMN_KEY] = col
    except Exception as e:
        logger.warning(f"Could not register the AnkiCollab browser column: {e}")


def fill_column(item_id: int, is_notes_mode: bool, row, active_columns) -> None:
    index: Optional[int] = None
    for i, key in enumerate(active_columns):
        if key == COLUMN_KEY:
            index = i
            break
    if index is None:
        return
    try:
        if mw is None or mw.col is None or mw.col.db is None:
            row.cells[index].text = ""
            return
        status = status_of_note(item_id) if is_notes_mode else status_of_card(item_id)
    except Exception as e:
        logger.warning(f"Could not read the AnkiCollab status of a note: {e}")
        row.cells[index].text = ""
        return
    row.cells[index].text = _CELL_TEXT.get(status, "No")


# --- Search ---


def _iter_search_tokens(search: str) -> Iterator[Tuple[int, int, bool]]:
    """Yield ``(start, end, is_term)`` spans covering *search*.

    Quoted phrases (respecting ``\\"`` and ``\\\\`` escapes) and tokens with
    attached quotes (such as ``front:"foo ankicollab:yes"``) are yielded with
    ``is_term=False`` so literal searches are never rewritten.
    """
    n = len(search)
    i = 0
    while i < n:
        ch = search[i]
        if ch.isspace() or ch in "()":
            j = i + 1
            while j < n and (search[j].isspace() or search[j] in "()"):
                j += 1
            yield i, j, False
            i = j
        elif ch == '"':
            j = i + 1
            while j < n:
                if search[j] == "\\" and j + 1 < n:
                    j += 2
                elif search[j] == '"':
                    j += 1
                    break
                else:
                    j += 1
            yield i, j, False
            i = j
        else:
            j = i
            has_quote = False
            while j < n and not search[j].isspace() and search[j] not in "()":
                if search[j] == '"':
                    has_quote = True
                    j += 1
                    while j < n:
                        if search[j] == "\\" and j + 1 < n:
                            j += 2
                        elif search[j] == '"':
                            j += 1
                            break
                        else:
                            j += 1
                else:
                    j += 1
            yield i, j, not has_quote
            i = j


def matching_note_ids(wanted: NoteStatus) -> List[int]:
    return sorted(
        nid for nid, status in _all_note_statuses().items() if status is wanted
    )


def rewrite_search(search: str) -> Tuple[str, List[str]]:
    """Swaps each ``ankicollab:`` term for the ids of the notes it matches.

    Returns the new search and any values that weren't recognised, which are
    left in place.
    """
    unknown: List[str] = []
    cache: Dict[NoteStatus, str] = {}
    all_statuses: Optional[Dict[int, NoteStatus]] = None
    out: List[str] = []

    for start, end, is_term in _iter_search_tokens(search):
        token = search[start:end]
        if not is_term:
            out.append(token)
            continue

        prefix = "-" if token.startswith("-") else ""
        body = token[1:] if prefix else token
        if not body.lower().startswith(_SEARCH_PREFIX):
            out.append(token)
            continue

        raw_value = body[len(_SEARCH_PREFIX) :]
        wanted = _SEARCH_VALUES.get(raw_value.lower())
        if wanted is None:
            unknown.append(raw_value)
            out.append(token)
            continue

        if wanted not in cache:
            if all_statuses is None:
                all_statuses = _all_note_statuses()
            ids = sorted(
                nid for nid, status in all_statuses.items() if status is wanted
            )
            # "nid:0" matches nothing, as an empty list would be a syntax error.
            cache[wanted] = "nid:" + (",".join(map(str, ids)) or "0")
        out.append(prefix + cache[wanted])

    return "".join(out), unknown


def _is_our_sort_order(order) -> bool:
    return order == COLUMN_KEY or getattr(order, "key", None) == COLUMN_KEY


def on_browser_will_search(context) -> None:
    if _is_our_sort_order(getattr(context, "order", None)):
        reverse = bool(getattr(context, "reverse", False))
        meta = getattr(context, "addon_metadata", None)
        if isinstance(meta, dict):
            meta[COLUMN_KEY] = reverse
        else:
            setattr(context, "_ankicollab_sort_reverse", reverse)
        context.order = False
        context.reverse = False

    search = getattr(context, "search", None)
    if not isinstance(search, str) or _SEARCH_PREFIX not in search.lower():
        return
    try:
        context.search, unknown = rewrite_search(search)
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


def on_browser_did_search(context) -> None:
    meta = getattr(context, "addon_metadata", None)
    if isinstance(meta, dict) and COLUMN_KEY in meta:
        reverse = bool(meta[COLUMN_KEY])
    elif hasattr(context, "_ankicollab_sort_reverse"):
        reverse = bool(getattr(context, "_ankicollab_sort_reverse"))
    else:
        return

    ids = getattr(context, "ids", None)
    if not ids:
        return

    table = getattr(getattr(context, "browser", None), "table", None)
    is_notes_mode = (
        bool(table.is_notes_mode())
        if table is not None and hasattr(table, "is_notes_mode")
        else False
    )

    try:
        if is_notes_mode:
            statuses = _all_note_statuses()
            context.ids = sorted(
                ids,
                key=lambda nid: (_SORT_RANK.get(statuses.get(nid), 2), nid),
                reverse=reverse,
            )
        else:
            statuses, card_to_note = _all_note_statuses_with_card_map()
            context.ids = sorted(
                ids,
                key=lambda cid: (
                    _SORT_RANK.get(statuses.get(card_to_note.get(cid)), 2),
                    cid,
                ),
                reverse=reverse,
            )
    except Exception as e:
        logger.warning(f"Could not sort by AnkiCollab status: {e}")


# --- Review status indicator ---


def badge_enabled() -> bool:
    return bool(config_manager.get_setting(BADGE_SETTING, False))


def _render_review_badge(status: NoteStatus, label: str) -> str:
    icon_markup = _BADGE_ICONS[status]
    # Plain typographic caption in card flow (no pill background or fixed
    # overlay) so it blends with Anki's reviewer, inherits light/dark/custom
    # card themes, stays readable in Forced Colors Mode, and sits below any
    # bar another add-on pins over the reviewer.
    return (
        f'<div id="ankicollab-status-badge" '
        f'data-status="{html.escape(status.value, quote=True)}" '
        'style="display: flex; justify-content: flex-end; align-items: center; '
        "gap: 4px; width: 100%; align-self: stretch; box-sizing: border-box; "
        "margin: 0 0 6px; padding: 0; border: 0; background: none; "
        "font: 500 11px/1.3 -apple-system, BlinkMacSystemFont, 'Segoe UI', "
        "system-ui, sans-serif; letter-spacing: 0.01em; color: inherit; "
        "opacity: 0.68; text-align: right; text-decoration: none; "
        'pointer-events: none; user-select: none;">'
        '<svg aria-hidden="true" width="11" height="11" viewBox="0 0 12 12" '
        'fill="none" stroke="currentColor" stroke-width="1.6" '
        'stroke-linecap="round" stroke-linejoin="round" '
        'style="display: block; flex: none; overflow: visible;">'
        f"{icon_markup}</svg>"
        '<span style="font: inherit; color: inherit; margin: 0; padding: 0; '
        f'background: none; border: 0;">{html.escape(label)}</span>'
        "</div>"
    )


def add_review_badge(text: str, card, kind: str) -> str:
    if kind not in _REVIEW_KINDS:
        return text
    try:
        if not badge_enabled():
            return text
        nid = getattr(card, "nid", None)
        if not nid:
            return text
        status = status_of_note(nid)
    except Exception as e:
        logger.warning(f"Could not show the AnkiCollab status of a card: {e}")
        return text
    if status is None:
        return text
    badge = _BADGE_TEXT.get(status)
    if badge is None:
        return text
    return _render_review_badge(status, badge) + text


def register_hooks() -> None:
    for hook_name, handler in (
        ("browser_did_fetch_columns", add_column),
        ("browser_did_fetch_row", fill_column),
        ("browser_will_search", on_browser_will_search),
        ("browser_did_search", on_browser_did_search),
        ("card_will_show", add_review_badge),
    ):
        hook = getattr(gui_hooks, hook_name, None)
        if hook is not None:
            hook.append(handler)
