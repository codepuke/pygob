"""GobInterface: values of any Go type in interface fields and at the top level.

A Go interface value carries its concrete type's name, as ``gob.Register``
knows it. Python values do not say which Go type they are, so a value that is
not a registered struct is wrapped in ``GobInterface(go_name, wire_type,
value)``. Go's reader decodes each one to the Go type named: the
``container_stream`` and ``any_stream`` cases of ``tests/go_verify`` render
every interface as ``{"$T": its dynamic type, "v": its value}``.
"""

from __future__ import annotations

import io
import pickle

import pytest

import pygob
from pygob import (
    GOB_BOOL,
    GOB_BYTES,
    GOB_FLOAT,
    GOB_INT,
    GOB_INTERFACE,
    GOB_STRING,
    Decoder,
    Encoder,
    GobEncodeError,
    GobInterface,
    GobStruct,
    MapOf,
    Schema,
    SliceOf,
)
from pygob.exceptions import EndOfStreamError

POINT = Schema("Point", X=GOB_INT, Y=GOB_INT)
CONTAINER = Schema("Container", Name=GOB_STRING, Value=GOB_INTERFACE)


def _typed(go_type: str, value):
    return {"$T": go_type, "v": value}


def _point(x: int, y: int) -> GobStruct:
    return GobStruct("Point", POINT, X=x, Y=y)


# Each case: the GobInterface, what pygob decodes it to, and what Go's
# typedTree renders it as.
CASES = {
    "int": (GobInterface("int", GOB_INT, 42), 42, _typed("int", 42)),
    "int-zero": (GobInterface("int", GOB_INT, 0), 0, _typed("int", 0)),
    "int64": (GobInterface("int64", GOB_INT, -7), -7, _typed("int64", -7)),
    "string": (GobInterface("string", GOB_STRING, "hi"), "hi", _typed("string", "hi")),
    "float64": (GobInterface("float64", GOB_FLOAT, 2.5), 2.5, _typed("float64", 2.5)),
    "bool": (GobInterface("bool", GOB_BOOL, True), True, _typed("bool", True)),
    "bool-false": (GobInterface("bool", GOB_BOOL, False), False, _typed("bool", False)),
    "bytes": (GobInterface("[]uint8", GOB_BYTES, b"\x01\x02"), b"\x01\x02", _typed("[]uint8", [1, 2])),
    "slice-int": (GobInterface("[]int", SliceOf(GOB_INT), [1, 2, 3]), [1, 2, 3], _typed("[]int", [1, 2, 3])),
    "slice-string": (
        GobInterface("[]string", SliceOf(GOB_STRING), ["a", "b"]), ["a", "b"], _typed("[]string", ["a", "b"]),
    ),
    "map": (
        GobInterface("map[string]int", MapOf(GOB_STRING, GOB_INT), {"a": 1, "b": 2}),
        {"a": 1, "b": 2},
        _typed("map[string]int", {"a": 1, "b": 2}),
    ),
    "struct": (
        GobInterface("main.Point", POINT, {"X": 3, "Y": 4}),
        {"X": 3, "Y": 4},
        _typed("main.Point", {"$type": "Point", "X": 3, "Y": 4}),
    ),
    "struct-unwrapped": (
        _point(5, 6), {"X": 5, "Y": 6}, _typed("main.Point", {"$type": "Point", "X": 5, "Y": 6}),
    ),
    "nested-slice": (
        GobInterface("[]interface {}", SliceOf(GOB_INTERFACE), [
            GobInterface("int", GOB_INT, 1), GobInterface("string", GOB_STRING, "x"), None,
        ]),
        [1, "x", None],
        _typed("[]interface {}", [_typed("int", 1), _typed("string", "x"), None]),
    ),
    "nested-struct": (
        GobInterface("main.Container", CONTAINER, {
            "Name": "inner", "Value": GobInterface("float64", GOB_FLOAT, 0.5),
        }),
        {"Name": "inner", "Value": 0.5},
        _typed("main.Container", {"$type": "Container", "Name": "inner", "Value": _typed("float64", 0.5)}),
    ),
}


def _encoder(buf: io.BytesIO) -> Encoder:
    enc = Encoder(buf)
    enc.register("main.Point", POINT)
    return enc


def test_interface_fields(go_verify):
    """Every case in a Container's interface field: pygob and Go both decode
    it, and Go to the type named."""
    buf = io.BytesIO()
    enc = _encoder(buf)
    for name, (value, _, _) in CASES.items():
        enc.encode({"Name": name, "Value": value}, schema=CONTAINER)
    data = buf.getvalue()

    dec = Decoder(io.BytesIO(data))
    for name, (_, decoded, _) in CASES.items():
        assert dec.decode() == {"Name": name, "Value": decoded}, name
    with pytest.raises(EndOfStreamError):
        dec.decode()

    result = go_verify("container_stream", data)
    assert result["ok"] is True, result.get("error")
    assert result["value"] == [
        {"$type": "Container", "Name": name, "Value": go} for name, (_, _, go) in CASES.items()
    ]


def test_top_level_interface_values(go_verify):
    """A top-level GobInterface is a top-level interface value (type ID 8), as
    Go's Encode(&x) with x of type any writes it."""
    cases = {k: v for k, v in CASES.items() if k != "struct-unwrapped"}
    buf = io.BytesIO()
    enc = _encoder(buf)
    for value, _, _ in cases.values():
        enc.encode(value)
    data = buf.getvalue()

    dec = Decoder(io.BytesIO(data))
    assert [dec.decode() for _ in cases] == [decoded for _, decoded, _ in cases.values()]

    result = go_verify("any_stream", data)
    assert result["ok"] is True, result.get("error")
    assert result["value"] == [go for _, _, go in cases.values()]


def test_top_level_bytes_match_go():
    """Go's Encode(&x) with x = any(42) writes: length 10, type ID 8, the
    singleton marker, "int", type ID 2, a 2-byte value (marker, 42)."""
    assert pygob.encode(GobInterface("int", GOB_INT, 42)) == bytes.fromhex("0a10" "00" "03696e74" "04" "02" "0054")


def test_slices_and_maps_of_interfaces():
    """GobInterface elements infer []interface{} and map[string]interface{}."""
    items = [GobInterface("int", GOB_INT, 1), GobInterface("string", GOB_STRING, "a")]
    assert pygob.decode(pygob.encode(items)) == [1, "a"]
    assert pygob.decode(pygob.encode({"k": items[0]})) == {"k": 1}


def test_bare_value_in_an_interface_is_an_error():
    """A value that does not name its Go type cannot go in an interface."""
    with pytest.raises(GobEncodeError, match=r"GobInterface\('int', GOB_INT, 42\)"):
        pygob.encode({"Name": "n", "Value": 42}, schema=CONTAINER)


def test_value_must_match_wire_type():
    with pytest.raises(GobEncodeError, match="int field requires an int"):
        pygob.encode(GobInterface("int", GOB_INT, "nope"))
    with pytest.raises(GobEncodeError, match="struct field 'Point' requires"):
        pygob.encode(GobInterface("main.Point", POINT, 7))


class TestGobInterface:
    def test_rejects_interface_wire_type(self):
        with pytest.raises(ValueError, match="concrete type"):
            GobInterface("any", GOB_INTERFACE, 1)

    def test_rejects_empty_name(self):
        with pytest.raises(ValueError, match="Go type name"):
            GobInterface("", GOB_INT, 1)

    def test_immutable(self):
        value = GobInterface("int", GOB_INT, 1)
        with pytest.raises(AttributeError):
            value.value = 2
        with pytest.raises(AttributeError):
            del value.go_name

    def test_equality_and_hash(self):
        a = GobInterface("[]int", SliceOf(GOB_INT), (1, 2))
        assert a == GobInterface("[]int", SliceOf(GOB_INT), (1, 2))
        assert hash(a) == hash(GobInterface("[]int", SliceOf(GOB_INT), (1, 2)))
        assert a != GobInterface("[]int64", SliceOf(GOB_INT), (1, 2))
        assert len({GobInterface("int", GOB_INT, 1), GobInterface("int64", GOB_INT, 1)}) == 2
        with pytest.raises(TypeError):
            hash(GobInterface("[]int", SliceOf(GOB_INT), [1, 2]))  # the list is not hashable

    def test_repr_and_pickle(self):
        value = GobInterface("string", GOB_STRING, "a")
        assert repr(value) == "GobInterface('string', 6, 'a')"
        assert pickle.loads(pickle.dumps(value)) == value


# ---------------------------------------------------------------------------
# A nil interface as a map key
# ---------------------------------------------------------------------------


def test_nil_interface_key_from_go():
    """Go's map[any]int{nil: 1, "a": 2}: the nil key decodes as None."""
    from tests.conftest import load_testdata

    data, spec = load_testdata("map_nil_interface_key")
    assert pygob.decode(data) == {None: 1, "a": 2}
    assert spec["value"] == {"<nil> <nil>": 1, 'string "a"': 2}


@pytest.mark.parametrize("value,key_type", [
    ({None: 1, GobInterface("string", GOB_STRING, "a"): 2}, GOB_INTERFACE),
    ({GobInterface("string", GOB_STRING, "a"): 2, None: 1}, None),  # key type inferred
])
def test_nil_interface_key_to_go(go_verify, value: dict, key_type):
    """None as a key of a map[any]int is Go's nil interface. Go reads both keys
    with the types they had in Go's own fixture."""
    from tests.conftest import load_testdata

    data = pygob.encode(value, key_type=key_type)
    assert pygob.decode(data) == {None: 1, "a": 2}

    result = go_verify("map_any_int", data)
    assert result["ok"] is True, result.get("error")
    assert result["value"] == load_testdata("map_nil_interface_key")[1]["value"]


def test_nil_key_needs_key_type():
    """With None first, the key type cannot be inferred, and the error says so."""
    with pytest.raises(GobEncodeError, match="key_type="):
        pygob.encode({None: 1, GobInterface("string", GOB_STRING, "a"): 2})
