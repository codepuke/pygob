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


# ---------------------------------------------------------------------------
# Hash flooding: keys whose Python hash the stream chooses
# ---------------------------------------------------------------------------

# Python's hash of an int, a float, a complex, a tuple of those, or a UUID
# (its 128-bit int) is not randomized, so a stream can choose keys that all
# share one hash, and each insertion would compare against every earlier key.
# hash(complex(a, b)) is hash(a) + 1000003 * hash(b), so these all hash to 7.


def _colliding_complex(n: int) -> dict:
    keys = [complex(7 - 1000003 * k, k) for k in range(n)]
    assert len({hash(k) for k in keys}) == 1
    return {k: i for i, k in enumerate(keys)}


def _colliding_uuids(n: int) -> dict:
    """UUIDs whose ints are multiples of 2**61 - 1, so all hash to 0."""
    keys = [uuid.UUID(int=k * (2**61 - 1)) for k in range(1, n + 1)]
    assert {hash(k) for k in keys} == {0}
    return {GobEncoded("UUID", k.bytes, "binary"): i for i, k in enumerate(keys)}


def test_64_keys_with_one_hash_decode():
    assert len(pygob.decode(pygob.encode(_colliding_complex(64)))) == 64
    assert len(pygob.decode(pygob.encode(_colliding_uuids(64)), codecs=DEFAULT_CODECS)) == 64


@pytest.mark.parametrize("build,codecs", [
    (_colliding_complex, None),
    (_colliding_uuids, DEFAULT_CODECS),
], ids=["complex128", "uuid-with-codecs"])
def test_hash_flooding_is_refused(build, codecs):
    """Past 64 distinct keys sharing one hash, the map is refused at once,
    rather than decoded in quadratic time (40,000 such keys took 9.8 s, and
    Go 5 ms)."""
    import time

    data = pygob.encode(build(5_000))
    start = time.perf_counter()
    with pytest.raises(pygob.GobDecodeError, match=r"hash flooding: more than 64 of the map's keys share one Python hash"):
        pygob.decode(data, codecs=codecs)
    assert time.perf_counter() - start < 1.0


def test_wide_int_keys_can_flood():
    """Ints beyond the hash modulus, 2**61 - 1, which the decoder reads past
    int64 as a pygob extension, collide too, and are counted."""
    from pygob.codec import encode_int, encode_uint

    keys = [(2**61 - 1) * k for k in range(1, 70)]
    assert {hash(k) for k in keys} == {0}
    header = pygob.encode({1: 1})
    definition = header[: header[0] + 1]   # map[int]int, type ID 65
    body = encode_int(65) + b"\x00" + encode_uint(len(keys))
    body += b"".join(encode_int(k) + encode_int(1) for k in keys)
    with pytest.raises(pygob.GobDecodeError, match="hash flooding"):
        pygob.decode(definition + encode_uint(len(body)) + body)


def test_ordinary_keys_are_not_counted_as_flooding():
    """Legitimate keys do not share full hashes: -1 and -2 are the one
    common pair (hash(-1) == -2), and strings' hashes are randomized."""
    for keys in (
        {i: i for i in range(-2000, 2000)},
        {float(i) + 0.5: i for i in range(2000)},
        {(i, -i): i for i in range(5000)},
    ):
        assert len(pygob.decode(pygob.encode(keys))) == len(keys)


# ---------------------------------------------------------------------------
# Keys distinct in Go that would be equal in Python
# ---------------------------------------------------------------------------


def test_time_keys_collapse_with_codecs_is_an_error():
    """Go's map[KeyT]int with KeyT{N int; T time.Time}: one instant in two
    zones, and two times a nanosecond apart. As datetimes, which compare
    instants and hold microseconds, the four keys would be two."""
    data, spec = load_testdata("map_time_struct_keys")
    with pytest.raises(pygob.GobDecodeError, match=r"map of 4 entries.*2 of its keys are distinct in Go but equal.*without codecs"):
        pygob.decode(data, codecs=DEFAULT_CODECS)
    assert len(spec["value"]) == 4


def test_time_keys_without_codecs_round_trip(go_verify):
    data, spec = load_testdata("map_time_struct_keys")
    keys = pygob.decode(data)
    assert len(keys) == 4
    result = go_verify("map_time_struct_keys", pygob.encode(keys))
    assert result["ok"] is True, result.get("error")
    assert result["value"] == spec["value"]


def test_duplicate_keys_are_an_error():
    """A stream that sends one key twice (no Go map holds that) is refused too."""
    from pygob.codec import encode_int, encode_uint

    header = pygob.encode({1: 1})
    definition = header[: header[0] + 1]   # map[int]int, type ID 65
    body = encode_int(65) + b"\x00" + encode_uint(2) + (encode_int(1) + encode_int(2)) * 2
    with pytest.raises(pygob.GobDecodeError, match="map of 2 entries decodes to 1"):
        pygob.decode(definition + encode_uint(len(body)) + body)


# ---------------------------------------------------------------------------
# Key structs holding pointers to a slice or a map
# ---------------------------------------------------------------------------


def test_pointer_fields_in_a_key_decode_hashable():
    """Go's map[PK]int with PK{N int; S *[]int; M *map[string]int}: Go allows a
    slice or a map in a key through a pointer, and gob sends what it points
    to. In a key, a slice decodes to a tuple and a map to a FrozenMap."""
    decoded = _decode("map_pointer_field_key_set")
    (full, value), (empty, other) = sorted(decoded.items(), key=lambda kv: kv[0].N)
    assert (value, other) == (5, 6)
    assert full.S == (1, 2) and isinstance(full.S, tuple)
    assert full.M == {"a": 1} and isinstance(full.M, pygob.FrozenMap)
    assert empty.S is None and empty.M is None
    assert decoded[full] == 5


def test_pointer_fields_in_a_key_round_trip(go_verify):
    data, spec = load_testdata("map_pointer_field_key_set")
    again = pygob.encode(pygob.decode(data))
    result = go_verify("map_pointer_field_key_set", again)
    assert result["ok"] is True, result.get("error")
    assert result["value"] == spec["entries"]


def test_keys_with_equal_pointees_collapse():
    """Go compares the pointers, so two keys pointing at equal slices are two
    keys; Python compares the values, so they would be one: refused (S12)."""
    data, spec = load_testdata("map_pointer_field_key_equal")
    assert spec["entries"] == 2
    with pytest.raises(pygob.GobDecodeError, match="1 of its keys are distinct in Go but equal"):
        pygob.decode(data)


def test_frozen_map():
    frozen = pygob.FrozenMap({"a": 1, "b": 2})
    assert frozen == {"b": 2, "a": 1} and {"a": 1, "b": 2} == frozen
    assert hash(frozen) == hash(pygob.FrozenMap({"b": 2, "a": 1}))
    assert frozen["a"] == 1 and len(frozen) == 2 and list(frozen) == ["a", "b"]
    assert repr(frozen) == "FrozenMap({'a': 1, 'b': 2})"
    with pytest.raises(TypeError):
        frozen["c"] = 3  # type: ignore[index]
    with pytest.raises(AttributeError):
        frozen.x = 1  # type: ignore[attr-defined]
    assert pickle.loads(pickle.dumps(frozen)) == frozen
    assert {frozen: "here"}[pygob.FrozenMap(a=1, b=2)] == "here"
