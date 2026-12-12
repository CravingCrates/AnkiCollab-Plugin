"""Tests for miscellaneous crowd_anki/representation modules:
json_serializable and deck_config."""

import pytest

from crowd_anki.representation.json_serializable import JsonSerializable
from crowd_anki.representation.deck_config import DeckConfig


class _Concrete(JsonSerializable):
    readable_names = {"internal_key": "public_key"}

    def __init__(self, internal_key="value"):
        super().__init__()
        self.internal_key = internal_key


class TestJsonSerializable:
    def test_flatten_applies_readable_names(self):
        obj = _Concrete(internal_key="hello")
        obj.mod = 12345
        obj.usn = 99
        flat = obj.flatten()
        assert flat["public_key"] == "hello"
        # Real mod/usn attributes on the instance are filtered out by the export filter
        assert "mod" not in flat and "usn" not in flat

    def test_default_json_roundtrip(self):
        obj = _Concrete(internal_key="x")
        assert JsonSerializable.default_json(obj)["public_key"] == "x"

    def test_default_json_rejects_plain_dict(self):
        with pytest.raises(TypeError):
            JsonSerializable.default_json({"a": 1})

    def test_json_object_hook_passthrough_for_unknown_type(self):
        assert JsonSerializable.json_object_hook({"__type__": "Nope"}) == {
            "__type__": "Nope"
        }


class TestDeckConfig:
    def test_serialization_dict_includes_fields(self):
        cfg = DeckConfig({"name": "Default", "id": 1, "maxTaken": 60})
        out = cfg.serialization_dict()
        assert out["name"] == "Default"
        assert out["id"] == 1

    def test_save_to_collection_preserves_local_id(self):
        from unittest.mock import MagicMock, patch

        col = MagicMock()
        local_cfg = {
            "id": 42,
            "name": "Local",
            "crowdanki_uuid": "cfg-1",
            "maxTaken": 30,
        }
        incoming = DeckConfig(
            {"id": 9999, "name": "Remote", "crowdanki_uuid": "cfg-1", "maxTaken": 120}
        )

        with patch("crowd_anki.representation.deck_config.UuidFetcher") as fetcher_cls:
            fetcher_cls.return_value.get_deck_config.return_value = local_cfg
            incoming.save_to_collection(col)

        assert local_cfg["id"] == 42
        assert local_cfg["maxTaken"] == 120
        assert local_cfg["name"] == "Remote"
        assert incoming.anki_dict["id"] == 42
        col.decks.update_config.assert_called_once_with(local_cfg)
