"""Composite map keys decode hashable: structs, arrays and marshalers.

Go allows ``map[Point]int`` and ``map[[2]int]string``; a Python ``dict`` key
must be hashable.  So a struct key decodes to a ``FrozenGobStruct``, an array
key to a ``tuple``, recursively and inside interface keys too, and a
marshaler key to a ``GobEncoded`` (or its codec's value).  The fixtures'
sidecars hold what encoding/gob decodes from each stream, rendered by the
``tree`` that ``tests/go_verify`` shares (map keys by ``fmt.Sprint``).
"""

from __future__ import annotations

import pickle
import uuid
from datetime import datetime, timezone

import pytest

import pygob
from pygob import (
    DEFAULT_CODECS,
    GOB_INT,
    GOB_STRING,
    FrozenGobStruct,
    GobEncoded,
    GobStruct,
    GobStructBase,
    Marshaler,
    Schema,
)
from tests.conftest import load_testdata

UUID_A = uuid.UUID("6ba7b810-9dad-11d1-80b4-00c04fd430c8")
UUID_B = uuid.UUID("f47ac10b-58cc-4372-a567-0e02b2c3d479")
POINT = Schema("Point", X=GOB_INT, Y=GOB_INT)


def _decode(name: str, codecs: dict | None = None):
    data, _ = load_testdata(name)
    return pygob.decode(data, codecs=codecs)


def _point(x: int, y: int) -> FrozenGobStruct:
    return FrozenGobStruct("Point", POINT, X=x, Y=y)


# ---------------------------------------------------------------------------
# Decoding the Go fixtures
# ---------------------------------------------------------------------------


def test_struct_key():
    """Go: map[Point]int. Keys are FrozenGobStructs that equal a GobStruct with
    the same type and fields, and a lookup works with fields in any order."""
    points = _decode("map_struct_key")
    assert points == {_point(1, 2): 3, _point(3, 4): 7}
    key = next(iter(points))
    assert isinstance(key, FrozenGobStruct) and isinstance(key, GobStructBase)
    assert not isinstance(key, GobStruct)
    assert key == GobStruct("Point", POINT, X=1, Y=2)
    assert key == {"X": 1, "Y": 2}
    assert points[FrozenGobStruct("Point", POINT, Y=2, X=1)] == 3


def test_unnamed_struct_key():
    """Go sends a struct type first reached as a map key with an empty name, so
    a lookup must use the decoded key's gob_type. Fields that are structs and
    arrays are hashable too."""
    spans = _decode("map_unnamed_struct_key")
    key = next(iter(spans))
    assert key.gob_type == ""
    assert key.From == _point(1, 2) and isinstance(key.From, FrozenGobStruct)
    assert key.Steps == (3, 4)

    named = FrozenGobStruct("Span", key.gob_schema, From=_point(1, 2), Steps=(3, 4))
    assert named not in spans
    lookup = FrozenGobStruct(key.gob_type, key.gob_schema, From=_point(1, 2), Steps=(3, 4))
    assert spans[lookup] == "a"
    # An array Go sent as all zeros is still a tuple.
    assert spans[FrozenGobStruct("", key.gob_schema, From=_point(5, 6), Steps=(0, 0))] == "b"


def test_array_key():
    """Go: map[[2]int]string. Array keys are tuples."""
    assert _decode("map_array_key") == {(1, 2): "a", (3, 4): "b"}


def test_uuid_key():
    """Go: map[uuid.UUID]int. Without codecs the keys are GobEncoded."""
    assert _decode("map_uuid_key") == {
        GobEncoded("UUID", UUID_A.bytes, "binary"): 1,
        GobEncoded("UUID", UUID_B.bytes, "binary"): 2,
    }
    assert _decode("map_uuid_key", DEFAULT_CODECS) == {UUID_A: 1, UUID_B: 2}


def test_time_key():
    """Go: map[time.Time]int."""
    keys = list(_decode("map_time_key"))
    assert all(isinstance(k, GobEncoded) and k.kind == "gob" for k in keys)
    assert _decode("map_time_key", DEFAULT_CODECS) == {
        datetime(2009, 11, 10, 23, 0, tzinfo=timezone.utc): 1,
        datetime(2009, 11, 11, 23, 0, 0, 123456, timezone.utc): 2,
    }


def test_interface_key():
    """Go: map[interface{}]int holding a Span. The concrete value is frozen too."""
    keys = list(_decode("map_interface_key"))
    assert len(keys) == 1
    assert isinstance(keys[0], FrozenGobStruct)
    assert keys[0].From == _point(1, 2) and keys[0].Steps == (3, 4)


def test_nil_pointer_fields_in_a_key():
    """Go: map[PK]int, PK holding a *[]int and a *map[string]int, both nil. A
    key holds a slice or a map only through a pointer, so a field that was not
    sent is a nil pointer: None, which hashes, not a fresh [] or {}. Outside a
    key the same fields decode to [] and {}."""
    # Reached first as a map key, the struct type arrives unnamed.
    schema = Schema("", N=GOB_INT, S=pygob.SliceOf(GOB_INT), M=pygob.MapOf(GOB_STRING, GOB_INT))
    decoded = _decode("map_pointer_field_key")
    assert decoded == {
        FrozenGobStruct("", schema, N=1, S=None, M=None): 1,
        FrozenGobStruct("", schema, N=2, S=None, M=None): 2,
    }
    assert next(iter(decoded)).gob_schema == schema
    assert pygob.decode(pygob.encode(GobStruct("PK", schema, N=1))) == {"N": 1, "S": [], "M": {}}


def test_struct_values_stay_mutable():
    """Only keys are frozen: a struct in a map's value or a list is a GobStruct."""
    schema = Schema("Box", Corners=pygob.ArrayOf(GOB_INT, 2), Items=pygob.MapOf(POINT, POINT))
    value = GobStruct("Box", schema, Corners=[1, 2], Items={_point(1, 2): GobStruct("Point", POINT, X=3, Y=4)})
    decoded = pygob.decode(pygob.encode(value))
    (key, item), = decoded.Items.items()
    assert isinstance(key, FrozenGobStruct)
    assert type(item) is GobStruct
    assert decoded.Corners == [1, 2]


# ---------------------------------------------------------------------------
# Re-encoding: Go reads back what it wrote
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name,codecs,key_type", [
    ("map_struct_key", None, None),
    ("map_unnamed_struct_key", None, None),
    ("map_array_key", None, None),
    ("map_uuid_key", None, None),
    ("map_uuid_key", DEFAULT_CODECS, Marshaler("UUID", "binary")),
    ("map_time_key", None, None),
    ("map_time_key", DEFAULT_CODECS, Marshaler("Time", "gob")),
    ("map_pointer_field_key", None, None),
])
def test_reencode_map(go_verify, name: str, codecs, key_type):
    """A decoded map re-encodes: the encoder infers a struct key's schema, a
    tuple key's array type and a GobEncoded key's marshaler type; a codec's
    value needs the key type stated."""
    data, spec = load_testdata(name)
    decoded = pygob.decode(data, codecs=codecs)
    again = pygob.encode(decoded, key_type=key_type, codecs=codecs)
    assert pygob.decode(again, codecs=codecs) == decoded

    result = go_verify(name, again)
    assert result["ok"] is True, result.get("error")
    assert result["value"] == spec["value"]


# ---------------------------------------------------------------------------
# FrozenGobStruct
# ---------------------------------------------------------------------------


class TestFrozenGobStruct:
    def test_immutable(self):
        key = _point(1, 2)
        with pytest.raises(TypeError):
            key["X"] = 5
        with pytest.raises(AttributeError):
            key.X = 5
        with pytest.raises(AttributeError):
            del key.X
        assert key.X == 1

    def test_hash_ignores_field_order(self):
        a = FrozenGobStruct("Point", POINT, X=1, Y=2)
        b = FrozenGobStruct("Point", POINT, Y=2, X=1)
        assert a == b and hash(a) == hash(b)
        assert len({a, b}) == 1

    def test_hash_and_equality_include_type(self):
        other = FrozenGobStruct("Other", POINT, X=1, Y=2)
        assert other != _point(1, 2)
        assert len({other, _point(1, 2)}) == 2

    def test_gob_struct_is_not_hashable(self):
        with pytest.raises(TypeError):
            hash(GobStruct("Point", POINT, X=1, Y=2))

    def test_repr(self):
        assert repr(_point(1, 2)) == "FrozenGobStruct('Point', X=1, Y=2)"

    def test_pickle(self):
        key = _point(1, 2)
        assert pickle.loads(pickle.dumps(key)) == key
        assert pickle.loads(pickle.dumps(GobStruct("Point", POINT, X=1))) == {"X": 1}

    def test_encodes_like_a_gob_struct(self):
        assert pygob.encode(_point(1, 2)) == pygob.encode(GobStruct("Point", POINT, X=1, Y=2))


def test_tuple_encodes_as_array():
    """A tuple is an array: at the top level, as an inferred map key, and in an
    ArrayOf field."""
    assert pygob.decode(pygob.encode((1, 2, 3))) == [1, 2, 3]
    assert pygob.encode((1, 2, 3)) == pygob.encode([1, 2, 3], array_length=3)
    schema = Schema("Pair", P=pygob.ArrayOf(GOB_STRING, 2))
    assert pygob.decode(pygob.encode({"P": ("a", "b")}, schema=schema)).P == ["a", "b"]
    with pytest.raises(pygob.GobEncodeError, match="empty tuple"):
        pygob.encode({(): 1})
