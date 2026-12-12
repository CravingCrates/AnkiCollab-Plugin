from collections import namedtuple, defaultdict
from typing import Callable, Any, Iterable, List, Dict, Optional, Tuple

from .deck_config import DeckConfig
from .json_serializable import JsonSerializableAnkiDict
from .note_model import NoteModel, NotetypeSaveError
from .note import Note
from ..anki.adapters.file_provider import FileProvider
from anki.models import ChangeNotetypeRequest, NotetypeId
from ..importer.import_dialog import ImportConfig
from ..utils import utils
from ..utils.constants import UUID_FIELD_NAME
from ..utils.uuid import UuidFetcher
from ...thread import sync_run_async
from ...utils import get_logger, check_collection_or_abort, OperationAbortedError
from ...var_defs import PREFIX_PROTECTED_FIELDS
import uuid
import re
import copy

from ... import main
from ...media_progress_indicator import (
    show_media_progress,
    update_media_progress,
    complete_media_progress,
)

from ...auth_manager import auth_manager

import os
import aqt
import anki
import anki.utils
import sentry_sdk
from anki.collection import Collection
from aqt.operations import QueryOp
from anki.notes import Note as AnkiNote
from aqt import mw
from anki.errors import NotFoundError

from anki.utils import point_version

CHUNK_SIZE = 1000

logger = get_logger("ankicollab.deck_import")
DeckMetadata = namedtuple("DeckMetadata", ["deck_configs", "models"])


def _report_exception(exc: Exception, **kwargs: Any) -> None:
    """Hand an exception to Sentry; failing to report must not mask it."""
    try:
        sentry_sdk.capture_exception(exc, **kwargs)
    except Exception as sentry_error:
        logger.error(f"Failed to report to Sentry: {sentry_error}")


class DeckImportCancelled(Exception):
    """The user cancelled the import before any note/card/media writes.

    Notetype changes have already been applied at that point (they are safe and
    idempotent); the import must still not be reported as successful.
    """


def _is_safe_media_filename(filename: str) -> bool:
    return (
        bool(filename)
        and filename not in (".", "..")
        and ".." not in filename
        and "/" not in filename
        and "\\" not in filename
        and "\x00" not in filename
        and filename == os.path.basename(filename)
    )


def _is_valid_positive_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


_SAFE_ANKI_NOTE_ATTRS = ("guid", "fields", "tags", "flags", "data")


def _strip_ankicollab_suffix(name: str) -> str:
    return re.sub(r"\s?\(AnkiCollab\)(?:_\d+)?$", "", name)


def _get_tag_protected_field_indices(
    tags: Iterable[Any], flds: List[Dict[str, Any]]
) -> set:
    """Resolve field indices protected by AnkiCollab_Protect tags on a note."""
    prefix_lower = f"{PREFIX_PROTECTED_FIELDS.lower()}::"
    protected_names = []
    for tag in tags:
        if not isinstance(tag, str):
            continue
        stripped = tag.strip()
        if not stripped.lower().startswith(prefix_lower):
            continue
        suffix = stripped[len(prefix_lower) :]
        if not suffix:
            continue
        if suffix.lower() == "all":
            return set(range(len(flds)))
        protected_names.append(suffix)

    if not protected_names:
        return set()

    protected_indices = set()
    for i, field in enumerate(flds):
        field_name = field.get("name", "")
        field_lower = field_name.lower()
        field_underscored = field_lower.replace(" ", "_")
        if any(
            name.lower() == field_lower
            or name.lower() == field_underscored
            or name.replace("_", " ").lower() == field_lower
            for name in protected_names
        ):
            protected_indices.add(i)
    return protected_indices


class Deck(JsonSerializableAnkiDict):
    DECK_NAME_DELIMITER = "::"

    export_filter_set = JsonSerializableAnkiDict.export_filter_set | {
        "collection",  # runtime-relevant
        "newToday",
        "revToday",
        "timeToday",
        "lrnToday",
        "metadata",
        "browserCollapsed",
        "collapsed",
        "is_child",  # runtime-relevant
        "conf",  # uuid
        "file_provider_supplier",
    }

    import_filter_set = JsonSerializableAnkiDict.import_filter_set | {
        "note_models",
        "deck_configurations",
        "children",
        "notes",
    }

    def __init__(
        self,
        file_provider_supplier: Callable[[Any, Iterable[int]], FileProvider],
        anki_deck=None,
        is_child=False,
    ):
        super().__init__(anki_deck)

        self.file_provider_supplier = file_provider_supplier
        self.is_child = is_child

        self.collection = aqt.mw.col
        self.notes = []
        self.children = []
        self.metadata = None
        self.root_deck_id = None
        self.keep_empty_subdecks = False

        # Latest import note counts (used for the completion tooltip)
        self._last_import_notes_new = 0
        self._last_import_notes_updated = 0

    def flatten(self):
        """
        Specification in order to store only deck lowest level name in JSON
        :return:
        """
        result = super(Deck, self).flatten()
        if self.is_child:
            result["name"] = result["name"].split(self.DECK_NAME_DELIMITER)[-1]

        return result

    def get_note_count(self):
        return len(self.notes) + sum(child.get_note_count() for child in self.children)

    def _update_db(self):
        # Introduce uuid field for unique identification of entities
        utils.add_column(self.collection.db, "notes", UUID_FIELD_NAME)  # type: ignore

    def _load_metadata(self):
        if not self.metadata:
            self.metadata = DeckMetadata({}, {})

        self._load_deck_config()

    def _load_deck_config(self):
        # Todo switch to uuid
        conf_id = self.anki_dict.get("conf")
        if conf_id:
            new_config = DeckConfig.from_collection(self.collection, conf_id)
            self.metadata.deck_configs.setdefault(new_config.get_uuid(), new_config)  # type: ignore
        else:
            logger.warning(
                f"Deck {self.anki_dict.get('name', 'unknown')} has no config ID"
            )

    def serialization_dict(self):
        return utils.merge_dicts(
            super(Deck, self).serialization_dict(),
            (
                {
                    "note_models": list(self.metadata.models.values()),  # type: ignore
                    "deck_configurations": list(self.metadata.deck_configs.values()),
                }
                if not self.is_child
                else {}
            ),
        )  # type: ignore

    # including notetype media is kinda useless because they cannot be uploaded without a note using them too. Should have thought about that case before, but here we are.
    def get_media_file_list(self, data_from_models=True, include_children=True):
        media = set()
        for note in self.notes:
            anki_object = note.anki_object
            # TODO Remove compatibility shims for Anki 2.1.46 and
            # lower.
            if anki_object is None:
                continue
            join_fields = (
                anki_object.joined_fields
                if hasattr(anki_object, "joined_fields")
                else anki_object.joinedFields
            )
            for media_file in self.collection.media.files_in_str(anki_object.mid, join_fields()):  # type: ignore
                media.add(media_file)

        if include_children:
            for child in self.children:
                media |= child.get_media_file_list(False, include_children)

        return media | (
            self._get_media_from_models(existing_only=False)
            if data_from_models
            else set()
        )

    def get_protected_fields(self, deckHash):
        # Create result structure with caches
        result = {
            "models": [],
            "model_name_to_fields": {},  # Maps model names to protected field names
            "model_name_to_indices": {},  # Maps model names to protected field indices
            "model_uuid_to_indices": {},  # Maps model UUIDs to protected field indices
        }

        if not deckHash:
            return result

        from ...api_client import api_client

        response = api_client.get(f"/GetProtectedFields/{deckHash}", timeout=15)

        if response and response.status_code == 200:
            result["models"] = response.json()

            for model in result["models"]:
                model_name = model.get("name", "")
                model_guid = model.get("guid") or ""
                protected_field_names = [
                    field["name"]
                    for field in model.get("fields", [])
                    if "name" in field
                ]

                existing_fields = result["model_name_to_fields"].setdefault(
                    model_name, []
                )
                for field_name in protected_field_names:
                    if field_name not in existing_fields:
                        existing_fields.append(field_name)

                protected_field_names_lower = {
                    name.lower() for name in protected_field_names
                }

                if self.metadata and self.metadata.models:
                    for note_model_uuid, note_model in self.metadata.models.items():
                        current_model_name = note_model.anki_dict.get("name", "")
                        original_model_name = note_model.anki_dict.get(
                            "original_name", ""
                        )
                        is_match = (
                            (model_guid and note_model_uuid == model_guid)
                            or (model_name and current_model_name == model_name)
                            or (model_name and original_model_name == model_name)
                            or (
                                model_name
                                and _strip_ankicollab_suffix(current_model_name)
                                == model_name
                            )
                        )
                        if not is_match:
                            continue

                        indices = [
                            i
                            for i, field in enumerate(
                                note_model.anki_dict.get("flds", [])
                            )
                            if field.get("name", "").lower()
                            in protected_field_names_lower
                        ]

                        for target_map, key in (
                            (result["model_uuid_to_indices"], note_model_uuid),
                            (result["model_name_to_indices"], current_model_name),
                            (
                                result["model_name_to_indices"],
                                (
                                    model_name
                                    if model_name and model_name != current_model_name
                                    else ""
                                ),
                            ),
                        ):
                            if not key:
                                continue
                            merged = set(target_map.get(key, []))
                            merged.update(indices)
                            target_map[key] = sorted(merged)

        return result

    def get_media_file_note_map(self, protected_fields, include_children=True):
        media_file_note_pairs = []

        model_name_to_indices = (
            protected_fields.get("model_name_to_indices", {})
            if isinstance(protected_fields, dict)
            else {}
        )
        model_uuid_to_indices = (
            protected_fields.get("model_uuid_to_indices", {})
            if isinstance(protected_fields, dict)
            else {}
        )

        for note in self.notes:
            anki_object = note.anki_object

            if anki_object is None:
                continue

            # Safely get note model with defensive check
            note_model = self.metadata.models.get(note.note_model_uuid)  # type: ignore
            if not note_model:
                logger.warning(
                    f"Note model {note.note_model_uuid} not found in metadata, skipping note"
                )
                continue

            model_name = note_model.anki_dict.get("name")
            if not model_name:
                logger.warning(
                    f"Note model {note.note_model_uuid} has no name, skipping"
                )
                continue

            protected_indices = set(model_uuid_to_indices.get(note.note_model_uuid, []))
            protected_indices.update(model_name_to_indices.get(model_name, []))
            original_model_name = note_model.anki_dict.get("original_name", "")
            if original_model_name:
                protected_indices.update(
                    model_name_to_indices.get(original_model_name, [])
                )
            stripped_model_name = _strip_ankicollab_suffix(model_name)
            if stripped_model_name != model_name:
                protected_indices.update(
                    model_name_to_indices.get(stripped_model_name, [])
                )
            protected_indices.update(
                _get_tag_protected_field_indices(
                    getattr(anki_object, "tags", None) or [],
                    note_model.anki_dict.get("flds", []),
                )
            )

            # Process fields except protected ones
            for i in range(len(anki_object.fields)):
                if i in protected_indices:
                    continue
                field = anki_object.fields[i]

                for media_file in self.collection.media.files_in_str(anki_object.mid, field):  # type: ignore
                    # Skip files in subdirs or traversal/empty names
                    if not _is_safe_media_filename(media_file):
                        continue
                    media_file_note_pairs.append((media_file, note.get_uuid()))

        if include_children:
            for child in self.children:
                media_file_note_pairs.extend(
                    child.get_media_file_note_map(protected_fields, include_children)
                )

        return media_file_note_pairs

    def refresh_notes(self, media_file_note_pairs):
        # retrieves and updates the notes specified in the map with the media files since they changed
        for _, note_uuid in media_file_note_pairs:
            for note in self.notes:
                if note.get_uuid() == note_uuid:
                    note.anki_object = self.collection.get_note(note.anki_object.id)  # type: ignore # refreshes it bc it changed
                    break
        for child in self.children:
            child.refresh_notes(media_file_note_pairs)

    def _get_media_from_models(self, existing_only: bool = False):
        """Extract media files referenced in notetype templates."""
        if not self.metadata or not self.metadata.models:
            return set()

        # Safely extract model IDs with defensive dict access
        model_ids = []
        for model in self.metadata.models.values():
            model_id = model.anki_dict.get("id")
            if model_id is not None:
                model_ids.append(model_id)
            else:
                model_name = model.anki_dict.get("name", "unknown")
                logger.warning(
                    f"Note model '{model_name}' has no ID, skipping for media extraction"
                )

        if not model_ids:
            logger.warning("No model IDs available for media extraction")
            return set()

        try:
            file_provider = self.file_provider_supplier(self.collection, model_ids)
            return file_provider.get_files(existing_only=existing_only)
        except Exception as e:
            logger.error(f"Error getting media files from models: {e}", exc_info=True)
            _report_exception(e)
            return set()

    def get_notetype_media_file_map(
        self, include_children: bool = True
    ) -> List[Tuple[str, str]]:
        """Extract mapping of (filename, note_model_uuid) for existing local static files (_*)."""
        result = []
        seen = set()

        if self.metadata and self.metadata.models:
            for note_model_uuid, note_model in self.metadata.models.items():
                model_id = note_model.anki_dict.get("id")
                if model_id is None:
                    continue
                try:
                    file_provider = self.file_provider_supplier(
                        self.collection, [model_id]
                    )
                    files = file_provider.get_files(existing_only=True)
                except Exception as e:
                    logger.error(
                        f"Error getting media files for model {note_model_uuid}: {e}",
                        exc_info=True,
                    )
                    continue

                for fname in sorted(files):
                    if fname.startswith("_"):
                        pair = (fname, note_model_uuid)
                        if pair not in seen:
                            seen.add(pair)
                            result.append(pair)

        if include_children:
            for child in self.children:
                for pair in child.get_notetype_media_file_map(include_children):
                    if pair not in seen:
                        seen.add(pair)
                        result.append(pair)

        return result

    # This is a little gadget i wrote, because in ankicollab the note_models are in the deck that use it, not in the topmost deck. So in the "OG" Deck we aggregate all notetypes
    def _add_models_from_children(self, json_dict, note_models_list):
        note_models_list += [
            NoteModel.from_json(model) for model in json_dict.get("note_models", [])
        ]
        for child in json_dict.get("children", []):
            self._add_models_from_children(child, note_models_list)

    def _load_metadata_from_json(self, json_dict):
        if not self.metadata:
            self.metadata = DeckMetadata({}, {})

        note_models_list = []
        self._add_models_from_children(json_dict, note_models_list)
        new_models = utils.merge_dicts(
            self.metadata.models,
            {model.get_uuid(): model for model in note_models_list},
        )

        deck_config_list = [
            DeckConfig.from_json(deck_config)
            for deck_config in json_dict.get("deck_configurations", [])
        ]

        new_deck_configs = utils.merge_dicts(
            self.metadata.deck_configs,
            {deck_config.get_uuid(): deck_config for deck_config in deck_config_list},
        )

        self.metadata = DeckMetadata(new_deck_configs, new_models)

    def calculate_total_work(self, include_children=True):
        """Calculate total work units for progress tracking"""
        note_count = len(self.notes)

        if include_children:
            for child in self.children:
                child_note_count = child.calculate_total_work(
                    include_children=include_children
                )
                note_count += child_note_count

        return note_count

    def _start_media_download_from_main_thread(
        self, deck_hash, missing_files, media_result
    ):
        """Start media download from main thread using QueryOp"""
        if not missing_files:
            self.on_success(0, media_result)  # Pass dummy count
            return

        def download_media_operation():
            """Background operation to download media files"""
            try:
                # Validate token before starting media operations
                if auth_manager.is_logged_in():
                    try:
                        from ...api_client import api_client

                        check = api_client.post_empty("/CheckUserToken")
                        if check.status_code != 200 or check.text != "true":
                            # api_client already called handle_auth_failure() for 401
                            if check.status_code != 401:
                                auth_manager.handle_auth_failure()
                            media_result.update(
                                {
                                    "success": False,
                                    "message": "Session expired",
                                    "auth_expired": True,
                                }
                            )
                            return media_result
                    except RuntimeError:
                        # "Not logged in" from api_client — already handled
                        media_result.update(
                            {
                                "success": False,
                                "message": "Session expired",
                                "auth_expired": True,
                            }
                        )
                        return media_result
                    except Exception:
                        pass  # Network error — proceed and let media ops handle it

                aqt.mw.taskman.run_on_main(
                    lambda: show_media_progress("download", len(missing_files))
                )

                # Call the download in batches to avoid spamming the network - more batching is done inside the media manager
                batch_size = 500
                total_downloaded = 0
                last_result = {
                    "downloaded": 0,
                    "success": True,
                    "message": "Media download completed",
                }

                for i in range(0, len(missing_files), batch_size):
                    batch = missing_files[i : i + batch_size]
                    batch_start_index = i

                    # Progress callback that accounts for current batch position
                    def progress_callback(progress_ratio):
                        batch_completed = int(progress_ratio * len(batch))
                        total_completed = batch_start_index + batch_completed
                        overall_ratio = (
                            total_completed / len(missing_files)
                            if len(missing_files) > 0
                            else 1.0
                        )

                        aqt.mw.taskman.run_on_main(
                            lambda: update_media_progress(
                                overall_ratio, total_completed
                            )
                        )

                    batch_result = sync_run_async(
                        main.media_manager.get_media_manifest_and_download,
                        deck_hash=deck_hash,
                        filenames=batch,
                        progress_callback=progress_callback,
                    )

                    # Accumulate results from all batches
                    if batch_result:
                        last_result = batch_result
                        total_downloaded += batch_result.get("downloaded", 0)
                        if batch_result.get("auth_expired"):
                            break

                # Update media result with accumulated download results
                media_result.update(
                    {
                        "downloaded": total_downloaded,
                        "success": last_result.get("success", False),
                        "message": last_result.get(
                            "message", "Media download completed"
                        ),
                    }
                )

                # If auth expired, skip the progress indicator (user was already notified)
                if last_result.get("auth_expired"):
                    return media_result

                # Complete the progress indicator
                success = last_result.get("success", False)
                message = (
                    f"Downloaded {total_downloaded:,} files"
                    if total_downloaded > 0
                    else "All files were already present"
                )
                aqt.mw.taskman.run_on_main(
                    lambda: complete_media_progress(success, message)
                )

                return media_result

            except Exception as e:
                logger.error(f"Media download error: {e}", exc_info=True)
                _report_exception(e)
                media_result.update(
                    {"success": False, "message": f"Media download failed: {e}"}
                )
                # Show error in progress indicator
                aqt.mw.taskman.run_on_main(
                    lambda: complete_media_progress(False, f"Download failed: {str(e)}")
                )
                return media_result

        def on_download_complete(result):
            """Called when media download completes"""
            self.on_success(0, result)  # Pass dummy count

        # Start the download operation
        op = QueryOp(
            parent=mw,
            op=lambda _: download_media_operation(),
            success=on_download_complete,
        )

        if point_version() >= 231000:
            op.without_collection()

        # Run without collection access to avoid blocking
        op.run_in_background()

    def on_success_wrapper(self, result):
        """Wrapper for on_success that unpacks the tuple result"""
        count, media_result = result

        # Check if we need to start media download
        missing_files = media_result.get("missing_files")
        deck_hash = media_result.get("deck_hash")

        if missing_files and deck_hash:
            # Start media download now from main thread
            self._start_media_download_from_main_thread(
                deck_hash, missing_files, media_result
            )
        else:
            # No media download needed, proceed directly
            self.on_success(count, media_result)

    def delete_empty_subdecks(self):
        logger.info(
            f"Trying to delete empty subdecks in deck {self.anki_dict.get('name', 'unknown')}"
        )
        anki_decks = aqt.mw.col.decks  # type: ignore
        if not anki_decks:
            logger.warning("No decks available in collection")
            return
        if not self.root_deck_id:
            logger.warning("No root deck ID set for deletion")
            return

        for name, did in anki_decks.children(self.root_deck_id):
            try:
                if (
                    not anki_decks.is_filtered(did)
                    and anki_decks.card_count(did, include_subdecks=True) == 0
                ):
                    filtered_children = [
                        cid
                        for _, cid in anki_decks.children(did)
                        if anki_decks.is_filtered(cid)
                    ]
                    if filtered_children:
                        parent_name = anki_decks.immediate_parent(name)
                        parent_did = (
                            anki_decks.id_for_name(parent_name)
                            if parent_name
                            else self.root_deck_id
                        )
                        if parent_did:
                            anki_decks.reparent(filtered_children, parent_did)

                    opchanges = anki_decks.remove(dids=[did])
                    if opchanges.count != 1:
                        logger.warning(f"Failed to delete deck {name}")

            except NotFoundError:
                continue
            except Exception as e:
                logger.error(f"Error while processing deck {name}: {e}", exc_info=True)
                _report_exception(e)
                continue

    def on_success(self, count: int, media_result) -> None:
        if mw.progress.busy():
            mw.progress.finish()

        self._run_post_import_cleanup(media_result)

    @staticmethod
    def _delete_empty_cards(col) -> None:
        report = col.get_empty_cards()
        if not report.notes:
            return
        to_delete = []
        for note in report.notes:
            if note.will_delete_note:
                # Keep the first card so the note isn't left orphaned
                to_delete.extend(note.card_ids[1:])
            else:
                to_delete.extend(note.card_ids)
        if to_delete:
            col.remove_cards_and_orphaned_notes(to_delete)

    def _run_post_import_cleanup(self, media_result) -> None:
        def cleanup() -> None:
            col = aqt.mw.col
            if col is None:
                return
            try:
                col.tags.clear_unused_tags()
                self._delete_empty_cards(col)
                if self.root_deck_id and not self.keep_empty_subdecks:
                    self.delete_empty_subdecks()
            except Exception as e:
                logger.error(f"Post-import cleanup failed: {e}", exc_info=True)
                _report_exception(e)

        def on_done(_) -> None:
            aqt.mw.reset()
            self.on_media_download_done(media_result)

        op = QueryOp(parent=mw, op=lambda _: cleanup(), success=on_done).failure(
            on_done
        )
        op.with_progress("Finishing...")
        op.run_in_background()

    def create_unified_progress_tracker(self, total_notes):
        class UnifiedProgressTracker:
            """
            Unified progress tracker that provides a smooth import experience.

            Strategy:
            - Notes use 0-90% of the bar (so n/n never shows a "full" bar)
            - Post-processing phases use 90-100%
            - This prevents users from thinking import is complete when it isn't
            """

            # Use 1000 as our scale for smooth progress
            TOTAL_SCALE = 1000
            NOTES_PORTION = 900  # 90% for notes
            POST_PORTION = 100  # 10% for post-processing

            def __init__(self, total_notes):
                self.total_notes = total_notes
                self.completed_notes = 0
                self.completed_media = 0

            def update_notes_progress(self, completed_notes, deck_name=""):
                self.completed_notes = completed_notes

                label = f"Processing notes..."

                # Scale notes to 0-90% of progress bar
                if self.total_notes > 0:
                    scaled_value = int(
                        (completed_notes / self.total_notes) * self.NOTES_PORTION
                    )
                else:
                    scaled_value = 0

                aqt.mw.taskman.run_on_main(
                    lambda: (
                        aqt.mw.progress.update(
                            label=label,
                            value=scaled_value,
                            max=self.TOTAL_SCALE,
                        )
                        if aqt.mw.progress.busy()
                        else None
                    )
                )

            def update_media_progress(self, completed_media, downloading_count=0):
                self.completed_media = completed_media

                if downloading_count > 0:
                    label = f"Downloading media: {completed_media:,} / {downloading_count:,}"
                else:
                    label = f"Processing media..."

                # Media processing is in the 90-95% range
                aqt.mw.taskman.run_on_main(
                    lambda: (
                        aqt.mw.progress.update(
                            label=label,
                            value=self.NOTES_PORTION + (self.POST_PORTION // 2),
                            max=self.TOTAL_SCALE,
                        )
                        if aqt.mw.progress.busy()
                        else None
                    )
                )

            def set_phase_label(self, label, percentage=None):
                """Set a custom label for post-processing phases. Bar shows 95%."""
                aqt.mw.taskman.run_on_main(
                    lambda: (
                        aqt.mw.progress.update(
                            label=label,
                            value=self.NOTES_PORTION + (self.POST_PORTION * 3 // 4),
                            max=self.TOTAL_SCALE,
                        )
                        if aqt.mw.progress.busy()
                        else None
                    )
                )

        return UnifiedProgressTracker(total_notes)

    @staticmethod
    def _format_note_change_summary(notes_new: int, notes_updated: int) -> str:
        """Build a concise single-line summary of added/updated note counts."""
        parts = []
        if notes_new:
            noun = "note" if notes_new == 1 else "notes"
            parts.append(f"{notes_new:,} {noun} added")
        if notes_updated:
            noun = "note" if notes_updated == 1 else "notes"
            parts.append(f"{notes_updated:,} {noun} updated")
        if parts:
            return ", ".join(parts) + "."
        return "No notes changed."

    def on_media_download_done(self, result=None) -> None:
        if result is None:
            result = {"success": False, "message": "Unknown error"}

        # Auth failure was already shown to the user via handle_auth_failure()
        if result.get("auth_expired"):
            return

        # mw.col.media.check()

        if result.get("success"):
            # Prefer counts carried in the result; fall back to the counts
            # recorded on this deck instance during bulk processing.
            notes_new = result.get("notes_new", self._last_import_notes_new)
            notes_updated = result.get("notes_updated", self._last_import_notes_updated)
            msg = self._format_note_change_summary(notes_new, notes_updated)

            aqt.utils.tooltip(msg, parent=mw, period=2500)  # type: ignore
        else:
            error_msg = result.get("message", "Unknown error")
            aqt.utils.showWarning(  # type: ignore
                f"Deck imported with media errors:\n{error_msg}\n\nYour notes were imported successfully, but some media files may be missing.",
                parent=mw,
                title="Import Warning",
            )

    def _get_all_notes_recursive(self):
        """
        Recursively collects all notes from this deck and its children.
        Returns a flat list of Note objects.
        """
        all_notes = list(self.notes)

        for child in self.children:
            all_notes.extend(child._get_all_notes_recursive())

        return all_notes

    def handle_notetype_changes(self, collection: Collection) -> bool:
        """
        Comprehensively handles all notetype changes for the deck and its children.

        This process:
        1. Identifies and resolves notetype duplicates
        2. Creates/updates notetypes with modern API
        3. Changes note types of existing notes with proper field mapping
        4. Handles all edge cases and provides detailed error reporting

        Returns:
            bool: True if all operations succeeded, False if any failed
        """
        if not self.metadata or not self.metadata.models:
            logger.warning("No note models found in deck metadata")
            return True

        success = True
        failed_operations = []

        try:
            logger.info(
                f"Starting notetype management for {len(self.metadata.models)} models"
            )

            # Phase 1: Handle duplicate detection and merging
            if not self._handle_notetype_duplicates(collection, failed_operations):
                success = False
            else:
                logger.info(
                    "Notetype duplicates handled, proceeding with creation/update"
                )

                # Phase 2: Create/update all notetypes
                if not self._create_and_update_notetypes(collection, failed_operations):
                    success = False
                else:
                    logger.info(
                        "Notetypes created/updated, proceeding with existing note type changes"
                    )

                    # Phase 3: Change notetypes of existing notes
                    if not self._change_existing_note_types(
                        collection, failed_operations
                    ):
                        success = False
                    else:
                        logger.info(
                            "Existing note types changed, proceeding with final validation"
                        )

                        # Phase 4: Clean up and validate
                        if not self._validate_notetype_operations(
                            collection, failed_operations
                        ):
                            success = False
                        logger.info(
                            "Notetype operations completed, validating final state"
                        )

            if failed_operations:
                logger.warning(f"Some notetype operations failed: {failed_operations}")
            else:
                logger.info("All notetype operations completed successfully")

            return success

        except NotetypeSaveError:
            raise
        except Exception as e:
            logger.error(f"Critical error in notetype management: {e}", exc_info=True)
            _report_exception(e)
            return False

    def _handle_notetype_duplicates(
        self, collection: Collection, failed_operations: List[str]
    ) -> bool:
        """
        Identifies and resolves notetype duplicates using UUID-based comparison.
        Ensures UUID_FIELD_NAME is always preserved for cross-user compatibility.
        """
        try:
            # Ensure metadata exists
            if not self.metadata or not self.metadata.models:
                logger.warning("No metadata models available for duplicate handling")
                return True

            # Check for conflicts with our remote notetypes
            for note_model in self.metadata.models.values():
                model_name = note_model.anki_dict.get("name", "")
                remote_uuid = note_model.get_uuid()

                # should be present for all models
                if not remote_uuid:
                    logger.warning(
                        f"Notetype '{model_name}' has no UUID, skipping duplicate check"
                    )
                    continue

                # A local notetype with this UUID is already the target. Name
                # matching must not adopt a *copy* of it (e.g. "Basic-908e4"):
                # two local notetypes would end up sharing one UUID and the
                # import could then update the wrong one.
                existing_local = UuidFetcher(collection).get_model(remote_uuid)
                if existing_local:
                    local_name = existing_local.get("name")
                    if local_name and local_name != model_name:
                        collision = collection.models.by_name(model_name)
                        if collision and collision.get("id") != existing_local.get(
                            "id"
                        ):
                            # The server name is taken by a different local
                            # notetype. Keep our local name (e.g. the earlier
                            # "Foo (AnkiCollab)") and remember the server name
                            # for protected-field configuration.
                            note_model.anki_dict.setdefault("original_name", model_name)
                            note_model.anki_dict["name"] = local_name
                    logger.info(
                        f"Local notetype for UUID {remote_uuid} ('{model_name}') already exists, "
                        f"skipping duplicate detection"
                    )
                    continue

                # Find existing local models with same name
                existing_models_with_name = []
                for existing_nt in collection.models.all():
                    local_name = existing_nt.get("name", "")
                    if self._is_anki_duplicate_name(local_name, model_name):
                        logger.info(
                            f"Found local notetype '{local_name}' that may conflict with remote '{model_name}'"
                        )
                        existing_models_with_name.append(existing_nt)

                if existing_models_with_name:
                    # Try to find a compatible local model to merge with
                    compatible_notetype = None

                    for local_notetype in existing_models_with_name:

                        # check structural compatibility
                        if self._are_notetypes_compatible(note_model, local_notetype):
                            compatible_notetype = local_notetype
                            logger.info(
                                f"Found compatible local notetype for '{model_name}', will merge"
                            )
                            break

                    if compatible_notetype:
                        # Update the remote model to use the local ID while preserving UUID tracking
                        note_model.anki_dict["id"] = compatible_notetype["id"]
                        # note_model.anki_dict["flds"] = compatible_model["flds"]

                        if not note_model.anki_dict.get(UUID_FIELD_NAME):
                            new_uuid = str(uuid.uuid1())
                            note_model.anki_dict[UUID_FIELD_NAME] = new_uuid
                            remote_uuid = note_model.get_uuid()

                        # Also ensure the local model has the new UUID for future tracking
                        compatible_notetype[UUID_FIELD_NAME] = remote_uuid
                        collection.models.update_dict(compatible_notetype)
                    else:
                        logger.warning(
                            f"Found incompatible local notetype '{model_name}', will rename remote"
                        )
                        # Rename the remote notetype to avoid conflicts
                        note_model.anki_dict["original_name"] = model_name
                        note_model.anki_dict["name"] = f"{model_name} (AnkiCollab)"
                        # UUID is still preserved for tracking

            return True

        except Exception as e:
            failed_operations.append(f"Duplicate handling: {e}")
            logger.error(f"Error handling notetype duplicates: {e}", exc_info=True)
            _report_exception(e)
            return False

    @staticmethod
    def _is_anki_duplicate_name(local_name: str, remote_name: str) -> bool:
        # Anki treats notetype names case-insensitively when making them unique.
        if local_name.casefold() == remote_name.casefold():
            return True
        # Anki's duplicate suffixes: "+" (current) or "-<5 hex chars>" (legacy),
        # optionally followed by more "+" characters.
        return (
            re.fullmatch(
                re.escape(remote_name) + r"(?:\++|-[0-9a-f]{5}\+*)",
                local_name,
                re.IGNORECASE,
            )
            is not None
        )

    def _create_and_update_notetypes(
        self, collection: Collection, failed_operations: List[str]
    ) -> bool:
        """
        Creates new notetypes and updates existing ones using the modern NoteModel implementation.
        Ensures UUID_FIELD_NAME is preserved for all notetypes.
        """
        success = True

        # Ensure collection is valid
        if collection is None:
            failed_operations.append(
                "Collection is None - cannot create/update notetypes"
            )
            logger.error("Collection is None in _create_and_update_notetypes")
            return False

        # Ensure metadata exists
        if not self.metadata or not self.metadata.models:
            logger.warning("No metadata models available for creation/update")
            return True

        for note_model in self.metadata.models.values():
            try:
                model_name = note_model.anki_dict.get("name", "unknown")
                logger.info(f"Processing notetype '{model_name}' for creation/update")

                if not note_model.anki_dict.get(UUID_FIELD_NAME):
                    new_uuid = str(uuid.uuid1())
                    note_model.anki_dict[UUID_FIELD_NAME] = new_uuid
                    logger.info(
                        f"Adding UUID field to notetype '{model_name}', uuid: {new_uuid}"
                    )

                # Use the new save_to_collection method which handles everything and captures field mapping
                new_notetype_dict, field_mapping = note_model.save_to_collection(
                    collection
                )
                if field_mapping is not None:
                    logger.info(
                        f"Notetype '{model_name}' saved with field mapping: {field_mapping}"
                    )
                if new_notetype_dict is not None:
                    # Update the note model with the new notetype dict fields. we keep all else
                    # in the server version because stuff like naming is used to identify the protected fields (ikik this is getting confusing)
                    note_model.anki_dict["flds"] = new_notetype_dict["flds"]

                    actual_name = new_notetype_dict.get("name")
                    if actual_name and actual_name != note_model.anki_dict.get("name"):
                        note_model.anki_dict.setdefault(
                            "original_name", note_model.anki_dict.get("name")
                        )
                        note_model.anki_dict["name"] = actual_name
                    logger.info(f"Notetype '{model_name}' created/updated successfully")

                if not note_model.anki_dict.get("id"):
                    # Try to fetch the model by UUID to get the ID
                    fetcher = UuidFetcher(collection)
                    saved_model = fetcher.get_model(note_model.get_uuid())
                    if saved_model and saved_model.get("id"):
                        note_model.anki_dict["id"] = saved_model["id"]
                        logger.info(
                            f"Retrieved ID {saved_model['id']} for notetype '{model_name}'"
                        )
                    else:
                        error = f"Failed to get valid ID for notetype '{model_name}'"
                        logger.error(error)
                        failed_operations.append(error)
                        raise NotetypeSaveError(error)

            except NotetypeSaveError as e:
                _report_exception(e)
                raise
            except Exception as e:
                model_name = note_model.anki_dict.get("name", "unknown")
                failed_operations.append(f"Error with notetype '{model_name}': {e}")
                logger.error(
                    f"Failed to process notetype '{model_name}': {e}", exc_info=True
                )
                success = False
                _report_exception(e)

        return success

    def _change_existing_note_types(
        self, collection: Collection, failed_operations: List[str]
    ) -> bool:
        """
        Changes the notetype of existing notes that need to be updated.
        """
        try:
            # Collect all notes from this deck and children
            all_notes = self._get_all_notes_recursive()
            if not all_notes:
                return True

            logger.info(f"Processing notetype changes for {len(all_notes)} notes")

            note_guid_to_target_uuid = {
                note.get_uuid(): note.note_model_uuid for note in all_notes
            }

            fetcher = UuidFetcher(collection)
            all_local_models = {model["id"]: model for model in collection.models.all()}

            # Build UUID to model ID mappings for all relevant models
            local_mid_to_uuid = {}
            uuid_to_model_dict = {}

            for model in all_local_models.values():
                model_uuid = model.get(UUID_FIELD_NAME)
                if model_uuid:
                    local_mid_to_uuid[model["id"]] = model_uuid
                    uuid_to_model_dict[model_uuid] = model

            # Add target models from metadata
            if self.metadata and self.metadata.models:
                for target_model in self.metadata.models.values():
                    target_uuid = target_model.get_uuid()
                    uuid_to_model_dict[target_uuid] = target_model.anki_dict

            note_guids = list(note_guid_to_target_uuid.keys())

            LARGE_BATCH_SIZE = 10000
            note_type_changes = {}  # (old_mid, new_mid) -> [note_ids]
            problem_notes = []

            logger.info(f"Fetching database info for {len(note_guids)} notes...")

            for i in range(0, len(note_guids), LARGE_BATCH_SIZE):
                batch_guids = note_guids[i : i + LARGE_BATCH_SIZE]
                placeholders = ", ".join("?" for _ in batch_guids)
                query = (
                    f"SELECT id, mid, guid FROM notes WHERE guid IN ({placeholders})"
                )

                try:
                    if collection.db:
                        notes_in_db = collection.db.all(query, *batch_guids)
                    else:
                        logger.error("Database connection not available")
                        continue

                    for note_id, current_mid, note_guid in notes_in_db:
                        target_uuid = note_guid_to_target_uuid.get(note_guid)
                        if not target_uuid:
                            continue

                        current_uuid = local_mid_to_uuid.get(current_mid)
                        if not current_uuid:
                            # Fix missing UUID: add it to the local notetype
                            current_model = all_local_models.get(current_mid)
                            if current_model:
                                # Generate and assign a UUID to the local notetype
                                new_uuid = str(uuid.uuid1())
                                current_model[UUID_FIELD_NAME] = new_uuid
                                collection.models.update_dict(current_model)
                                local_mid_to_uuid[current_mid] = new_uuid
                                current_uuid = new_uuid
                                logger.info(
                                    f"Added missing UUID {new_uuid} to notetype '{current_model.get('name', current_mid)}'"
                                )
                            else:
                                problem_notes.append(
                                    f"Note {note_guid}: current notetype {current_mid} not found in collection"
                                )
                                continue

                        if current_uuid == target_uuid:
                            continue

                        target_model_dict = uuid_to_model_dict.get(target_uuid)
                        if not target_model_dict:
                            problem_notes.append(
                                f"Note {note_guid}: target model {target_uuid} not found"
                            )
                            continue

                        target_mid = target_model_dict.get("id")
                        if not target_mid:
                            problem_notes.append(
                                f"Note {note_guid}: target model {target_uuid} has no ID"
                            )
                            continue

                        change_key = (current_mid, target_mid)
                        if change_key not in note_type_changes:
                            note_type_changes[change_key] = []
                        note_type_changes[change_key].append(note_id)

                except Exception as e:
                    logger.warning(
                        f"Error processing note batch {i//LARGE_BATCH_SIZE + 1}: {e}"
                    )
                    problem_notes.append(f"Note batch {i//LARGE_BATCH_SIZE + 1}: {e}")
                    continue

            logger.info(
                f"Found {len(note_type_changes)} different notetype changes to apply"
            )

            # todo report these issues to the user in a dialog
            if problem_notes:
                logger.warning(
                    f"Found {len(problem_notes)} problematic notes that were skipped"
                )
                for problem in problem_notes[:10]:
                    logger.warning(problem)
                if len(problem_notes) > 10:
                    logger.warning(f"... and {len(problem_notes) - 10} more")

            success = True
            total_notes_changed = 0
            notes_requiring_review = []

            if problem_notes:
                failed_operations.extend(problem_notes)
                success = False

            if note_type_changes:
                self._preserve_local_fields_for_related_migrations(
                    collection, all_local_models, note_type_changes
                )

            for (old_mid, new_mid), note_ids in note_type_changes.items():
                if not note_ids:
                    continue

                try:
                    # Get model info (already cached)
                    old_model_dict = all_local_models.get(old_mid)
                    new_model_dict = all_local_models.get(new_mid)

                    if not old_model_dict or not new_model_dict:
                        logger.warning(
                            f"Could not find models for change {old_mid} -> {new_mid}"
                        )
                        success = False
                        continue

                    # Check if this change might cause data loss
                    requires_review = self._assess_change_risk(
                        old_model_dict, new_model_dict
                    )

                    if requires_review:
                        old_name = old_model_dict.get("name", "unknown")
                        new_name = new_model_dict.get("name", "unknown")
                        notes_requiring_review.append(
                            f"Notetype change '{old_name}' -> '{new_name}' ({len(note_ids)} notes)"
                        )

                    batch_success = self._apply_notetype_change_optimized(
                        collection, old_mid, new_mid, note_ids
                    )
                    if batch_success:
                        total_notes_changed += len(note_ids)
                        logger.info(
                            f"Successfully changed {len(note_ids)} notes from {old_model_dict.get('name')} to {new_model_dict.get('name')}"
                        )
                    else:
                        success = False

                except Exception as e:
                    failed_operations.append(
                        f"Notetype change {old_mid} -> {new_mid}: {e}"
                    )
                    logger.error(
                        f"Failed to change notetype for {len(note_ids)} notes: {e}",
                        exc_info=True,
                    )
                    _report_exception(e)
                    success = False

            # Report results and any required manual review
            if total_notes_changed > 0:
                logger.info(
                    f"Successfully changed {total_notes_changed} notes to new notetypes"
                )

            if notes_requiring_review:
                logger.warning(
                    "MANUAL REVIEW REQUIRED for the following notetype changes:"
                )
                for review_note in notes_requiring_review:
                    logger.warning(f"  {review_note}")
                logger.warning(
                    "Please manually check these notes and consider reverting to backup if data is incorrect"
                )

            return success

        except Exception as e:
            failed_operations.append(f"Note type changes: {e}")
            logger.error(f"Error in notetype changes: {e}", exc_info=True)
            _report_exception(e)
            return False

    def _migration_is_related(self, old_model: Dict, new_model: Dict) -> bool:
        """Whether a migration is the "same" notetype re-homed to a new name.

        Only then are old-only fields worth keeping: a user who manually
        switched a note to a different notetype should not pollute the deck's
        target notetype with that type's fields.
        """
        old_name = old_model.get("name", "")
        new_name = new_model.get("name", "")
        if not old_name or not new_name:
            return False
        return (
            self._is_anki_duplicate_name(old_name, new_name)
            or self._is_anki_duplicate_name(new_name, old_name)
            or new_name.lower().startswith(f"{old_name.lower()} (ankicollab)")
            or old_name.lower().startswith(f"{new_name.lower()} (ankicollab)")
        )

    def _preserve_local_fields_for_related_migrations(
        self, collection, all_local_models, note_type_changes
    ):
        """Append old-only fields to the target before a related migration.

        ``change_notetype_of_notes`` can only move values into existing target
        fields. Without this, an incompatible local twin's custom fields would
        be discarded when its notes are migrated to the deck notetype.
        """
        extras_by_target = {}
        for old_mid, new_mid in note_type_changes:
            if old_mid == new_mid:
                continue
            old_model = all_local_models.get(old_mid)
            new_model = all_local_models.get(new_mid)
            if not old_model or not new_model:
                continue
            if not self._migration_is_related(old_model, new_model):
                continue
            new_names = {field["name"].lower() for field in new_model.get("flds", [])}
            extras = extras_by_target.setdefault(new_mid, {})
            for field in old_model.get("flds", []):
                lowered = field["name"].lower()
                if lowered not in new_names:
                    extras[lowered] = field

        for new_mid, extras in extras_by_target.items():
            target = all_local_models.get(new_mid)
            if not target or not extras:
                continue
            fields = list(target.get("flds", []))
            existing = {field["name"].lower() for field in fields}
            appended = []
            for lowered, field in extras.items():
                if lowered in existing:
                    continue
                clone = copy.deepcopy(field)
                clone["ord"] = len(fields)
                fields.append(clone)
                existing.add(lowered)
                appended.append(clone["name"])

            if not appended:
                continue

            target = copy.deepcopy(target)
            target["flds"] = fields
            collection.models.update_dict(target)
            saved = collection.models.get(new_mid) or target
            all_local_models[new_mid] = saved
            uuid_value = saved.get(UUID_FIELD_NAME)
            note_model = None
            if self.metadata:
                note_model = self.metadata.models.get(uuid_value)
                if note_model is None:
                    note_model = next(
                        (
                            model
                            for model in self.metadata.models.values()
                            if model.get_uuid() == uuid_value
                            or model.anki_dict.get("id") == new_mid
                        ),
                        None,
                    )
            if note_model:
                note_model.anki_dict["flds"] = saved.get("flds", fields)
                for name in appended:
                    if name not in note_model.local_only_field_names:
                        note_model.local_only_field_names.append(name)
            logger.info(
                f"Preserving local-only fields {appended} on notetype "
                f"'{saved.get('name', new_mid)}' for note migration"
            )

    def _assess_change_risk(self, old_model: Dict, new_model: Dict) -> bool:
        """
        Assesses whether a notetype change might cause data loss requiring manual review.
        """
        try:
            old_fields = [f["name"].lower() for f in old_model.get("flds", [])]
            new_fields = [f["name"].lower() for f in new_model.get("flds", [])]

            # Check for removed fields (potential data loss)
            removed_fields = set(old_fields) - set(new_fields)
            if removed_fields:
                return True

            # Check for significant field reordering (potential mapping issues)
            if len(old_fields) > 1 and len(new_fields) > 1:
                # Check if field order changed significantly
                common_fields = [f for f in old_fields if f in new_fields]
                if len(common_fields) >= 2:
                    old_positions = {
                        field: i
                        for i, field in enumerate(old_fields)
                        if field in common_fields
                    }
                    new_positions = {
                        field: i
                        for i, field in enumerate(new_fields)
                        if field in common_fields
                    }

                    # Count position changes
                    position_changes = sum(
                        1
                        for field in common_fields
                        if old_positions[field] != new_positions[field]
                    )
                    if (
                        position_changes > len(common_fields) // 2
                    ):  # More than half changed positions
                        return True

            return False

        except Exception:
            # If we can't assess risk, err on the side of caution
            return True

    def _apply_notetype_change_optimized(
        self, collection: Collection, old_mid: int, new_mid: int, note_ids: List[int]
    ) -> bool:
        """
        Optimized version of notetype change for large batches.
        Uses larger batch sizes and optimized field mapping lookups.
        """
        if not note_ids:
            return True

        OPTIMIZED_BATCH_SIZE = 5000
        total_success = True

        for i in range(0, len(note_ids), OPTIMIZED_BATCH_SIZE):
            batch = note_ids[i : i + OPTIMIZED_BATCH_SIZE]
            try:
                batch_success = self._apply_notetype_change(
                    collection, old_mid, new_mid, batch
                )
                if not batch_success:
                    logger.warning(
                        f"Large batch {i//OPTIMIZED_BATCH_SIZE + 1} failed, trying smaller batches"
                    )
                    # Fallback to smaller batches if large batch fails
                    for j in range(0, len(batch), CHUNK_SIZE):
                        mini_batch = batch[j : j + CHUNK_SIZE]
                        try:
                            mini_success = self._apply_notetype_change(
                                collection, old_mid, new_mid, mini_batch
                            )
                            if not mini_success:
                                total_success = False
                        except Exception as e:
                            logger.error(f"Mini-batch failed: {e}", exc_info=True)
                            _report_exception(e)
                            total_success = False
                else:
                    # Large batch succeeded
                    logger.debug(
                        f"Successfully processed large batch of {len(batch)} notes"
                    )
            except Exception as e:
                logger.error(
                    f"Exception in optimized batch {i//OPTIMIZED_BATCH_SIZE + 1}: {e}",
                    exc_info=True,
                )
                _report_exception(e)
                total_success = False

        return total_success

    def _apply_notetype_change(
        self, collection: Collection, old_mid: int, new_mid: int, note_ids: List[int]
    ) -> bool:
        """
        Applies a notetype change to a group of notes using modern API with intelligent field mapping.
        Automatically maps fields by name with fallback strategies to prevent data loss.
        """
        try:
            # Get both old and new notetypes with proper type handling
            old_notetype = collection.models.get(NotetypeId(old_mid))
            new_notetype = collection.models.get(NotetypeId(new_mid))

            if not old_notetype or not new_notetype:
                logger.error(f"Could not find notetypes: old={old_mid}, new={new_mid}")
                return False

            old_name = old_notetype.get("name", f"ID{old_mid}")
            new_name = new_notetype.get("name", f"ID{new_mid}")

            # The mapping is relative to the note's *own* old notetype, so it is
            # always derived from the two notetypes being connected. -1 is
            # Anki's sentinel for "new field, no source value".
            field_map = [
                -1 if index is None else index
                for index in NoteModel._build_intelligent_field_map(
                    old_notetype, new_notetype
                )[: len(new_notetype.get("flds", []))]
            ]

            # Get current schema with error handling
            try:
                if collection.db:
                    current_schema = collection.db.scalar("select scm from col")
                else:
                    current_schema = 0
            except Exception as e:
                logger.warning(f"Could not get current schema: {e}, using 0")
                current_schema = 0

            # Create the change request with our intelligent mapping
            request = ChangeNotetypeRequest(
                note_ids=note_ids,
                old_notetype_id=old_mid,
                new_notetype_id=new_mid,
                current_schema=current_schema,
                new_fields=field_map,
            )

            # Apply the change
            collection.models.change_notetype_of_notes(request)

            logger.info(
                f"Successfully changed {len(note_ids)} notes from '{old_name}' to '{new_name}'"
            )
            return True

        except Exception as e:
            logger.error(
                f"Failed to apply notetype change {old_mid} -> {new_mid}: {e}",
                exc_info=True,
            )
            # Log the error but don't lose notes - they keep their old notetype
            _report_exception(e)
            return False

    def _validate_notetype_operations(
        self, collection: Collection, failed_operations: List[str]
    ) -> bool:
        """
        Validates that all notetype operations completed successfully using UUID-based checks.
        Ensures UUID_FIELD_NAME preservation was successful.
        """
        try:
            # Check that all required notetypes exist
            missing_notetypes = []
            uuid_validation_failures = []
            fetcher = UuidFetcher(collection)

            # Ensure metadata exists
            if not self.metadata or not self.metadata.models:
                logger.warning("No metadata models available for validation")
                return True

            for note_model in self.metadata.models.values():
                model_uuid = note_model.get_uuid()
                model_name = note_model.anki_dict.get("name", "unknown")

                # Try to find the model by UUID
                actual_notetype = fetcher.get_model(model_uuid)
                if not actual_notetype:
                    missing_notetypes.append(f"{model_name} ({model_uuid})")
                else:
                    if UUID_FIELD_NAME not in actual_notetype:
                        uuid_validation_failures.append(f"{model_name} ({model_uuid})")
                    elif actual_notetype.get(UUID_FIELD_NAME) != model_uuid:
                        uuid_validation_failures.append(
                            f"{model_name} (UUID mismatch: expected {model_uuid}, got {actual_notetype.get(UUID_FIELD_NAME)})"
                        )

            if missing_notetypes:
                failed_operations.append(
                    f"Missing notetypes after operations: {missing_notetypes}"
                )
                logger.error(
                    f"Validation failed: missing notetypes {missing_notetypes}"
                )
                return False

            if uuid_validation_failures:
                failed_operations.append(
                    f"UUID validation failures: {uuid_validation_failures}"
                )
                logger.error(
                    f"Critical: UUID field validation failed for {uuid_validation_failures}"
                )
                # This is critical for cross-user compatibility
                return False

            return True

        except Exception as e:
            failed_operations.append(f"Validation: {e}")
            logger.error(f"Error in notetype validation: {e}", exc_info=True)
            _report_exception(e)
            return False

    def _are_notetypes_compatible(
        self, remote_model: NoteModel, local_notetype: Dict
    ) -> bool:
        """
        Determines if two notetypes are compatible for merging using UUID-based approach.
        """
        try:
            # Check if this is a projektanki note type (preserve templates)
            remote_notetype = remote_model.anki_dict
            note_type_name = remote_notetype.get("name", "").lower()
            should_preserve_templates = "projektanki" in note_type_name

            if should_preserve_templates:
                # For projektanki: we do a very lenient fields-only check
                return self._check_fields_compatible(remote_notetype, local_notetype)
            else:
                # For non-projektanki: we ensure full compatibility in both fields and templates
                local_for_comparison = local_notetype
                if (
                    local_notetype.get("name")
                    and remote_notetype.get("name")
                    and self._is_anki_duplicate_name(
                        local_notetype["name"], remote_notetype["name"]
                    )
                ):
                    local_for_comparison = {
                        **local_notetype,
                        "name": remote_notetype.get("name", ""),
                    }
                return not remote_model._detect_changes_needed(
                    local_for_comparison, False
                )

        except Exception:
            return False

    def _check_fields_compatible(
        self, remote_notetype: Dict, local_notetype: Dict
    ) -> bool:
        """Check if field structures are compatible (projektanki approach)

        Considers notetypes compatible if:
        1. All remote fields exist in local notetype (exact match)
        2. Local notetype can have additional fields
        """
        try:
            remote_fields = [f["name"] for f in remote_notetype.get("flds", [])]
            local_fields = [f["name"] for f in local_notetype.get("flds", [])]

            # Check if all remote fields exist in the local notetype
            # Local can have additional custom fields users added - that's fine
            remote_fields_set = set(remote_fields)
            local_fields_set = set(local_fields)

            # Compatible if remote is a subset of local (or equal)
            is_compatible = remote_fields_set.issubset(local_fields_set)

            if is_compatible and len(local_fields) > len(remote_fields):
                extra_fields = local_fields_set - remote_fields_set
                logger.info(
                    f"Local notetype has {len(extra_fields)} additional fields: {list(extra_fields)} - this is compatible"
                )

            return is_compatible
        except Exception:
            return False

    def save_metadata(self, collection: Collection, home_deck: Optional[str] = None):
        """
        Saves deck-related metadata (deck configurations) and handles notetype management.
        """

        # Handle notetype changes first (create/update notetypes and change existing notes)
        if not self.handle_notetype_changes(collection):
            raise NotetypeSaveError(
                "Notetype changes could not be applied safely - aborting import"
            )

        # Save deck configurations
        if self.metadata and self.metadata.deck_configs:
            for config in self.metadata.deck_configs.values():
                config.save_to_collection(collection)

        deck_name = self.anki_dict.get("name", "Unknown Deck")
        self._save_deck(collection, "", home_deck, deck_name)

    def save_decks_and_notes_bulk(
        self, collection, progress_tracker, import_config: ImportConfig
    ):
        """
        New bulk import strategy:
        1. Collect all notes from entire deck tree
        2. Bulk import all notes to root deck
        3. Create deck structure
        4. Move notes to correct decks
        5. Start media download in background

        This method includes periodic collection availability checks to abort gracefully
        if the collection is closed during the operation.
        """
        # Validate inputs
        if not collection:
            raise ValueError("Collection is required")
        if not import_config:
            raise ValueError("Import config is required")
        if not self.metadata:
            raise ValueError("Deck metadata is required")
        self.keep_empty_subdecks = getattr(import_config, "keep_empty_subdecks", False)

        # Track temp deck for guaranteed cleanup
        temp_deck_id = None
        temp_deck_name = None
        current_phase = "initialization"
        notes_in_temp_deck = 0

        try:
            # Initial collection check
            check_collection_or_abort("initialization")

            # Add Sentry breadcrumb for import start
            try:
                sentry_sdk.add_breadcrumb(
                    category="deck_import",
                    message="Starting bulk deck import",
                    level="info",
                    data={
                        "deck_hash": import_config.deck_hash,
                        "home_deck": import_config.home_deck,
                        "new_notes_home_deck": import_config.new_notes_home_deck,
                    },
                )
            except Exception as sentry_error:
                logger.error(f"Failed to add Sentry breadcrumb: {sentry_error}")

            current_phase = "note_collection"
            all_notes = []
            note_to_deck_map = {}  # note_uuid -> full_deck_name
            logger.info("Starting collection of notes...")
            self._collect_all_notes(
                all_notes, note_to_deck_map, "", import_config.home_deck
            )

            if not all_notes:
                logger.info("No notes to import")
                return 0, {"success": True, "downloaded": 0, "skipped": 0}

            # Add Sentry breadcrumb for note collection
            try:
                sentry_sdk.add_breadcrumb(
                    category="deck_import",
                    message=f"Collected {len(all_notes)} notes",
                    level="info",
                    data={"phase": current_phase, "note_count": len(all_notes)},
                )
            except Exception as sentry_error:
                logger.error(f"Failed to add Sentry breadcrumb: {sentry_error}")

            current_phase = "note_processing"
            # Check collection is still available before processing notes
            check_collection_or_abort(current_phase)
            progress_tracker.set_phase_label("Processing notes...")
            logger.info("Starting bulk processing of notes...")
            status_cur, temp_deck_id, temp_deck_name = self._bulk_process_all_notes(
                collection,
                all_notes,
                import_config,
                progress_tracker,
                note_to_deck_map,
            )
            notes_in_temp_deck = status_cur

            # Add Sentry breadcrumb for note processing
            try:
                sentry_sdk.add_breadcrumb(
                    category="deck_import",
                    message=f"Processed {status_cur} notes into temp deck",
                    level="info",
                    data={
                        "phase": current_phase,
                        "temp_deck_name": temp_deck_name,
                        "notes_processed": status_cur,
                    },
                )
            except Exception as sentry_error:
                logger.error(f"Failed to add Sentry breadcrumb: {sentry_error}")

            current_phase = "deck_structure_creation"
            # Check collection is still available before creating deck structure
            check_collection_or_abort(current_phase)
            progress_tracker.set_phase_label("Creating deck structure...")
            server_root_name = self.anki_dict.get("name", "Unknown Deck")
            logger.info(f"Creating deck structure with root name: {server_root_name}")
            root_deck_name = self._create_deck_structure(
                collection, "", import_config.home_deck, server_root_name
            )

            # Add Sentry breadcrumb for deck structure
            try:
                sentry_sdk.add_breadcrumb(
                    category="deck_import",
                    message="Created deck structure",
                    level="info",
                    data={"phase": current_phase, "root_deck": root_deck_name},
                )
            except Exception as sentry_error:
                logger.error(f"Failed to add Sentry breadcrumb: {sentry_error}")

            current_phase = "note_organization"
            # Check collection is still available before organizing notes
            check_collection_or_abort(current_phase)
            progress_tracker.set_phase_label("Organizing notes into decks...")
            logger.info("Organizing notes into decks based on collected mapping...")
            Note._move_notes_to_decks(collection, note_to_deck_map, temp_deck_id)
            self.root_deck_id = collection.decks.id(root_deck_name)

            # Add Sentry breadcrumb for note organization
            try:
                sentry_sdk.add_breadcrumb(
                    category="deck_import",
                    message="Organized notes into decks",
                    level="info",
                    data={"phase": current_phase, "root_deck_id": self.root_deck_id},
                )
            except Exception as sentry_error:
                logger.error(f"Failed to add Sentry breadcrumb: {sentry_error}")

            current_phase = "temp_deck_cleanup"
            if temp_deck_id:
                self._cleanup_temp_deck(
                    collection, temp_deck_id, temp_deck_name, "success"
                )
                temp_deck_id = None  # Mark as cleaned up

            current_phase = "media_processing"
            media_files = self.get_media_file_list(
                data_from_models=True, include_children=True
            )

            if media_files:
                # Path traversal protection: only allow safe basenames without directory separators
                media_files = [f for f in media_files if _is_safe_media_filename(f)]
                # Check which files actually need downloading
                dir_path = collection.media.dir()
                missing_files = [
                    f
                    for f in media_files
                    if not os.path.exists(os.path.join(dir_path, f))
                ]

                if missing_files:
                    progress_tracker.set_phase_label("Preparing media download...")
                    progress_tracker.update_media_progress(0, len(missing_files))
                    media_result = {
                        "success": True,
                        "downloaded": 0,
                        "skipped": len(media_files) - len(missing_files),
                        "deck_hash": import_config.deck_hash,
                        "missing_files": missing_files,
                    }
                else:
                    # All files present - update progress to show completion
                    progress_tracker.update_media_progress(len(media_files), 0)
                    media_result = {
                        "success": True,
                        "downloaded": 0,
                        "skipped": len(media_files),
                    }
            else:
                media_result = {
                    "success": True,
                    "downloaded": 0,
                    "skipped": 0,
                }

            logger.info(
                f"Bulk import completed successfully: {status_cur} notes imported"
            )
            return status_cur, media_result

        except OperationAbortedError as e:
            # Graceful abort - collection was closed during operation
            logger.warning(f"Import aborted gracefully at phase '{e.phase}': {str(e)}")

            # Add Sentry breadcrumb for graceful abort
            try:
                sentry_sdk.add_breadcrumb(
                    category="deck_import",
                    message=f"Import aborted gracefully at {e.phase}",
                    level="warning",
                    data={
                        "phase": e.phase,
                        "temp_deck_name": temp_deck_name,
                        "notes_in_temp_deck": notes_in_temp_deck,
                    },
                )
            except Exception:
                pass

            # Re-raise as a specific abort error that won't be treated as a failure
            raise

        except DeckImportCancelled:
            logger.info("Deck import cancelled by user")
            raise

        except Exception as e:
            error_context = {
                "phase": current_phase,
                "deck_hash": import_config.deck_hash,
                "home_deck": import_config.home_deck,
                "new_notes_home_deck": import_config.new_notes_home_deck,
                "temp_deck_name": temp_deck_name,
                "notes_in_temp_deck": notes_in_temp_deck,
                "error_type": type(e).__name__,
                "error_message": str(e),
            }

            logger.error(
                f"Error in bulk import at phase '{current_phase}': {str(e)}",
                extra=error_context,
            )

            try:
                sentry_sdk.set_context("import_failure", error_context)
            except Exception as sentry_error:
                logger.error(f"Failed to report to Sentry: {sentry_error}")
            _report_exception(e)

            raise ImportError(f"Bulk import failed at {current_phase}: {str(e)}") from e

        finally:
            if temp_deck_id:
                try:
                    self._cleanup_temp_deck(
                        collection,
                        temp_deck_id,
                        temp_deck_name,
                        f"finally_block_after_{current_phase}",
                    )
                except Exception as cleanup_error:
                    logger.error(
                        f"Failed to cleanup temp deck in finally block: {cleanup_error}",
                        exc_info=True,
                    )
                    _report_exception(cleanup_error)

    def _collect_all_notes(
        self, all_notes, note_to_deck_map, parent_name, home_deck, server_root_name=None
    ):
        """Recursively collect all notes and build note->deck mapping with smart subdeck mapping"""
        # For root deck, establish the server root name for mapping
        if not parent_name and not server_root_name:
            server_root_name = self.anki_dict["name"]

        full_name = self._get_full_deck_name(parent_name, home_deck, server_root_name)

        # Add this deck's notes
        for note in self.notes:
            note_uuid = note.get_uuid()
            if note_uuid and note_uuid in note_to_deck_map:
                logger.warning(
                    f"Duplicate note {note_uuid} in deck '{full_name}' ignored; "
                    f"it is already assigned to "
                    f"'{note_to_deck_map[note_uuid]}'"
                )
                continue
            all_notes.append(note)
            note_to_deck_map[note_uuid] = full_name

        # Recursively process children, passing the server root name
        for child in self.children:
            child._collect_all_notes(
                all_notes, note_to_deck_map, full_name, None, server_root_name
            )

    def _get_full_deck_name(self, parent_name, home_deck, server_root_name=None):
        """Get the full deck name with smart subdeck mapping

        Args:
            parent_name: The parent deck name being built
            home_deck: User's configured home deck (only for root)
            server_root_name: Original server root deck name for mapping
        """
        current_deck_name = self.anki_dict.get("name", "Unknown Deck")

        # Root deck: use home deck if specified
        if not parent_name and home_deck:
            return home_deck

        # For subdecks: implement smart mapping
        if parent_name and home_deck and server_root_name:
            # Check if parent_name starts with home_deck (we're in the mapped structure)
            if parent_name.startswith(home_deck):
                # Continue building under home deck structure
                result = f"{parent_name}{self.DECK_NAME_DELIMITER}{current_deck_name}"
                return result
            else:
                # This shouldn't happen in normal flow, fallback to standard behavior
                result = f"{parent_name}{self.DECK_NAME_DELIMITER}{current_deck_name}"
                logger.warning(
                    f"Unexpected subdeck mapping: {current_deck_name} -> {result}"
                )
                return result

        # Standard behavior for non-mapped scenarios
        result = (
            parent_name + self.DECK_NAME_DELIMITER if parent_name else ""
        ) + current_deck_name
        return result

    def _bulk_process_all_notes(
        self, collection, all_notes, import_config, progress_tracker, note_to_deck_map
    ):
        """Process all notes in bulk with optimized database operations"""
        int_time = anki.utils.int_time()
        total_notes = len(all_notes)

        note_uuid_cache = {}  # note -> uuid mapping to avoid repeated calls
        note_uuids = []
        for note in all_notes:
            uuid = note.get_uuid()
            note_uuid_cache[note] = uuid
            note_uuids.append(uuid)

        existing_notes = []
        for i in range(0, len(note_uuids), CHUNK_SIZE):
            chunk = note_uuids[i : i + CHUNK_SIZE]
            placeholders = ",".join("?" * len(chunk))
            try:
                existing_notes += collection.db.all(
                    f"SELECT guid, id FROM notes WHERE guid IN ({placeholders})", *chunk
                )
            except Exception as e:
                logger.warning(f"Error fetching existing notes chunk: {e}")
                continue

        existing_note_set = set(guid for guid, _ in existing_notes)
        existing_note_map = {guid: nid for guid, nid in existing_notes}

        has_separate_new_notes_deck = bool(
            import_config.new_notes_home_deck
            and import_config.new_notes_home_deck.strip()
            and import_config.new_notes_home_deck != import_config.home_deck
        )

        home_deck_prefix = None
        home_deck_prefix_len = 0
        if has_separate_new_notes_deck:
            home_deck = import_config.home_deck or ""
            if home_deck:
                home_deck_prefix = home_deck
                home_deck_prefix_len = len(home_deck)

        notes_by_model_new = defaultdict(list)  # model_uuid -> [new_notes]
        notes_by_model_update = defaultdict(list)  # model_uuid -> [update_notes]

        # Ensure metadata exists
        if not self.metadata:
            logger.error("No metadata available for processing notes")
            return 0, None, None

        # Single iteration to do everything at once
        for note in all_notes:
            note_uuid = note_uuid_cache[note]
            note_model_uuid = note.note_model_uuid

            # Skip notes with missing models upfront
            if note_model_uuid not in self.metadata.models:
                logger.warning(
                    f"Note model {note_model_uuid} not found in metadata, skipping note {note_uuid}"
                )
                continue

            # Update deck mapping for this note
            target_deck = note_to_deck_map.get(note_uuid)
            if target_deck:
                if note_uuid in existing_note_set:
                    # Existing note - keep original mapping
                    pass  # target_deck already correct
                else:
                    # New note - apply new notes deck mapping if configured
                    if (
                        has_separate_new_notes_deck
                        and home_deck_prefix
                        and (
                            target_deck == home_deck_prefix
                            or target_deck.startswith(
                                f"{home_deck_prefix}{self.DECK_NAME_DELIMITER}"
                            )
                        )
                    ):
                        relative_path = target_deck[home_deck_prefix_len:].lstrip(
                            self.DECK_NAME_DELIMITER
                        )
                        if relative_path:
                            note_to_deck_map[note_uuid] = (
                                f"{import_config.new_notes_home_deck}{self.DECK_NAME_DELIMITER}{relative_path}"
                            )
                        else:
                            note_to_deck_map[note_uuid] = (
                                import_config.new_notes_home_deck
                            )
                    elif has_separate_new_notes_deck:
                        note_to_deck_map[note_uuid] = import_config.new_notes_home_deck

            # Categorize note by model and new/update status
            if note_uuid in existing_note_set:
                notes_by_model_update[note_model_uuid].append(note)
            else:
                notes_by_model_new[note_model_uuid].append(note)

        import uuid as uuid_module

        temp_deck_name = f"_ankicollab_import_{uuid_module.uuid4().hex[:8]}"
        self._remove_stale_empty_temp_decks(collection)
        self.root_deck_id = collection.decks.id(temp_deck_name)

        logger.info(
            f"Created temporary deck '{temp_deck_name}' with ID {self.root_deck_id}"
        )

        processed_count = 0
        progress_update_interval = max(
            1, total_notes // 20
        )  # Update progress ~20 times total

        all_new_notes = []
        all_update_notes = []

        # Process all model groups
        all_model_uuids = set(notes_by_model_new.keys()) | set(
            notes_by_model_update.keys()
        )

        for note_model_uuid in all_model_uuids:
            try:
                note_model = self.metadata.models.get(note_model_uuid)
                if not note_model:
                    logger.warning(
                        f"Note model {note_model_uuid} not found in metadata, skipping notes"
                    )
                    continue

                model_new_notes = notes_by_model_new.get(note_model_uuid, [])
                model_update_notes = notes_by_model_update.get(note_model_uuid, [])

                total_model_notes = len(model_new_notes) + len(model_update_notes)
                logger.info(
                    f"Processing {total_model_notes} notes for model {note_model.anki_dict.get('name', 'unknown')} ({len(model_new_notes)} new, {len(model_update_notes)} updates)"
                )

                if model_new_notes:
                    self._batch_process_new_notes(
                        model_new_notes,
                        collection,
                        note_model,
                        import_config,
                        int_time,
                    )
                    all_new_notes.extend(model_new_notes)

                if model_update_notes:
                    self._batch_process_update_notes(
                        model_update_notes,
                        collection,
                        note_model,
                        import_config,
                        int_time,
                        existing_note_map,
                    )
                    all_update_notes.extend(model_update_notes)

                processed_count += total_model_notes

                if (
                    processed_count % progress_update_interval == 0
                    or processed_count == total_notes
                ):
                    progress_tracker.update_notes_progress(processed_count)
                    if mw.progress.want_cancel():
                        self._cleanup_temp_deck(
                            collection,
                            self.root_deck_id,
                            temp_deck_name,
                            "user_cancel",
                        )
                        raise DeckImportCancelled()

            except DeckImportCancelled:
                raise
            except Exception as e:
                logger.warning(f"Error processing note model {note_model_uuid}: {e}")
                continue

        try:
            if all_new_notes:
                Note.bulk_add_notes(
                    collection, all_new_notes, self.root_deck_id, import_config
                )
                # Restore original creation timestamps for new notes
                self._restore_original_note_ids(collection, all_new_notes)

            if all_update_notes:
                Note._bulk_update_notes_preserving_placement(
                    collection, all_update_notes, note_to_deck_map, import_config
                )

        except Exception as e:
            logger.error(f"Error in bulk note operations: {e}", exc_info=True)
            self._cleanup_temp_deck(
                collection, self.root_deck_id, temp_deck_name, "bulk_write_failure"
            )
            _report_exception(e)
            raise

        # Record note counts for the completion tooltip
        self._last_import_notes_new = len(all_new_notes)
        self._last_import_notes_updated = len(all_update_notes)

        # Return temp deck info along with count for cleanup
        return processed_count, self.root_deck_id, temp_deck_name

    def _remove_stale_empty_temp_decks(self, collection):
        """Remove empty temp decks left behind by an interrupted import.

        A deck that still has cards is never touched: those notes are not lost
        silently. Only this import's reserved prefix is considered.
        """
        try:
            stale = []
            for entry in collection.decks.all_names_and_ids():
                if not entry.name.startswith("_ankicollab_import_"):
                    continue
                try:
                    if (
                        collection.decks.card_count(entry.id, include_subdecks=True)
                        == 0
                    ):
                        stale.append(entry.id)
                except Exception:
                    continue
            if stale:
                collection.decks.remove(stale)
                logger.info(f"Removed {len(stale)} stale empty temp deck(s)")
        except Exception as e:
            logger.warning(f"Could not clean stale temp decks: {e}")

    def _cleanup_temp_deck(self, collection, temp_deck_id, temp_deck_name, context):
        """
        Clean up temporary import deck with comprehensive error handling and reporting.

        Args:
            collection: Anki collection
            temp_deck_id: ID of the temporary deck to clean up
            temp_deck_name: Name of the temporary deck (for logging)
            context: Context string describing when/why cleanup is happening
        """
        if not temp_deck_id:
            logger.debug(f"No temp deck to clean up (context: {context})")
            return

        try:
            # Check if deck still exists
            deck_exists = False
            try:
                deck = collection.decks.get(temp_deck_id, default=False)
                deck_exists = deck is not None
            except Exception:
                deck_exists = False

            if not deck_exists:
                logger.info(
                    f"Temp deck {temp_deck_name} (ID: {temp_deck_id}) already deleted (context: {context})"
                )
                return

            # Check how many cards are in the temp deck
            card_count = collection.decks.card_count(
                temp_deck_id, include_subdecks=True
            )

            if card_count > 0:
                # This is unexpected and important to know about
                logger.warning(
                    f"Temp deck {temp_deck_name} still contains {card_count} cards during cleanup! "
                    f"Context: {context}. This may indicate notes weren't moved correctly."
                )
                try:
                    sentry_sdk.add_breadcrumb(
                        category="deck_import",
                        message=f"Temp deck cleanup found {card_count} cards still present",
                        level="warning",
                        data={
                            "temp_deck_name": temp_deck_name,
                            "temp_deck_id": temp_deck_id,
                            "card_count": card_count,
                            "cleanup_context": context,
                        },
                    )
                    return  # Do not delete deck if it still has cards
                except Exception as sentry_error:
                    logger.error(f"Failed to add Sentry breadcrumb: {sentry_error}")
                    return  # Still do not delete deck if cards present
            else:
                logger.info(
                    f"Cleaning up empty temp deck {temp_deck_name} (context: {context})"
                )

            # Remove the temporary deck
            collection.decks.remove([temp_deck_id])
            logger.info(
                f"Successfully removed temp deck {temp_deck_name} (ID: {temp_deck_id})"
            )

        except Exception as e:
            logger.error(
                f"Error cleaning up temp deck {temp_deck_name} (context: {context}): {e}",
                exc_info=True,
            )
            _report_exception(
                e,
                contexts={
                    "temp_deck_cleanup": {
                        "temp_deck_name": temp_deck_name,
                        "temp_deck_id": temp_deck_id,
                        "cleanup_context": context,
                        "error_type": type(e).__name__,
                    }
                },
            )

    def _batch_process_new_notes(
        self,
        notes_batch,
        collection,
        note_model,
        import_config,
        int_time,
    ):
        """Batch process new notes for better performance"""
        self._batch_process_notes(
            notes_batch,
            collection,
            note_model,
            import_config,
            int_time,
            is_new=True,
            existing_note_map=None,
        )

    def _batch_process_update_notes(
        self,
        notes_batch,
        collection,
        note_model,
        import_config,
        int_time,
        existing_note_map,
    ):
        """Batch process update notes for better performance"""
        self._batch_process_notes(
            notes_batch,
            collection,
            note_model,
            import_config,
            int_time,
            is_new=False,
            existing_note_map=existing_note_map,
        )

    def _batch_process_notes(
        self,
        notes_batch,
        collection,
        note_model,
        import_config,
        int_time,
        is_new,
        existing_note_map,
    ):
        """Unified batch processing for notes with error handling and fallback"""

        def process_single_note(note):
            """Process a single note - extracted for reuse in fallback"""
            if is_new:
                note.anki_object = AnkiNote(collection, note_model.anki_dict)
            else:
                note_uuid = note.get_uuid()
                note.anki_object = AnkiNote(collection, id=existing_note_map[note_uuid])

            note.handle_import_config_changes(import_config, note_model, is_new=is_new)

            # Store original ID for new notes before removing it
            # For existing notes we must never overwrite the current Anki note ID
            if is_new and "id" in note.anki_object_dict:
                raw_id = note.anki_object_dict["id"]
                if _is_valid_positive_int(raw_id):
                    note._original_id = raw_id
                note.anki_object_dict.pop("id", None)
            elif "id" in note.anki_object_dict:
                note.anki_object_dict.pop("id", None)
            safe_note_attrs = {
                key: value
                for key, value in note.anki_object_dict.items()
                if key in _SAFE_ANKI_NOTE_ATTRS
            }
            note.anki_object.__dict__.update(safe_note_attrs)

            model_id = note_model.anki_dict.get("id")
            if model_id is None or model_id == 0:
                # Try to fetch the model ID by UUID as last resort
                fetcher = UuidFetcher(collection)
                saved_model = fetcher.get_model(note_model.get_uuid())
                if saved_model and saved_model.get("id"):
                    model_id = saved_model["id"]
                    note_model.anki_dict["id"] = model_id
                    logger.warning(
                        f"Had to fetch model ID {model_id} for note processing"
                    )
                else:
                    raise ValueError(
                        f"No valid model ID found for notetype {note_model.anki_dict.get('name', 'unknown')}"
                    )

            note.anki_object.mid = model_id
            note.anki_object.mod = int_time

        processed = []
        try:
            # Try batch processing first
            for note in notes_batch:
                process_single_note(note)
                processed.append(note)
        except Exception as e:
            note_type = "new" if is_new else "update"
            logger.warning(f"Error in batch processing {note_type} notes: {e}")
            failed_note = notes_batch[len(processed)]
            logger.warning(
                f"Error processing individual {note_type} note {failed_note.get_uuid()}: {e}"
            )
            for note in notes_batch[len(processed) + 1 :]:
                try:
                    process_single_note(note)
                    processed.append(note)
                except Exception as note_error:
                    logger.warning(
                        f"Error processing individual {note_type} note {note.get_uuid()}: {note_error}"
                    )
            notes_batch[:] = processed

    def _restore_original_note_ids(self, collection, notes):
        """
        Restore original creation timestamps for newly imported notes.
        Only restores IDs that are not already taken by existing notes for safety.
        """
        if not notes:
            return

        notes_with_original_ids = [
            note
            for note in notes
            if hasattr(note, "_original_id")
            and _is_valid_positive_int(note._original_id)
        ]

        if not notes_with_original_ids:
            for note in notes:
                if hasattr(note, "_original_id"):
                    delattr(note, "_original_id")
            logger.debug("No notes with original IDs to restore")
            return

        try:
            logger.info(
                f"Checking {len(notes_with_original_ids)} notes for safe ID restoration"
            )

            # Check which original IDs are already taken by existing notes
            # https://bugsink.ankicollab.com/issues/issue/089fb37e-a686-4da3-be68-6617aae80594
            SQL_VARIABLE_LIMIT = 900  # Safe limit below SQLite's 999
            notes_by_original_id = defaultdict(list)
            for note in notes_with_original_ids:
                notes_by_original_id[note._original_id].append(note)

            duplicate_original_ids = {
                original_id
                for original_id, matching_notes in notes_by_original_id.items()
                if len(matching_notes) > 1
            }
            for original_id in duplicate_original_ids:
                duplicate_current_ids = [
                    note.anki_object.id for note in notes_by_original_id[original_id]
                ]
                logger.warning(
                    f"Original note ID {original_id} is duplicated for current note IDs "
                    f"{duplicate_current_ids}; skipping all restorations for this ID"
                )

            unique_notes = [
                note
                for note in notes_with_original_ids
                if note._original_id not in duplicate_original_ids
            ]
            original_ids = [note._original_id for note in unique_notes]
            existing_ids = set()

            for i in range(0, len(original_ids), SQL_VARIABLE_LIMIT):
                chunk = original_ids[i : i + SQL_VARIABLE_LIMIT]
                placeholders = ", ".join("?" * len(chunk))
                chunk_existing = collection.db.all(
                    f"SELECT id FROM notes WHERE id IN ({placeholders})", *chunk
                )
                existing_ids.update(row[0] for row in chunk_existing)

            # Only restore IDs that are not already taken. in 99% of cases these notes are identical, but I cannot guarantee that they should be overwritten here, so we don't do it
            safe_notes = []
            conflicted_notes = []

            for note in unique_notes:
                if note._original_id in existing_ids:
                    conflicted_notes.append(note)
                    logger.warning(
                        f"Note ID {note._original_id} already exists, keeping new ID {note.anki_object.id} for safety"
                    )
                else:
                    safe_notes.append(note)

            if not safe_notes:
                logger.info(
                    "No safe ID restorations possible - all original IDs are taken"
                )
            else:
                logger.info(
                    f"Restoring original creation timestamps for {len(safe_notes)} notes ({len(conflicted_notes)} skipped for safety)"
                )

                update_chunk_size = SQL_VARIABLE_LIMIT // 3
                for i in range(0, len(safe_notes), update_chunk_size):
                    chunk_notes = safe_notes[i : i + update_chunk_size]

                    case_parts = []
                    case_params = []
                    current_ids = []

                    for note in chunk_notes:
                        cur_id = note.anki_object.id
                        orig_id = note._original_id
                        if not (
                            _is_valid_positive_int(cur_id)
                            and _is_valid_positive_int(orig_id)
                        ):
                            continue
                        case_parts.append("WHEN ? THEN ?")
                        case_params.extend([cur_id, orig_id])
                        current_ids.append(cur_id)

                    if not current_ids:
                        continue

                    case_conditions = " ".join(case_parts)
                    in_placeholders = ", ".join("?" * len(current_ids))
                    params = tuple(case_params + current_ids)

                    collection.db.execute(
                        f"UPDATE notes SET id = CASE id {case_conditions} END WHERE id IN ({in_placeholders});",
                        *params,
                    )
                    collection.db.execute(
                        f"UPDATE cards SET nid = CASE nid {case_conditions} END WHERE nid IN ({in_placeholders});",
                        *params,
                    )

                    # Update note objects after successful DB update
                    for note in chunk_notes:
                        if _is_valid_positive_int(
                            note.anki_object.id
                        ) and _is_valid_positive_int(note._original_id):
                            note.anki_object.id = note._original_id

                logger.info(
                    f"Successfully restored {len(safe_notes)} original creation timestamps"
                )

            # Clean up _original_id attribute from all notes
            for note in notes_with_original_ids:
                if hasattr(note, "_original_id"):
                    delattr(note, "_original_id")

        except Exception as e:
            logger.error(f"Error restoring original note IDs: {e}", exc_info=True)
            _report_exception(e)
            for note in notes_with_original_ids:
                if hasattr(note, "_original_id"):
                    delattr(note, "_original_id")
            # Don't re-raise - this is not a critical error that should stop the import

    def _create_deck_structure(
        self, collection, parent_name, home_deck, server_root_name=None
    ):
        """Create the entire deck structure with smart subdeck mapping"""
        try:
            # For the root deck, establish server_root_name
            if not parent_name and not server_root_name:
                server_root_name = self.anki_dict.get("name", "Unknown Deck")

            full_name = self._save_deck(
                collection, parent_name, home_deck, server_root_name
            )

            # For child decks, we need to maintain the home deck context
            # but ensure proper relative structure mapping
            for child in self.children:
                child._create_deck_structure(
                    collection, full_name, None, server_root_name
                )

            return full_name
        except Exception as e:
            logger.warning(
                f"Error creating deck structure for {self.anki_dict.get('name', 'unknown')}: {e}"
            )
            return parent_name

    def _save_deck(self, collection, parent_name, home_deck, server_root_name=None):
        # Use the smart mapping logic for deck names
        full_name = self._get_full_deck_name(parent_name, home_deck, server_root_name)
        deck_dict = UuidFetcher(collection).get_deck(self.get_uuid())

        # For root deck, if we have a configured home_deck, use it directly
        # This prevents creating duplicate "(AnkiCollab)" decks on subsequent imports
        if not parent_name and home_deck:
            full_name = home_deck
            deck_id = collection.decks.id(full_name, create=False)
            if deck_id:
                deck_dict = collection.decks.get(deck_id)
            else:
                # Home deck was configured but doesn't exist - create it
                new_deck_id = collection.decks.id(full_name)
                deck_dict = collection.decks.get(new_deck_id)
        else:
            # For subdecks or when no home_deck is configured, check for conflicts
            deck_id = collection.decks.id(full_name, create=False)

            # Only create new deck for root deck. Subdecks get overwritten.
            if deck_id and (not deck_dict or deck_dict["id"] != deck_id):
                if not parent_name:
                    # Root deck conflict without configured home_deck - rename it
                    logger.warning(f"Root deck conflict for '{full_name}', renaming")
                    full_name = self._rename_deck(full_name, collection)
                # else: Don't rename subdecks to prevent ugly _(AnkiCollab) subdecks

            if not deck_dict:
                new_deck_id = collection.decks.id(full_name)
                deck_dict = collection.decks.get(
                    new_deck_id
                )  # Create deck in collection

        payload_without_id = {
            key: value for key, value in self.anki_dict.items() if key != "id"
        }
        deck_dict.update(payload_without_id)

        self.anki_dict = deck_dict
        self.anki_dict["name"] = full_name

        collection.decks.save(deck_dict)

        if not parent_name:  # Only set root deck id for root deck
            self.root_deck_id = collection.decks.id(full_name, create=False)
        return full_name

    @staticmethod
    def _rename_deck(initial_name, collection):
        """Adds unique suffix to the name, until it becomes unique (required by Anki)"""
        # Todo consider popup

        # This approach can be costly if we have a lot of decks with specific set of names.
        # And adding random appendix would've been faster, but less user-friendly
        number = 2
        base_name = initial_name + " (AnkiCollab)"
        new_name = base_name
        deck_id = collection.decks.id(new_name, create=False)
        while deck_id:
            new_name = f"{base_name}_{number}"
            number += 1
            deck_id = collection.decks.id(new_name, create=False)
        return new_name
