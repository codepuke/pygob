"""Struct types that share a Go name.

gob names a struct type by its bare name, so Go's ``a.Point`` and ``b.Point``
(two packages, or two function-local types) both travel as ``"Point"``, under
distinct type IDs. The encoder gives two struct schemas one type ID exactly
when they produce the same definition: the same name, the same field names in
the same order, and field types that are the same wire types. So distinct
types never share an ID, whatever their names, and two descriptors of one Go
type always do, which Go requires when one field's type reaches the type
twice.

The fixtures are written by ``tests/generate_testdata.go``, from the Go types
in ``tests/samename``; their sidecars hold what encoding/gob decodes, rendered
by ``typedTree``, as ``tests/go_verify`` renders what it reads back.
"""

from __future__ import annotations

import io

import pytest

from pygob import (
    GOB_DURATION,
    GOB_INT,
    GOB_INTERFACE,
    GOB_STRING,
    Decoder,
    Encoder,
    EndOfStreamError,
    FrozenGobStruct,
    GobStruct,
    MapOf,
    Schema,
    SliceOf,
)
from tests.conftest import load_testdata


def _decode_all(data: bytes, **options) -> list:
    dec = Decoder(io.BytesIO(data), **options)
    values = []
    while True:
        try:
            values.append(dec.decode())
        except EndOfStreamError:
            return values


def _encode_all(*values, **kwargs) -> bytes:
    buf = io.BytesIO()
    enc = Encoder(buf)
    for value in values:
        enc.encode(value, **kwargs)
    return buf.getvalue()


def _definitions(data: bytes) -> list[str]:
    """The names of the struct types *data* defines, in order."""
    dec = Decoder(io.BytesIO(data))
    names = []
    while True:
        try:
            msg_id, payload = dec._read_message()
        except EndOfStreamError:
            return names
        if msg_id < 0:
            dec._process_type_definition(-msg_id, payload)
            wt = dec._type_registry[-msg_id]
            if wt.struct_t is not None:
                names.append(wt.struct_t.common.name)


# ---------------------------------------------------------------------------
# Go writes, pygob decodes and re-encodes, Go reads each type back
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("wrap", [False, True], ids=["plain", "wrap_interfaces"])
@pytest.mark.parametrize(
    "case", ["samename", "samepair", "samename_iface", "samename_stream", "sameshape"]
)
def test_go_round_trip(go_verify, case, wrap):
    data, spec = load_testdata(case)
    again = _encode_all(*_decode_all(data, wrap_interfaces=wrap))
    result = go_verify(case, again)
    assert result["ok"] is True, result.get("error")
    assert result["value"] == spec["values"]


def test_decoded_types_keep_their_fields():
    data, _ = load_testdata("samepair")
    (pair,) = _decode_all(data)
    assert list(pair.A.keys()) == ["X", "Y"] and list(pair.B.keys()) == ["Y", "X"]
    (again,) = _decode_all(_encode_all(pair))
    assert again.A == {"X": 1, "Y": 2} and again.B == {"Y": 3, "X": 4}
    assert list(again.B.gob_schema.fields) == ["Y", "X"]


def test_one_definition_two_go_types():
    """a.Same and b.Same have one definition: they may share a type ID, and
    their interface values keep their names."""
    data, _ = load_testdata("sameshape")
    shape, box_a, box_b = _decode_all(data)
    assert shape.A.gob_schema is not shape.B.gob_schema  # one per wire type ID
    again = _encode_all(shape, box_a, box_b)
    assert _definitions(again) == ["SameShape", "Same", "Box"]
    assert [b.V.go_name for b in _decode_all(again)[1:]] == ["a.Same", "b.Same"]


# ---------------------------------------------------------------------------
# Schemas built in Python
# ---------------------------------------------------------------------------


def test_distinct_schemas_with_one_name():
    """Three schemas named Point, of different shapes, on one encoder."""
    a = Schema("Point", X=GOB_INT, Y=GOB_INT)
    b = Schema("Point", Count=GOB_INT)
    c = Schema("Point", Name=GOB_STRING)
    buf = io.BytesIO()
    enc = Encoder(buf)
    enc.encode({"X": 1, "Y": 2}, schema=a)
    enc.encode({"Count": 99}, schema=b)
    enc.encode({"Name": "hello"}, schema=c)
    values = _decode_all(buf.getvalue())
    assert values == [{"X": 1, "Y": 2}, {"Count": 99}, {"Name": "hello"}]
    assert _definitions(buf.getvalue()) == ["Point", "Point", "Point"]


def test_field_order_makes_another_type():
    """Go's struct{X, Y int} and struct{Y, X int} are different types."""
    xy = Schema("Pair", X=GOB_INT, Y=GOB_INT)
    yx = Schema("Pair", Y=GOB_INT, X=GOB_INT)
    outer = Schema("SamePair", A=xy, B=yx)
    data = _encode_all({"A": {"X": 1, "Y": 2}, "B": {"Y": 3, "X": 4}}, schema=outer)
    assert _definitions(data) == ["SamePair", "Pair", "Pair"]
    (value,) = _decode_all(data)
    assert list(value.B.keys()) == ["Y", "X"] and value.B == {"Y": 3, "X": 4}


@pytest.mark.parametrize("name", ["Point", ""], ids=["named", "unnamed"])
def test_equal_schemas_share_one_definition(name):
    """Two descriptors of one Go type, however built, are one type ID: named
    or unnamed, and with fields that are the same wire type (time.Duration
    is an int on the wire)."""
    p1 = Schema(name, X=GOB_INT, Y=GOB_DURATION)
    p2 = Schema(name, X=GOB_INT, Y=GOB_INT)
    holder = Schema("Holder", A=p1, B=p2, C=SliceOf(Schema(name, X=GOB_INT, Y=GOB_INT)))
    data = _encode_all({"A": {"X": 1}, "B": {"Y": 2}, "C": [{"X": 3}]}, schema=holder)
    assert _definitions(data) == ["Holder", name]


@pytest.mark.parametrize("name", ["Point", ""], ids=["named", "unnamed"])
def test_inline_schemas_in_one_field(go_verify, name):
    """Go's struct{ M map[Point]Point } with the key and value described by
    two Schema objects: Go refuses a field whose type reaches one local type
    through two type IDs, so they must share one."""
    key = Schema(name, X=GOB_INT, Y=GOB_INT)
    val = Schema(name, X=GOB_INT, Y=GOB_INT)
    point_map = Schema("PointMap", M=MapOf(key, val))
    data = _encode_all(
        {"M": {FrozenGobStruct(name, key, X=1, Y=2): {"X": 3, "Y": 4}}}, schema=point_map
    )
    result = go_verify("point_map", data)
    assert result["ok"] is True, result.get("error")
    assert result["value"] == [
        {"$type": "PointMap", "M": {"{1 2}": {"$type": "Point", "X": 3, "Y": 4}}}
    ]


def _node_schema(name: str = "Node") -> Schema:
    """Go's type Node struct { V int; Next *Node }, built afresh each call."""
    node = Schema(name, V=GOB_INT)
    node.fields["Next"] = node
    return node


def test_equal_recursive_schemas_built_twice(go_verify):
    """Two schemas of one recursive type, built by a helper, and two linked
    to each other, which reach Node through both objects in one field."""
    n1, n2 = _node_schema(), _node_schema()
    c1, c2 = Schema("Node", V=GOB_INT), Schema("Node", V=GOB_INT)
    c1.fields["Next"], c2.fields["Next"] = c2, c1
    two = Schema("TwoNodes", A=n1, B=c1)
    value = {
        "A": GobStruct("Node", n1, V=1, Next=GobStruct("Node", n2, V=2, Next=None)),
        "B": GobStruct("Node", c1, V=3, Next=GobStruct("Node", c2, V=4, Next=None)),
    }
    data = _encode_all(value, schema=two)
    assert _definitions(data) == ["TwoNodes", "Node"]
    result = go_verify("two_nodes", data)
    assert result["ok"] is True, result.get("error")
    def node(v, nxt):
        return {"$type": "Node", "V": v, "Next": nxt}

    assert result["value"] == [
        {"$type": "TwoNodes", "A": node(1, node(2, None)), "B": node(3, node(4, None))}
    ]


def test_registered_names_follow_the_definition(go_verify):
    """register() names a definition, not a bare name: a.Point and b.Point
    are both registered, and each value goes in under its own type's name."""
    a_point = Schema("Point", X=GOB_INT)
    b_point = Schema("Point", Name=GOB_STRING)
    box = Schema("Box", V=GOB_INTERFACE)
    buf = io.BytesIO()
    enc = Encoder(buf)
    enc.register("a.Point", a_point)
    enc.register("b.Point", b_point)
    enc.encode({"V": GobStruct("Point", Schema("Point", X=GOB_INT), X=7)}, schema=box)
    enc.encode({"V": GobStruct("Point", b_point, Name="seven")}, schema=box)
    data, spec = buf.getvalue(), load_testdata("samename_iface")[1]
    result = go_verify("samename_iface", data)
    assert result["ok"] is True, result.get("error")
    assert result["value"] == spec["values"]


def test_registered_name_needs_the_same_definition():
    """A struct of another shape that shares the bare name does not take the
    registered name: it goes in under its own bare name."""
    enc_buf = io.BytesIO()
    enc = Encoder(enc_buf)
    enc.register("main.Point", Schema("Point", X=GOB_INT, Y=GOB_INT))
    box = Schema("Box", V=GOB_INTERFACE)
    enc.encode({"V": GobStruct("Point", Schema("Point", Count=GOB_INT), Count=1)}, schema=box)
    enc.encode({"V": GobStruct("Point", Schema("Point", X=GOB_INT, Y=GOB_INT), X=1)}, schema=box)
    names = [b.V.go_name for b in _decode_all(enc_buf.getvalue())]
    assert names == ["Point", "main.Point"]


# ---------------------------------------------------------------------------
# The encoder does not keep schema objects alive
# ---------------------------------------------------------------------------


def test_schema_objects_can_be_collected():
    """A helper that builds a new Schema per call costs the encoder nothing
    per call: it keeps one representative per definition, and only weak
    references to the other schema objects it has seen, recursive ones too."""
    import gc
    import weakref

    from pygob.wire import FIRST_USER_ID

    enc = Encoder(io.BytesIO())
    # The first schema of each definition is its representative, kept.
    enc.encode({"X": 0}, schema=Schema("Point", X=GOB_INT))
    enc.encode(GobStruct("Node", _node_schema(), V=0, Next=None))
    box = Schema("Box", V=GOB_INTERFACE)
    refs = []
    for i in range(500):
        point = Schema("Point", X=GOB_INT)
        node = _node_schema()
        enc.encode({"X": i}, schema=point)
        enc.encode({"V": GobStruct("Point", point, X=i)}, schema=box)
        enc.encode(GobStruct("Node", node, V=i, Next=None))
        refs += [weakref.ref(point), weakref.ref(node)]
    del point, node
    gc.collect()
    assert all(ref() is None for ref in refs)
    assert len(enc._representatives) == 3   # Point, Node and Box
    # Equal schemas built later still get the same type IDs.
    assert enc._registered_id(Schema("Point", X=GOB_INT)) == FIRST_USER_ID
    assert enc._registered_id(_node_schema()) == FIRST_USER_ID + 1
