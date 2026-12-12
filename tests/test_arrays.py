"""Fixed-size arrays: an absent array field, and arrays of the wrong length.

Go sends every array field, all-zero included, unless it is a nil pointer
(``*[3]int``), so an absent array field decodes to ``None``, as an absent
struct field does, and ``None`` re-encodes as the nil pointer it came from.
An array that is present must have exactly its type's length wherever it
appears; anything else is a ``GobEncodeError`` naming both counts.
"""

from __future__ import annotations

import io

import pytest

import pygob
from pygob import (
    GOB_INT,
    GOB_INTERFACE,
    GOB_STRING,
    ArrayOf,
    Decoder,
    Encoder,
    EndOfStreamError,
    FrozenGobStruct,
    GobEncodeError,
    GobInterface,
    MapOf,
    Schema,
    SliceOf,
)
from tests.conftest import load_testdata, tree


def _decode_all(data: bytes) -> list:
    dec = Decoder(io.BytesIO(data))
    values = []
    while True:
        try:
            values.append(dec.decode())
        except EndOfStreamError:
            return values


# ---------------------------------------------------------------------------
# Go: PA{B: 7}, PA{A: &[3]int{}, B: 7}, VA{B: 7}
# ---------------------------------------------------------------------------


def test_absent_array_decodes_to_none():
    data, spec = load_testdata("array_absent")
    nil_ptr, zero_ptr, zero_value = _decode_all(data)
    assert nil_ptr.A is None
    assert zero_ptr.A == [0, 0, 0]
    assert zero_value.A == [0, 0, 0]
    assert [tree(v) for v in (nil_ptr, zero_ptr, zero_value)] == spec["values"]
    # The schema keeps the array type, so the sent arrays re-encode as arrays.
    assert nil_ptr.gob_schema.fields["A"] == ArrayOf(GOB_INT, 3)


def test_absent_array_round_trips_through_go(go_verify):
    """Go reads A back as nil, as a pointer to a zero array, and as a zero array."""
    data, spec = load_testdata("array_absent")
    buf = io.BytesIO()
    enc = Encoder(buf)
    for value in _decode_all(data):
        enc.encode(value)
    assert [tree(v) for v in _decode_all(buf.getvalue())] == spec["values"]

    result = go_verify("array_absent_stream", buf.getvalue())
    assert result["ok"] is True, result.get("error")
    assert result["value"] == spec["values"]


# ---------------------------------------------------------------------------
# A frozen struct key with an absent array field
# ---------------------------------------------------------------------------


def test_frozen_key_with_absent_array_holds_none():
    key_schema = Schema("Key", A=ArrayOf(GOB_INT, 3), B=GOB_INT)
    data = pygob.encode({FrozenGobStruct("Key", key_schema, B=1): 5})
    decoded = pygob.decode(data)
    (key,) = decoded
    assert isinstance(key, FrozenGobStruct)
    assert key.A is None
    hash(key)
    assert decoded[FrozenGobStruct("Key", key_schema, A=None, B=1)] == 5
    # It re-encodes as it came: the absent array stays absent.
    assert pygob.decode(pygob.encode(decoded)) == decoded


# ---------------------------------------------------------------------------
# The encoder checks every array's length
# ---------------------------------------------------------------------------

ARRAY3 = ArrayOf(GOB_INT, 3)


def _field(value):
    return pygob.encode({"A": value}, schema=Schema("T", A=ARRAY3))


def _element(value):
    return pygob.encode({"A": [[1, 2, 3], value]}, schema=Schema("T", A=SliceOf(ARRAY3)))


def _key(value):
    return pygob.encode({"A": {value: "x"}}, schema=Schema("T", A=MapOf(ARRAY3, GOB_STRING)))


def _map_value(value):
    return pygob.encode({"A": {"x": value}}, schema=Schema("T", A=MapOf(GOB_STRING, ARRAY3)))


def _top_level(value):
    return pygob.encode(value, array_length=3)


def _top_level_element(value):
    return pygob.encode([value], elem_type=ARRAY3)


def _interface(value):
    return pygob.encode(
        {"V": GobInterface("[3]int", ARRAY3, value)}, schema=Schema("Box", V=GOB_INTERFACE)
    )


def _top_level_interface(value):
    return pygob.encode(GobInterface("[3]int", ARRAY3, value))


POSITIONS = [_field, _element, _key, _map_value, _top_level, _top_level_element,
             _interface, _top_level_interface]


@pytest.mark.parametrize("encode", POSITIONS, ids=lambda f: f.__name__.lstrip("_"))
@pytest.mark.parametrize("value,count", [([1, 2], 2), ((1, 2, 3, 4), 4), ([], 0)])
def test_wrong_length_is_an_error(encode, value, count):
    if encode is _key and isinstance(value, list):
        value = tuple(value)  # a key must be hashable
    with pytest.raises(GobEncodeError, match=f"length 3 needs exactly 3 elements, got {count}"):
        encode(value)


@pytest.mark.parametrize("encode", POSITIONS, ids=lambda f: f.__name__.lstrip("_"))
def test_right_length_encodes(encode):
    value = (1, 2, 3) if encode is _key else [1, 2, 3]
    assert pygob.decode(encode(value)) is not None


def test_wrong_length_writes_nothing():
    """A top-level array of the wrong length is refused before anything is written."""
    buf = io.BytesIO()
    with pytest.raises(GobEncodeError):
        Encoder(buf).encode([{"X": 1}], array_length=2, elem_type=Schema("P", X=GOB_INT))
    assert buf.getvalue() == b""
