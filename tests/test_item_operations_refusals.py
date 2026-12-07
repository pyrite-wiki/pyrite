"""`_item_operations` names the shape fault it actually found (#2241).

`append`/`remove` take a mapping of field to item. A mapping whose field name is
not a string used to be refused as "must be non-empty strings", which describes
the next branch (an empty key) rather than the one that fired. These pin the
refusals, none of which had a test.
"""

from __future__ import annotations

import pytest

from pyrite.exceptions import ValidationError
from pyrite.services.kb_service import _item_operations


def test_a_non_mapping_is_refused_by_type() -> None:
    with pytest.raises(ValidationError, match=r"`append` must be an object"):
        _item_operations(["tags", "x"], None, None)


def test_a_non_string_append_field_name_is_refused_as_a_type_fault() -> None:
    with pytest.raises(ValidationError, match=r"`append` field names must be strings\."):
        _item_operations({1: "x"}, None, None)


def test_a_non_string_remove_field_name_is_refused_as_a_type_fault() -> None:
    with pytest.raises(ValidationError, match=r"`remove` field names must be strings\."):
        _item_operations(None, {1: "x"}, None)


def test_an_empty_append_field_name_is_refused_as_an_empty_name() -> None:
    with pytest.raises(ValidationError, match=r"`append` has an empty field name\."):
        _item_operations({"": "x"}, None, None)


def test_an_empty_remove_field_name_is_refused_as_an_empty_name() -> None:
    with pytest.raises(ValidationError, match=r"`remove` has an empty field name\."):
        _item_operations(None, {"": "x"}, None)


def test_unset_must_be_a_list_of_names() -> None:
    with pytest.raises(ValidationError, match=r"`unset` must be a list of field names"):
        _item_operations(None, None, "tags")
