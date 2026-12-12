"""Collections that contain themselves, with no struct in between.

Go's ``type S []S``, ``type M map[string]M`` and ``type A [2][]A``. A
collection descriptor takes its element as a callable to refer to itself
(``S = SliceOf(lambda: S)``); the decoder builds such descriptors for the
stream's cyclic types, and the encoder gives a collection its type ID when its
own element leads back to it, as Go does. The fixture's sidecar holds what
encoding/gob decodes, rendered by the ``tree`` that ``tests/go_verify`` shares.
"""

from __future__ import annotations

import io

import pytest

import pygob
from pygob import (
    GOB_INT,
    GOB_STRING,
    ArrayOf,
    Decoder,
    Encoder,
    EndOfStreamError,
    GobDecodeError,
    GobStruct,
    MapOf,
    Schema,
    SliceOf,
)
from pygob.codec import encode_int, encode_uint
from pygob.wire import FIRST_USER_ID
from tests.conftest import load_testdata, tree


def _decode_all(data: bytes) -> list:
    dec = Decoder(io.BytesIO(data))
    values = []
    while True:
        try:
            values.append(dec.decode())
        except EndOfStreamError:
            return values


def _descriptors():
    """Go's S, M and A, built by hand with the lazy element form."""
    s = SliceOf(lambda: s)
    m = MapOf(GOB_STRING, lambda: m)
    a = ArrayOf(lambda: SliceOf(a), 2)
    return s, m, a


# The fixture's values: Cycles{S, M, A}, then an S, an M and an A at the top level.
S_VALUE = [[], [[]]]
M_VALUE = {"a": {"b": {}}}
A_VALUE = [[[[], []]], []]


def _encode_stream(cycles, s, m, a) -> bytes:
    """Encode the fixture's four values with the descriptors given."""
    buf = io.BytesIO()
    enc = Encoder(buf)
    enc.encode({"S": S_VALUE, "M": M_VALUE, "A": A_VALUE}, schema=cycles)
    enc.encode(S_VALUE, elem_type=s)
    enc.encode(M_VALUE, key_type=GOB_STRING, elem_type=m)
    enc.encode(A_VALUE, array_length=2, elem_type=a.elem_type)
    return buf.getvalue()


# ---------------------------------------------------------------------------
# Decoding Go's stream
# ---------------------------------------------------------------------------


def test_decode_matches_go():
    data, spec = load_testdata("recursive_collections")
    values = _decode_all(data)
    assert [tree(v) for v in values] == spec["values"]
    cycles = values[0]
    assert cycles.S == S_VALUE and cycles.M == M_VALUE and cycles.A == A_VALUE


def test_decoded_descriptors_contain_themselves():
    data, _ = load_testdata("recursive_collections")
    fields = _decode_all(data)[0].gob_schema.fields
    s, m, a = fields["S"], fields["M"], fields["A"]
    assert isinstance(s, SliceOf) and s.elem_type is s
    assert isinstance(m, MapOf) and m.key_type == GOB_STRING and m.val_type is m
    assert isinstance(a, ArrayOf) and a.length == 2
    assert isinstance(a.elem_type, SliceOf) and a.elem_type.elem_type is a
    # They equal the hand-built descriptors.
    assert (s, m, a) == _descriptors()


# ---------------------------------------------------------------------------
# Encoding, and Go reading it back
# ---------------------------------------------------------------------------


def test_reencode_decoded_values(go_verify):
    """The decoded struct re-encodes as it is; the top-level values need their
    types, which the decoded struct's schema supplies."""
    data, spec = load_testdata("recursive_collections")
    cycles, *_ = _decode_all(data)
    fields = cycles.gob_schema.fields
    again = _encode_stream(cycles.gob_schema, fields["S"], fields["M"], fields["A"])
    assert [tree(v) for v in _decode_all(again)] == spec["values"]

    result = go_verify("recursive_collections_stream", again)
    assert result["ok"] is True, result.get("error")
    assert result["value"] == spec["values"]


def test_encode_hand_built_descriptors(go_verify):
    data, spec = load_testdata("recursive_collections")
    s, m, a = _descriptors()
    cycles = Schema("Cycles", S=s, M=m, A=a)
    built = _encode_stream(cycles, s, m, a)
    assert [tree(v) for v in _decode_all(built)] == spec["values"]

    result = go_verify("recursive_collections_stream", built)
    assert result["ok"] is True, result.get("error")
    assert result["value"] == spec["values"]

    # The decoded schema and the hand-built one encode to the same bytes.
    decoded = _decode_all(data)[0]
    fields = decoded.gob_schema.fields
    assert _encode_stream(decoded.gob_schema, fields["S"], fields["M"], fields["A"]) == built


def test_rec_from_go_reencodes():
    """The older fixture's Rec{Nest S}, decoded and re-encoded."""
    data, _ = load_testdata("recursive_types")
    rec = _decode_all(data)[2]
    assert pygob.decode(pygob.encode(rec)) == rec


# ---------------------------------------------------------------------------
# Type IDs
# ---------------------------------------------------------------------------


def _definitions(data: bytes) -> dict[int, object]:
    dec = Decoder(io.BytesIO(data))
    defs = {}
    while True:
        msg_id, payload = dec._read_message()
        if msg_id >= 0:
            return defs
        dec._process_type_definition(-msg_id, payload)
        defs[-msg_id] = dec._type_registry[-msg_id]


def test_slice_of_itself_names_its_own_id():
    s, _, _ = _descriptors()
    defs = _definitions(pygob.encode({"S": [[]]}, schema=Schema("T", S=s)))
    struct_id, slice_id = FIRST_USER_ID, FIRST_USER_ID + 1
    assert defs[struct_id].struct_t.fields[0].id == slice_id
    assert defs[slice_id].slice_t.elem == slice_id


def test_array_of_slices_of_itself():
    """A = [2][]A: A gets its ID when the walk comes back to it, and []A the next."""
    _, _, a = _descriptors()
    defs = _definitions(pygob.encode({"A": [[], []]}, schema=Schema("T", A=a)))
    array_id, slice_id = FIRST_USER_ID + 1, FIRST_USER_ID + 2
    assert defs[array_id].array_t.elem == slice_id and defs[array_id].array_t.len == 2
    assert defs[slice_id].slice_t.elem == array_id


def test_cyclic_descriptor_is_defined_once():
    s, _, _ = _descriptors()
    buf = io.BytesIO()
    enc = Encoder(buf)
    enc.encode([[]], elem_type=s)
    size = len(buf.getvalue())
    enc.encode([[], [[]]], elem_type=s)
    # The second value sends no definitions: just its own message.
    assert _definitions(buf.getvalue()[size:]) == {}


def test_acyclic_ids_unchanged():
    """Acyclic collections are still identified by structure, element first."""
    buf = io.BytesIO()
    enc = Encoder(buf)
    enc.encode({"A": [[1]], "B": [[2]]}, schema=Schema("T", A=SliceOf(SliceOf(GOB_INT)),
                                                     B=SliceOf(SliceOf(GOB_INT))))
    defs = _definitions(buf.getvalue())
    assert sorted(defs) == [FIRST_USER_ID, FIRST_USER_ID + 1, FIRST_USER_ID + 2]
    assert defs[FIRST_USER_ID + 1].slice_t.elem == GOB_INT
    assert defs[FIRST_USER_ID + 2].slice_t.elem == FIRST_USER_ID + 1


# ---------------------------------------------------------------------------
# The descriptors themselves
# ---------------------------------------------------------------------------


class TestLazyDescriptors:
    def test_equal_however_built(self):
        s1, m1, a1 = _descriptors()
        s2, m2, a2 = _descriptors()
        t = SliceOf(lambda: SliceOf(t))  # [][]T: the same type as S
        assert s1 == s2 == t and m1 == m2 and a1 == a2
        assert hash(s1) == hash(s2) == hash(t)
        assert hash(m1) == hash(m2) and hash(a1) == hash(a2)
        assert len({s1, s2, t}) == 1

    def test_unequal(self):
        s, m, a = _descriptors()
        assert s != SliceOf(GOB_INT)
        assert s != SliceOf(SliceOf(GOB_INT))
        n = MapOf(GOB_STRING, lambda: SliceOf(n))  # map[string][]N
        assert m != n
        b = ArrayOf(lambda: SliceOf(b), 3)
        assert a != b
        assert s != m and s != a

    def test_repr_does_not_recurse(self):
        s, m, a = _descriptors()
        assert repr(s) == "SliceOf(...)"
        assert repr(m) == "MapOf(6, ...)"
        assert repr(a) == "ArrayOf(SliceOf(...), 2)"
        assert repr(Schema("Cycles", S=s)) == "Schema('Cycles', S=SliceOf(...))"

    def test_callable_is_called_once(self):
        calls = []

        def elem():
            calls.append(1)
            return GOB_INT

        desc = SliceOf(elem)
        assert calls == []
        assert desc.elem_type == GOB_INT and desc.elem_type == GOB_INT
        assert calls == [1]

    def test_attributes_can_be_set(self):
        desc = MapOf(GOB_STRING, GOB_INT)
        desc.val_type = lambda: desc
        assert desc.val_type is desc
        arr = ArrayOf(GOB_INT, 2)
        arr.elem_type = GOB_STRING
        assert arr == ArrayOf(GOB_STRING, 2)

    def test_class_is_rejected(self):
        with pytest.raises(TypeError, match="got the class int"):
            SliceOf(int)  # type: ignore[arg-type]

    def test_callable_must_return_a_descriptor(self):
        desc = SliceOf(lambda: (lambda: GOB_INT))  # type: ignore[arg-type,return-value]
        with pytest.raises(TypeError, match="must return a field type descriptor"):
            _ = desc.elem_type

    def test_struct_holding_lazy_collection_round_trips(self):
        s, _, _ = _descriptors()
        schema = Schema("T", S=s, N=GOB_INT)
        value = GobStruct("T", schema, S=[[], [[], []]], N=3)
        assert pygob.decode(pygob.encode(value)) == value


# ---------------------------------------------------------------------------
# A descriptor the decoder cannot build
# ---------------------------------------------------------------------------


def _undefined_field_stream() -> bytes:
    """A struct T whose field F has type 70, which the stream never defines,
    and a value of T that leaves F out."""
    enc = Encoder(io.BytesIO())
    struct_id = FIRST_USER_ID
    definition = encode_int(-struct_id) + enc._encode_struct_wire_type("T", [("F", 70)], struct_id)
    value = encode_int(struct_id) + b"\x00"
    return b"".join(encode_uint(len(m)) + m for m in (definition, value))


def test_undefined_field_type_is_a_decode_error():
    """Go rejects a value whose type refers to a type it never received."""
    dec = Decoder(io.BytesIO(_undefined_field_stream()))
    with pytest.raises(GobDecodeError, match="type id 70 cannot be described: the stream has not defined it"):
        dec.decode()
    assert dec._descriptors == {}  # nothing half-built stays cached
