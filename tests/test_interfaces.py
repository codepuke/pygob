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
    with pytest.raises(GobEncodeError, match=r"^\(int\): Go int \(int64\) takes a Python int, got 'str'"):
        pygob.encode(GobInterface("int", GOB_INT, "nope"))
    with pytest.raises(GobEncodeError, match=r"^\(main.Point\): Go struct 'Point' takes a dict"):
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


def test_nil_key_makes_an_interface_key():
    """A None key can only be a nil interface, so the keys are interfaces,
    whichever comes first; a bare value among them still needs its name."""
    data = pygob.encode({None: 1, GobInterface("string", GOB_STRING, "a"): 2})
    assert pygob.decode(data) == {None: 1, "a": 2}
    with pytest.raises(GobEncodeError, match=r"^\(key 'a'\): interface value must be a GobInterface"):
        pygob.encode({None: 1, "a": 2})


# ---------------------------------------------------------------------------
# Nil interfaces at the top level, and first in a collection
# ---------------------------------------------------------------------------


def test_top_level_nil_interface():
    """encode(None) writes Go's Encode(&x) with x a nil any: 03 10 00 00."""
    from tests.conftest import load_testdata

    data, _ = load_testdata("top_nil_interface")
    assert data == bytes.fromhex("03100000")
    assert pygob.encode(None) == data
    assert pygob.decode(data) is None


@pytest.mark.parametrize("fixture,case", [
    ("top_any_slice_nil_first", "any_slice_stream"),
    ("top_any_map_nil_value", "map_string_any_stream"),
    ("top_nil_interface", "any_stream"),
    ("map_nil_interface_key", "map_any_int"),
])
def test_reencode_nil_interfaces(go_verify, fixture, case):
    """Go's []any{nil, 1, "a"}, map[string]any{"a": nil, "b": 1}, a top-level
    nil any and map[any]int{nil: 1, "a": 2}, decoded with wrap_interfaces,
    re-encode with no types given: a None element, key or value makes that
    position an interface."""
    from tests.conftest import load_testdata

    data, spec = load_testdata(fixture)
    again = pygob.encode(pygob.decode(data, wrap_interfaces=True))
    result = go_verify(case, again)
    assert result["ok"] is True, result.get("error")
    expected = spec["value"] if fixture == "map_nil_interface_key" else spec["values"]
    assert result["value"] == expected


def test_none_first_makes_an_interface_slice():
    assert pygob.decode(pygob.encode([None, GobInterface("int", GOB_INT, 1)])) == [None, 1]
    assert pygob.decode(pygob.encode([None])) == [None]
    assert pygob.decode(pygob.encode({"a": None})) == {"a": None}
    with pytest.raises(GobEncodeError, match=r"^\[1\]: interface value must be a GobInterface.*GobInterface\('int', GOB_INT, 42\)"):
        pygob.encode([None, 1])


# ---------------------------------------------------------------------------
# A struct from an interface keeps its registered Go name (go_name)
# ---------------------------------------------------------------------------


def test_struct_from_an_interface_keeps_its_go_name():
    """Go's []any{Point{3, 4}, &PtrPoint{5, 6}}, with gob.Register(Point{}) and
    gob.Register(&PtrPoint{}): each struct keeps the name it was sent under,
    verbatim, pointer star included."""
    from tests.conftest import load_testdata

    data, _ = load_testdata("interface_go_names")
    point, ptr_point = pygob.decode(data)
    assert (point.gob_type, point.go_name) == ("Point", "main.Point")
    assert (ptr_point.gob_type, ptr_point.go_name) == ("PtrPoint", "*main.PtrPoint")
    assert pygob.decode(pygob.encode(_point(1, 2))).go_name is None


def test_go_name_round_trips_through_go(go_verify):
    """Decode Go's []any of registered structs, re-encode it with no
    registration, and Go reads back the same types."""
    from tests.conftest import load_testdata

    data, _ = load_testdata("interface_go_names")
    values = pygob.decode(data)
    result = go_verify("any_slice_stream", pygob.encode(values, elem_type=GOB_INTERFACE))
    assert result["ok"] is True, result.get("error")
    assert result["value"] == [[
        _typed("main.Point", {"$type": "Point", "X": 3, "Y": 4}),
        _typed("*main.PtrPoint", {"$type": "PtrPoint", "X": 5, "Y": 6}),
    ]]


def test_decoded_struct_with_an_interface_field_reencodes(go_verify):
    """A decoded Container whose Value holds a main.Point re-encodes as it
    came: the Point keeps its name, so no Encoder.register is needed."""
    from tests.conftest import load_testdata

    data, _ = load_testdata("interface_value")
    result = go_verify("container_stream", pygob.encode(pygob.decode(data)))
    assert result["ok"] is True, result.get("error")
    assert result["value"] == [{
        "$type": "Container",
        "Name": "test",
        "Value": _typed("main.Point", {"$type": "Point", "X": 1, "Y": 2}),
    }]


def test_frozen_struct_key_keeps_its_go_name(go_verify):
    """A struct in an interface map key is frozen, and keeps its go_name too."""
    from tests.conftest import load_testdata

    data, _ = load_testdata("map_interface_key")
    decoded = pygob.decode(data)
    (key,) = decoded
    assert key.go_name == "main.Span"
    result = go_verify("map_interface_key", pygob.encode(decoded, key_type=GOB_INTERFACE))
    assert result["ok"] is True, result.get("error")
    assert result["value"] == go_verify("map_interface_key", data)["value"]


def test_go_name_comes_first_then_the_registry_then_the_bare_name():
    """The encoder names a struct in an interface by its go_name, else by
    Encoder.register, else by its bare schema name."""

    def name_sent(value, register: str | None = None) -> str:
        buf = io.BytesIO()
        enc = Encoder(buf)
        if register:
            enc.register(register, POINT)
        enc.encode({"Name": "n", "Value": value}, schema=CONTAINER)
        return pygob.decode(buf.getvalue()).Value.go_name

    carried = _point(1, 2)
    carried.go_name = "main.Point"
    assert name_sent(carried, register="other.Point") == "main.Point"
    assert name_sent(_point(1, 2), register="other.Point") == "other.Point"
    assert name_sent(_point(1, 2)) == "Point"


def test_go_name_is_not_part_of_equality():
    """go_name rides along: it changes neither equality nor a frozen key's hash."""
    from tests.conftest import load_testdata

    data, _ = load_testdata("map_interface_key")
    (key,) = pygob.decode(data)
    plain = pygob.FrozenGobStruct._of(key.gob_type, key.gob_schema, dict(key))
    assert plain.go_name is None and key == plain and hash(key) == hash(plain)
    named = _point(1, 2)
    named.go_name = "main.Point"
    assert named == _point(1, 2)
    assert "go_name" not in named and "main.Point" not in repr(named)
    with pytest.raises(AttributeError, match="immutable"):
        key.go_name = "x"  # type: ignore[misc]


def test_interface_name_must_be_utf8():
    """An interface's type name, like a type definition's, must be valid UTF-8."""
    from pygob.codec import encode_int, encode_string

    good = pygob.encode({"Name": "n", "Value": _point(1, 2)}, schema=CONTAINER)
    # The interface's name is followed by Point's type id, 66 (Container is 65).
    name = encode_string("Point") + encode_int(66)
    assert good.count(name) == 1
    bad = good.replace(name, b"\x05Poin\xff" + encode_int(66))
    with pytest.raises(pygob.GobDecodeError, match="interface type name"):
        pygob.decode(bad)


# ---------------------------------------------------------------------------
# Interface type names Go's decoder accepts
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["main." + "X" * 1100, "é" * 513], ids=["ascii", "two-byte"])
def test_interface_name_over_1024_bytes_is_refused(name):
    """Go's decoder refuses a concrete type name over 1,024 bytes, so the
    encoder does not write one: a GobInterface's, a struct's go_name, or a
    registered name. The bytes are counted in UTF-8."""
    size = len(name.encode())
    message = rf"interface type name of {size} bytes exceeds the 1024-byte limit Go's decoder accepts"
    with pytest.raises(GobEncodeError, match=message):
        pygob.encode(GobInterface(name, GOB_INT, 1))
    point = GobStruct("Point", POINT, X=1, Y=2)
    point.go_name = name
    with pytest.raises(GobEncodeError, match=message):
        pygob.encode({"Name": "n", "Value": point}, schema=CONTAINER)
    enc = Encoder(io.BytesIO())
    enc.register(name, POINT)
    with pytest.raises(GobEncodeError, match=message):
        enc.encode({"Name": "n", "Value": GobStruct("Point", POINT, X=1, Y=2)}, schema=CONTAINER)


def test_interface_name_of_1024_bytes_is_written():
    name = "main." + "X" * 1019
    data = pygob.encode(GobInterface(name, GOB_INT, 1))
    assert pygob.decode(data, wrap_interfaces=True) == GobInterface(name, GOB_INT, 1)


@pytest.mark.parametrize("name", ["main.\udcff", "a\ud800b"], ids=["surrogate-escape", "lone-surrogate"])
def test_interface_name_that_is_not_utf8_is_refused(name):
    """pygob's decoder reads an interface type name as strict UTF-8, so the
    encoder does not write one that is not: a surrogate-escaped byte, which
    a string value may carry, is refused in a name, from a GobInterface, a
    struct's go_name or a registered name, before anything is written."""
    message = r"interface type name .* is not valid UTF-8"
    with pytest.raises(GobEncodeError, match=message):
        pygob.encode(GobInterface(name, GOB_INT, 1))
    point = GobStruct("Point", POINT, X=1, Y=2)
    point.go_name = name
    buf = io.BytesIO()
    with pytest.raises(GobEncodeError, match=message):
        Encoder(buf).encode({"Name": "n", "Value": point}, schema=CONTAINER)
    enc = Encoder(io.BytesIO())
    enc.register(name, POINT)
    with pytest.raises(GobEncodeError, match=message):
        enc.encode({"Name": "n", "Value": GobStruct("Point", POINT, X=1, Y=2)}, schema=CONTAINER)
    # A string value keeps its surrogate escapes, as before.
    assert pygob.decode(pygob.encode("a\udcffb"), string_errors="surrogateescape") == "a\udcffb"
