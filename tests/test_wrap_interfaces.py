"""``wrap_interfaces``: interface values decode to ``GobInterface``.

With ``Decoder(..., wrap_interfaces=True)`` (or ``decode(...)``), every
interface value that is not nil decodes to ``GobInterface(name, type,
value)``: the name the stream sent, its concrete type's descriptor, and the
value decoded as usual. So any value, not only a struct, re-encodes into an
interface as it came. The ``interface_wrapped`` fixture is a stream of
top-level interface values a fresh Go process wrote; its sidecar renders what
encoding/gob decodes into an ``any`` with ``typedTree``, as ``go_verify``'s
``any_stream`` does, so the Go round trips below compare Go types as well as
values.
"""

from __future__ import annotations

import io
from datetime import datetime, timezone

import pytest

import pygob
from pygob import (
    DEFAULT_CODECS,
    GOB_BOOL,
    GOB_FLOAT,
    GOB_INT,
    GOB_INTERFACE,
    GOB_STRING,
    GOB_UINT,
    ArrayOf,
    Decoder,
    Encoder,
    EndOfStreamError,
    GobDecodeError,
    GobEncoded,
    GobInterface,
    GobStruct,
    MapOf,
    Marshaler,
    Schema,
    SliceOf,
)
from pygob.codec import encode_int, encode_string, encode_uint
from pygob.wire import INTERFACE
from tests.conftest import load_testdata

POINT = Schema("Point", X=GOB_INT, Y=GOB_INT)
STAMP = datetime(2024, 1, 2, 3, 4, 5, tzinfo=timezone.utc)


def _decode_all(data: bytes, **options) -> list:
    dec = Decoder(io.BytesIO(data), **options)
    values = []
    while True:
        try:
            values.append(dec.decode())
        except EndOfStreamError:
            return values


def _encode_all(values, **options) -> bytes:
    buf = io.BytesIO()
    enc = Encoder(buf, **options)
    for value in values:
        enc.encode(value)
    return buf.getvalue()


def _typed_tree(value):
    """Render a value decoded with wrap_interfaces the way go_verify's
    typedTree renders what Go decodes: a GobInterface as {"$T": its Go type,
    "v": its value}, a struct as its fields plus "$type", a time as Go's JSON
    writes one."""
    if isinstance(value, GobInterface):
        return {"$T": value.go_name, "v": _typed_tree(value.value)}
    if isinstance(value, GobStruct):
        return {"$type": value.gob_type, **{k: _typed_tree(v) for k, v in value.items()}}
    if isinstance(value, (list, tuple)):
        return [_typed_tree(v) for v in value]
    if isinstance(value, dict):
        return {str(k): _typed_tree(v) for k, v in value.items()}
    if isinstance(value, datetime):
        return value.isoformat().replace("+00:00", "Z")
    return value


def _self_containing():
    s: SliceOf = SliceOf(lambda: s)
    m: MapOf = MapOf(GOB_STRING, lambda: m)
    a: ArrayOf = ArrayOf(lambda: SliceOf(a), 2)
    return s, m, a


# ---------------------------------------------------------------------------
# What the fixture decodes to
# ---------------------------------------------------------------------------


def test_every_value_is_wrapped():
    data, _ = load_testdata("interface_wrapped")
    values = _decode_all(data, wrap_interfaces=True)
    s, m, a = _self_containing()
    leaf = Schema("Leaf", X=GOB_INT)
    expected = [
        GobInterface("int", GOB_INT, 42),
        GobInterface("[]int", SliceOf(GOB_INT), [1, 2]),
        GobInterface("map[string]int", MapOf(GOB_STRING, GOB_INT), {"a": 1}),
        GobInterface("main.Celsius", GOB_FLOAT, 21.5),
        GobInterface("time.Time", Marshaler("Time", "gob"), values[4].value),
        GobInterface("main.Point", POINT, {"X": 3, "Y": 4}),
        GobInterface("*main.PtrPoint", Schema("PtrPoint", X=GOB_INT, Y=GOB_INT), {"X": 5, "Y": 6}),
        GobInterface("main.S", s, [[], [[]]]),
        GobInterface("main.M", m, {"a": {"b": {}}}),
        GobInterface("main.A", a, [[[[], []]], []]),
        GobInterface(
            "main.Container",
            Schema("Container", Name=GOB_STRING, Value=GOB_INTERFACE),
            {"Name": "box", "Value": GobInterface("main.Celsius", GOB_FLOAT, 1.5)},
        ),
        GobInterface("[]interface {}", SliceOf(GOB_INTERFACE), [
            GobInterface("main.Leaf", leaf, {"X": 1}),
            GobInterface("int", GOB_INT, 5),
            None,
            GobInterface("[]interface {}", SliceOf(GOB_INTERFACE), [
                GobInterface("string", GOB_STRING, "deep"), GobInterface("int64", GOB_INT, 7),
            ]),
        ]),
        GobInterface("map[string]interface {}", MapOf(GOB_STRING, GOB_INTERFACE), {
            "k": GobInterface("uint8", GOB_UINT, 9),
        }),
    ]
    assert values == expected
    assert values[4].value == GobEncoded("Time", values[4].value.data, "gob")


def test_names_are_the_go_types():
    """Each wrapper's name is the Go type encoding/gob decodes the value to."""
    data, spec = load_testdata("interface_wrapped")
    values = _decode_all(data, wrap_interfaces=True, codecs=DEFAULT_CODECS)
    assert [_typed_tree(v) for v in values] == spec["values"]


def test_a_wrapped_struct_keeps_its_go_name_and_shares_its_schema():
    data, _ = load_testdata("interface_wrapped")
    values = _decode_all(data, wrap_interfaces=True)
    point, ptr_point = values[5], values[6]
    assert isinstance(point.value, GobStruct)
    assert point.value.go_name == "main.Point"
    assert point.wire_type is point.value.gob_schema
    assert ptr_point.value.go_name == "*main.PtrPoint"


def test_codecs_apply_inside_the_wrapper():
    data, _ = load_testdata("interface_wrapped")
    time_value = _decode_all(data, wrap_interfaces=True, codecs=DEFAULT_CODECS)[4]
    assert time_value == GobInterface("time.Time", Marshaler("Time", "gob"), STAMP)


def test_off_by_default():
    """Without the option, an interface value decodes to the value it holds."""
    data, _ = load_testdata("interface_wrapped")
    values = _decode_all(data)
    assert values[:4] == [42, [1, 2], {"a": 1}, 21.5]
    assert values[5] == {"X": 3, "Y": 4} and values[5].go_name == "main.Point"
    assert values[10].Value == 1.5
    assert pygob.decode(data) == 42  # decode() too
    assert pygob.decode(data, wrap_interfaces=True) == GobInterface("int", GOB_INT, 42)


def test_nil_interface_stays_none():
    data, _ = load_testdata("map_nil_interface_key")
    assert pygob.decode(data, wrap_interfaces=True) == {
        None: 1, GobInterface("string", GOB_STRING, "a"): 2,
    }


# ---------------------------------------------------------------------------
# Go reads back what it wrote
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("codecs", [None, DEFAULT_CODECS], ids=["raw", "codecs"])
def test_round_trip_through_go(go_verify, codecs):
    """Every value goes back as a top-level interface value of the same Go
    type: an int, a named float, a time.Time, a pointer-registered struct, a
    collection that contains itself, interfaces inside interfaces."""
    data, spec = load_testdata("interface_wrapped")
    values = _decode_all(data, wrap_interfaces=True, codecs=codecs)
    again = _encode_all(values, codecs=codecs)
    assert _decode_all(again, wrap_interfaces=True, codecs=codecs) == values

    result = go_verify("any_stream", again)
    assert result["ok"] is True, result.get("error")
    assert result["value"] == spec["values"]


def test_top_level_struct_needs_the_wrapper(go_verify):
    """Go's Encode(&x), with x an any holding a Point: decoded plain, the
    struct re-encodes as a struct, which Go cannot decode into an any; decoded
    wrapped, it re-encodes as the interface value it was."""
    data, spec = load_testdata("interface_wrapped")
    plain = _decode_all(data)[5]
    result = go_verify("any_stream", pygob.encode(plain))
    assert result["ok"] is False
    assert "received concrete type Point" in result["error"]

    wrapped = _decode_all(data, wrap_interfaces=True)[5]
    result = go_verify("any_stream", pygob.encode(wrapped))
    assert result["ok"] is True, result.get("error")
    assert result["value"] == [spec["values"][5]]


@pytest.mark.parametrize("name,case", [
    ("interface_nested", "outer_stream"),
    ("interface_nested_deep", "outer_stream"),
    ("interface_nested_collections", "outer_stream"),
    ("interface_top_level", "any_stream"),
    ("interface_go_names", "any_slice_stream"),
])
def test_older_fixtures_round_trip_wrapped(go_verify, name: str, case: str):
    """Interfaces nested in structs, slices and maps, wrapped and re-encoded."""
    data, spec = load_testdata(name)
    values = _decode_all(data, wrap_interfaces=True)
    result = go_verify(case, _encode_all(values))
    assert result["ok"] is True, result.get("error")
    if case == "outer_stream":  # rendered by tree, as the sidecar is
        assert result["value"] == spec["values"]


def test_interface_key_holding_a_struct(go_verify):
    """map[interface{}]int holding a Span: the key is a GobInterface around a
    FrozenGobStruct, which hashes, and the map re-encodes."""
    data, spec = load_testdata("map_interface_key")
    decoded = pygob.decode(data, wrap_interfaces=True)
    (key,) = decoded
    assert isinstance(key, GobInterface) and key.go_name == "main.Span"
    assert hash(key) == hash(GobInterface(key.go_name, key.wire_type, key.value))
    result = go_verify("map_interface_key", pygob.encode(decoded))
    assert result["ok"] is True, result.get("error")
    assert result["value"] == spec["value"]


# ---------------------------------------------------------------------------
# Keys that are distinct in Go but equal in Python
# ---------------------------------------------------------------------------


def test_distinct_keys_stay_distinct(go_verify):
    """Go's map[any]int{int(1): 1, int64(1): 2, true: 3, float64(1): 4, "a": 5}."""
    data, spec = load_testdata("map_any_distinct_keys")
    # True == 1 == 1.0 in Python: four of the keys would be one, so unwrapped
    # the map is refused rather than decoded with entries lost.
    with pytest.raises(GobDecodeError, match="3 of its keys are distinct in Go but equal"):
        pygob.decode(data)

    wrapped = pygob.decode(data, wrap_interfaces=True)
    assert wrapped == {
        GobInterface("int", GOB_INT, 1): 1,
        GobInterface("int64", GOB_INT, 1): 2,
        GobInterface("bool", GOB_BOOL, True): 3,
        GobInterface("float64", GOB_FLOAT, 1.0): 4,
        GobInterface("string", GOB_STRING, "a"): 5,
    }
    result = go_verify("map_any_int", pygob.encode(wrapped))
    assert result["ok"] is True, result.get("error")
    assert result["value"] == spec["value"]


# ---------------------------------------------------------------------------
# Malformed input
# ---------------------------------------------------------------------------


def _interface_holding_an_interface() -> bytes:
    """A top-level interface value named "x" whose concrete type ID is the
    interface type itself, holding a nil interface. No Go encoder writes one."""
    inner = b"\x00" + encode_uint(0)  # singleton marker, then a nil interface
    body = (encode_int(INTERFACE) + b"\x00" + encode_string("x") + encode_int(INTERFACE)
            + encode_uint(len(inner)) + inner)
    return encode_uint(len(body)) + body


# Go's checked bytes: a top-level interface named "main.X" whose concrete type
# ID is 8. Go refuses them even with main.X registered ("want struct type
# main.X; got non-struct"): every registered type is concrete.
X1 = bytes.fromhex("0d1000066d61696e2e5810020000")


@pytest.mark.parametrize("data", [_interface_holding_an_interface(), X1], ids=["nil-inside", "x1"])
@pytest.mark.parametrize("wrap", [False, True], ids=["plain", "wrap_interfaces"])
def test_interface_as_concrete_type_is_an_error(data, wrap):
    """An interface whose concrete type is the interface type itself is a
    GobDecodeError, wrapped or not, as Go refuses it; unwrapped, it used to
    decode to None."""
    with pytest.raises(GobDecodeError, match="has an interface as its concrete type"):
        pygob.decode(data, wrap_interfaces=wrap)
