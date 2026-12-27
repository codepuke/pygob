"""Which struct fields the encoder leaves out, as Go's does.

Go omits a struct field holding its type's zero value, and decides what zero
means per kind: a slice is left out when it is nil or empty (``Len() == 0``),
a map only when it is nil (an empty map is sent with a count of 0, because
the receiver might want to write to it), and an array or a struct only when
it is a nil pointer. pygob's ``None`` is the nil pointer or nil map.

The ``struct_empty_collections`` fixture is Go's ``Maps{E: map[string]int{},
S: []int{}, X: 1}``; its sidecar says which fields Go reads back as nil.
"""

from __future__ import annotations

import io

from pygob import (
    GOB_INT,
    GOB_STRING,
    ArrayOf,
    Decoder,
    Encoder,
    MapOf,
    Schema,
    SliceOf,
)
from tests.conftest import load_testdata

MAPS = Schema(
    "Maps",
    E=MapOf(GOB_STRING, GOB_INT),
    N=MapOf(GOB_STRING, GOB_INT),
    S=SliceOf(GOB_INT),
    T=SliceOf(GOB_INT),
    X=GOB_INT,
)


def _payload(value, schema) -> bytes:
    """The body of *value*'s value message, after its type ID."""
    buf = io.BytesIO()
    Encoder(buf).encode(value, schema=schema)
    dec = Decoder(io.BytesIO(buf.getvalue()))
    while True:
        msg_id, payload = dec._read_message()
        if msg_id > 0:
            return payload


def test_decode_go_stream():
    """An absent map decodes to an empty map, as an absent slice decodes to an
    empty list: a nil Go map comes back as {}."""
    data, spec = load_testdata("struct_empty_collections")
    value = Decoder(io.BytesIO(data)).decode()
    assert value == {"E": {}, "N": {}, "S": [], "T": [], "X": 1}
    assert spec["value"] == {"E_nil": False, "N_nil": True, "S_nil": True, "T_nil": True, "X": 1}


def test_reencode_go_stream(go_verify):
    """Go reads the re-encoded maps as non-nil (an absent map decoded to {},
    which is sent) and the slices as nil, as Go itself would write them."""
    data, _ = load_testdata("struct_empty_collections")
    value = Decoder(io.BytesIO(data)).decode()
    buf = io.BytesIO()
    Encoder(buf).encode(value)
    result = go_verify("struct_empty_collections", buf.getvalue())
    assert result["ok"] is True, result.get("error")
    assert result["value"] == {"E_nil": False, "N_nil": False, "S_nil": True, "T_nil": True, "X": 1}


def test_encode_as_go_does(go_verify):
    """None is a nil map; an empty map is sent; an empty list or tuple is
    left out, as Go leaves out an empty slice."""
    buf = io.BytesIO()
    Encoder(buf).encode({"E": {}, "N": None, "S": [], "T": (), "X": 1}, schema=MAPS)
    result = go_verify("struct_empty_collections", buf.getvalue())
    assert result["ok"] is True, result.get("error")
    _, spec = load_testdata("struct_empty_collections")
    assert result["value"] == spec["value"]


def test_empty_slices_are_not_sent():
    holder = Schema("Holder", S=SliceOf(GOB_INT), B=SliceOf(GOB_STRING))
    assert _payload({"S": [], "B": ()}, holder) == b"\x00"
    assert _payload({"S": [1]}, holder) == b"\x01\x01\x02\x00"


def test_empty_map_is_sent():
    holder = Schema("Holder", M=MapOf(GOB_STRING, GOB_INT))
    assert _payload({"M": {}}, holder) == b"\x01\x00\x00"
    assert _payload({"M": None}, holder) == b"\x00"
    assert _payload({}, holder) == b"\x00"


def test_arrays_and_structs_are_sent_unless_none():
    """Go sends an array or a struct field whatever it holds; only a nil
    pointer to one is left out."""
    holder = Schema("Holder", A=ArrayOf(GOB_INT, 0), P=Schema("P", X=GOB_INT))
    assert _payload({"A": [], "P": {}}, holder) == b"\x01\x00\x01\x00\x00"
    assert _payload({"A": None, "P": None}, holder) == b"\x00"
