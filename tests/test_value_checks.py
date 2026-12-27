"""The encoder checks every value against the wire kind of its slot.

A slot takes the Python types the decoder produces for its kind, plus a few
conversions, range-checked; anything else is a ``GobEncodeError`` that names
the slot (the struct and field, the element index, or the map key), the Go
kind and the Python type, never a ``TypeError``, ``OverflowError`` or a
silently changed value. ``bool`` is not taken for an ``int`` or the other
way round, and a struct value's keys must all be fields of its schema.
"""

from __future__ import annotations

import enum
import types
from dataclasses import dataclass

import pytest

import pygob
from pygob import (
    GOB_BOOL,
    GOB_BYTES,
    GOB_COMPLEX,
    GOB_FLOAT,
    GOB_INT,
    GOB_STRING,
    GOB_UINT,
    ArrayOf,
    FrozenGobStruct,
    GobEncodeError,
    GobStruct,
    MapOf,
    Schema,
    SemanticType,
    SliceOf,
    UInt,
    gobstruct,
)

INT64_MIN, INT64_MAX = -(1 << 63), (1 << 63) - 1
UINT64_MAX = (1 << 64) - 1


def _field(desc, value):
    """Encode *value* as field V of a one-field struct, and decode it back."""
    schema = Schema("S", V=desc)
    return pygob.decode(pygob.encode({"V": value}, schema=schema)).V


class Color(enum.IntEnum):
    RED = 1


# ---------------------------------------------------------------------------
# What each kind takes
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "desc,value,decoded",
    [
        (GOB_BOOL, True, True),
        (GOB_INT, INT64_MAX, INT64_MAX),
        (GOB_INT, INT64_MIN, INT64_MIN),
        (GOB_INT, Color.RED, 1),
        (GOB_INT, UInt(5), 5),
        (GOB_UINT, UINT64_MAX, UINT64_MAX),
        (GOB_UINT, UInt(7), 7),
        (GOB_FLOAT, 1.5, 1.5),
        (GOB_FLOAT, 3, 3.0),
        (GOB_COMPLEX, 1 + 2j, 1 + 2j),
        (GOB_COMPLEX, 1.5, 1.5 + 0j),
        (GOB_COMPLEX, 2, 2 + 0j),
        (GOB_STRING, "s", "s"),
        (GOB_BYTES, b"ab", b"ab"),
        (GOB_BYTES, bytearray(b"ab"), b"ab"),
        (GOB_BYTES, memoryview(b"ab"), b"ab"),
        (SliceOf(GOB_INT), (1, 2), [1, 2]),
        (ArrayOf(GOB_INT, 2), (1, 2), [1, 2]),
        (MapOf(GOB_STRING, GOB_INT), types.MappingProxyType({"a": 1}), {"a": 1}),
    ],
)
def test_slot_takes(desc, value, decoded):
    assert _field(desc, value) == decoded


@pytest.mark.parametrize(
    "desc,value,message",
    [
        (GOB_BOOL, 2, "Go bool takes a Python bool, got 'int'"),
        (GOB_BOOL, 1, "Go bool takes a Python bool, got 'int'"),
        (GOB_INT, True, r"Go int \(int64\) takes a Python int, got 'bool'"),
        (GOB_INT, 1.0, r"Go int \(int64\) takes a Python int, got 'float'"),
        (GOB_INT, 0.0, r"Go int \(int64\) takes a Python int, got 'float'"),
        (GOB_INT, INT64_MAX + 1, r"Go int \(int64\) holds -9223372036854775808 to 9223372036854775807, got 9223372036854775808"),
        (GOB_INT, INT64_MIN - 1, r"Go int \(int64\) holds .* got -9223372036854775809"),
        (GOB_UINT, -1, r"Go uint \(uint64\) holds 0 to 18446744073709551615, got -1"),
        (GOB_UINT, UINT64_MAX + 1, r"Go uint \(uint64\) holds 0 to .* got 18446744073709551616"),
        (GOB_UINT, False, r"Go uint \(uint64\) takes a Python int, got 'bool'"),
        (GOB_FLOAT, True, "Go float64 takes a Python float or int, got 'bool'"),
        (GOB_FLOAT, "1", "Go float64 takes a Python float or int, got 'str'"),
        (GOB_FLOAT, 10**400, "Go float64 cannot hold the int 1000"),
        (GOB_COMPLEX, False, "Go complex128 takes a Python complex, float or int, got 'bool'"),
        (GOB_COMPLEX, 10**400, "Go complex128 cannot hold the int 1000"),
        (GOB_STRING, b"s", "Go string takes a Python str, got 'bytes'"),
        (GOB_BYTES, "s", r"Go \[\]byte takes bytes, bytearray or memoryview, got 'str'"),
        (SliceOf(GOB_INT), "abc", "Go slice takes a list or tuple, got 'str'"),
        (ArrayOf(GOB_INT, 3), "abc", r"Go array \[3\] takes a list or tuple, got 'str'"),
        (MapOf(GOB_STRING, GOB_INT), [("a", 1)], "Go map takes a mapping such as a dict, got 'list'"),
        (Schema("P", X=GOB_INT), [1], "Go struct 'P' takes a dict, GobStruct, FrozenGobStruct or @gobstruct instance, got 'list'"),
    ],
)
def test_slot_refuses(desc, value, message):
    with pytest.raises(GobEncodeError, match=f"^S.V: {message}"):
        _field(desc, value)


def test_zero_of_another_kind_is_not_left_out():
    """False is not the int 0, and 0.0 is not either: neither is left out as
    if it were, they are refused."""
    for value in (False, 0.0):
        with pytest.raises(GobEncodeError, match="Go int"):
            _field(GOB_INT, value)


def test_top_level_values():
    with pytest.raises(GobEncodeError, match=r"Go int \(int64\) holds"):
        pygob.encode(INT64_MAX + 1)
    with pytest.raises(GobEncodeError, match=r"Go uint \(uint64\) holds"):
        pygob.encode(UInt(UINT64_MAX + 1))
    assert pygob.decode(pygob.encode(INT64_MIN)) == INT64_MIN
    assert pygob.decode(pygob.encode(bytearray(b"ab"))) == b"ab"
    assert pygob.decode(pygob.encode(memoryview(b"ab"))) == b"ab"
    assert pygob.decode(pygob.encode([bytearray(b"a"), b"b"])) == [b"a", b"b"]


def test_inferred_collections_check_every_element():
    """The first element says what the rest must be: [True, 2] was [True, True]."""
    with pytest.raises(GobEncodeError, match=r"^\[1\]: Go bool takes a Python bool, got 'int'"):
        pygob.encode([True, 2])
    with pytest.raises(GobEncodeError, match=r"^\(key 2\): Go bool takes a Python bool"):
        pygob.encode({True: "a", 2: "b"})
    with pytest.raises(GobEncodeError, match=r"^\['b'\]: Go int"):
        pygob.encode({"a": 1, "b": 2.5})


# ---------------------------------------------------------------------------
# Structs
# ---------------------------------------------------------------------------

POINT = Schema("Point", X=GOB_INT, Y=GOB_INT)


def test_unknown_dict_key_is_refused():
    with pytest.raises(GobEncodeError, match=r"^struct 'Point' has no field 'Typo' \(its fields: X, Y\)"):
        pygob.encode({"X": 1, "Typo": 2}, schema=POINT)


def test_unknown_gobstruct_field_is_refused():
    point = GobStruct("Point", POINT, X=1, Y=2)
    point.x = 9   # a typo for X
    with pytest.raises(GobEncodeError, match="struct 'Point' has no field 'x'"):
        pygob.encode(point)


def test_unknown_key_in_a_nested_struct():
    line = Schema("Line", A=POINT, B=POINT)
    with pytest.raises(GobEncodeError, match=r"^Line.B: struct 'Point' has no field 'Z'"):
        pygob.encode({"A": {"X": 1}, "B": {"Z": 1}}, schema=line)


def test_struct_of_another_type_is_refused():
    other = GobStruct("Point", Schema("Point", Count=GOB_INT), Count=1)
    line = Schema("Line", A=POINT)
    with pytest.raises(GobEncodeError, match=r"^Line.A: Go struct 'Point' cannot take a GobStruct of another type"):
        pygob.encode({"A": other}, schema=line)
    with pytest.raises(GobEncodeError, match="cannot take a GobStruct of another type"):
        pygob.encode(other, schema=POINT)


def test_struct_with_an_equal_schema_is_taken():
    """An equal schema is the same type, however it was built."""
    line = Schema("Line", A=POINT)
    copy = GobStruct("Point", Schema("Point", X=GOB_INT, Y=GOB_INT), X=1, Y=2)
    frozen = FrozenGobStruct("Point", Schema("Point", X=GOB_INT, Y=GOB_INT), X=3, Y=4)
    assert pygob.decode(pygob.encode({"A": copy}, schema=line)).A == {"X": 1, "Y": 2}
    data = pygob.encode({frozen: 1}, key_type=POINT, elem_type=GOB_INT)
    assert pygob.decode(data) == {FrozenGobStruct("Point", POINT, X=3, Y=4): 1}


def test_gobstruct_instance_of_another_class_is_refused():
    @gobstruct("Point")
    @dataclass
    class Point3:
        X: int
        Y: int
        Z: int

    line = Schema("Line", A=POINT)
    with pytest.raises(GobEncodeError, match="cannot take a Point3 of another type"):
        pygob.encode({"A": Point3(1, 2, 3)}, schema=line)


def test_plain_dataclass_is_not_a_struct():
    @dataclass
    class Plain:
        X: int
        Y: int

    line = Schema("Line", A=POINT)
    with pytest.raises(GobEncodeError, match="Go struct 'Point' takes a dict"):
        pygob.encode({"A": Plain(1, 2)}, schema=line)


# ---------------------------------------------------------------------------
# Where the value is
# ---------------------------------------------------------------------------


def test_message_names_the_path():
    outer = Schema("Outer", Items=SliceOf(POINT), ByName=MapOf(GOB_STRING, POINT))
    with pytest.raises(GobEncodeError, match=r"^Outer.Items\[1\].Y: Go int \(int64\) takes a Python int, got 'str'$"):
        pygob.encode({"Items": [{"X": 1}, {"Y": "2"}]}, schema=outer)
    with pytest.raises(GobEncodeError, match=r"^Outer.ByName\['b'\].X: Go int"):
        pygob.encode({"ByName": {"a": {}, "b": {"X": 1.5}}}, schema=outer)
    keyed = Schema("Keyed", M=MapOf(POINT, GOB_STRING))
    key = FrozenGobStruct("Point", POINT, X=1, Y="2")
    with pytest.raises(GobEncodeError, match=r"^Keyed.M \(key FrozenGobStruct\('Point', X=1, Y='2'\)\).Y: Go int"):
        pygob.encode({"M": {key: "a"}}, schema=keyed)


def test_message_names_the_interface():
    box = Schema("Box", V=pygob.GOB_INTERFACE)
    inner = pygob.GobInterface("main.Point", POINT, {"X": "1"})
    with pytest.raises(GobEncodeError, match=r"^Box.V \(main.Point\).X: Go int"):
        pygob.encode({"V": inner}, schema=box)


def test_semantic_value_of_the_wrong_kind():
    status = SemanticType(wire_type=GOB_STRING, encode=lambda s: s, decode=str, zero="")
    with pytest.raises(GobEncodeError, match=r"^S.V: Go string takes a Python str, got 'int'"):
        _field(status, 3)


def test_user_code_errors_are_encode_errors():
    def boom(_value):
        raise KeyError("boom")

    failing = SemanticType(wire_type=GOB_INT, encode=boom, decode=int, zero=0)
    with pytest.raises(GobEncodeError, match="S.V: SemanticType encode failed") as info:
        _field(failing, 3)
    assert isinstance(info.value.__cause__, KeyError)


def test_new_forms_reach_go(go_verify):
    """A bytearray or memoryview for []byte, a mapping that is not a dict for
    a map, and a tuple for a slice write the same bytes as bytes, dict and
    list, and Go reads them."""
    assert pygob.encode(bytearray(b"hi")) == pygob.encode(memoryview(b"hi")) == pygob.encode(b"hi")
    result = go_verify("scalar_bytes", pygob.encode(bytearray(b"hi")))
    assert result["ok"] is True, result.get("error")

    proxy = types.MappingProxyType({"a": 1, "b": 2})
    assert pygob.decode(pygob.encode(proxy)) == {"a": 1, "b": 2}
    result = go_verify("map_string_int", pygob.encode(proxy))
    assert result == {"ok": True, "value": {"a": 1, "b": 2}}

    tree = Schema("Tree", Name=GOB_STRING)
    tree.fields["Kids"] = SliceOf(tree)
    leaf = GobStruct("Tree", tree, Name="leaf", Kids=())
    root = GobStruct("Tree", tree, Name="root", Kids=(leaf, leaf))
    data = pygob.encode(root)
    assert data == pygob.encode(GobStruct("Tree", tree, Name="root", Kids=[GobStruct("Tree", tree, Name="leaf", Kids=[])] * 2))
    result = go_verify("tree_stream", data)
    assert result["ok"] is True, result.get("error")
    kid = {"$type": "Tree", "Name": "leaf", "Kids": []}
    assert result["value"] == [{"$type": "Tree", "Name": "root", "Kids": [kid, kid]}]
