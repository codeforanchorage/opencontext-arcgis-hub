"""v1.15.5: an unknown field name with nothing spelled like it is
answered with the layer's fields that share a word with it.

A session wrote ``UPPER(FullName) LIKE ...`` on a streets layer whose
field is ``STREET_NAME``. No field is spelled like ``FullName``, so the
error said only "call get_layer_schema", which cost a round trip (log
review 2026-12-29).
"""

import pytest

from arcgis_hub.where_validator import WhereValidator
from core.interfaces import ToolInputError

STREET_FIELDS = [
    "OBJECTID", "STREET_NAME", "Street_Label", "STREET_SEGMENT_ID",
    "SPEED_LIMIT", "FNODE", "TNODE",
] + [f"ATTR{i}" for i in range(40)]


def _error(where, fields):
    with pytest.raises(ToolInputError) as exc:
        WhereValidator.validate_against_schema(where, fields)
    return str(exc.value)


def test_fields_sharing_a_word_are_offered():
    msg = _error("UPPER(FullName) LIKE '%MACBETH%'", STREET_FIELDS)
    assert "'FullName' not found" in msg
    assert "STREET_NAME" in msg
    assert "word in common" in msg
    assert "SPEED_LIMIT" not in msg
    assert "get_layer_schema" in msg


def test_a_close_spelling_still_gets_did_you_mean():
    msg = _error("STREET_NAMES = 'A'", STREET_FIELDS)
    assert "did you mean 'STREET_NAME'" in msg
    assert "word in common" not in msg


def test_a_small_layer_lists_every_field():
    msg = _error("Zebra = 1", ["OBJECTID", "NAME", "TYPE"])
    assert "This layer's fields: NAME, OBJECTID, TYPE." in msg


def test_a_large_layer_with_nothing_in_common_lists_nothing():
    msg = _error("Zebra = 1", STREET_FIELDS)
    assert "fields:" not in msg and "in common" not in msg
    assert "get_layer_schema" in msg


def test_the_offer_is_capped():
    many = [f"NAME_{i}" for i in range(20)] + ["OBJECTID"]
    msg = _error("FullName = 'x'", many)
    assert f"and {20 - WhereValidator.FIELDS_LIKE_MAX} more" in msg
