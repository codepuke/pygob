"""Tests for error handling and edge cases (Task 6.3).

Covers:
  - Truncated streams → GobDecodeError; a clean end → EndOfStreamError
  - Unknown type IDs → GobDecodeError
  - Corrupt type IDs, definitions, deltas, counts and lengths → GobDecodeError
  - Hostile nesting depth → GobDecodeError, never RecursionError
  - Type mismatch on encode → GobEncodeError
  - Missing required registrations → GobEncodeError
"""

from __future__ import annotations

import io
import math

import pytest

import pygob
from pygob.codec import decode_uint, encode_int, encode_string, encode_uint
from pygob.decoder import Decoder
from pygob.encoder import Encoder
from pygob.exceptions import EndOfStreamError, GobDecodeError, GobEncodeError
from pygob.types import GobEncoded, GobStruct, Schema
from pygob.wire import BOOL, BYTES, COMPLEX, FLOAT, INT, INTERFACE, STRING, UINT
from tests.conftest import load_testdata


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_value_message(type_id: int, payload: bytes) -> bytes:
    """Craft a minimal framed value message with the given type_id and payload."""
    msg = encode_int(type_id) + payload
    return encode_uint(len(msg)) + msg


def _make_type_def_message(type_id: int, wire_bytes: bytes) -> bytes:
    """Craft a minimal framed type-definition message."""
    msg = encode_int(-type_id) + wire_bytes
    return encode_uint(len(msg)) + msg


# ---------------------------------------------------------------------------
# Truncated streams → GobDecodeError
# ---------------------------------------------------------------------------


def test_truncated_empty_stream_raises():
    """Decoding an empty stream raises GobDecodeError on byte-count read."""
    dec = Decoder(io.BytesIO(b""))
    with pytest.raises(GobDecodeError):
        dec.decode()


def test_truncated_byte_count_partial():
    """A stream truncated in the middle of the byte-count field raises GobDecodeError."""
    # Header byte 0xfe means "read 2 more bytes for the length", but we only give 1.
    data = b"\xfe\x0a"  # claims 2-byte count but only 1 byte follows
    dec = Decoder(io.BytesIO(data))
    with pytest.raises(GobDecodeError):
        dec.decode()


def test_truncated_message_body_raises():
    """A stream whose byte-count exceeds available bytes raises GobDecodeError."""
    # Byte count = 10, but only 4 bytes of body follow
    data = encode_uint(10) + b"\x01\x02\x03\x04"
    dec = Decoder(io.BytesIO(data))
    with pytest.raises(GobDecodeError):
        dec.decode()


def test_truncated_uint_multi_byte_raises():
    """decode_uint on a truncated multi-byte integer raises GobDecodeError."""
    # 0xfe = need 2 bytes, but only 1 follows
    with pytest.raises(GobDecodeError, match="truncated|too short"):
        decode_uint(b"\xfe\x00")  # need 2 bytes after header, only 1


def test_truncated_uint_empty_raises():
    """decode_uint on an empty buffer raises GobDecodeError."""
    with pytest.raises(GobDecodeError, match="empty|end of stream"):
        decode_uint(b"")


def test_truncated_string_in_message():
    """A string field whose length exceeds available data raises GobDecodeError."""
    # Build a scalar string message that claims 100 bytes but provides fewer.
    # Singleton wrapper: 0x00 + uint(100) + <only 5 bytes>
    payload = b"\x00" + encode_uint(100) + b"hello"
    data = _make_value_message(STRING, payload)
    dec = Decoder(io.BytesIO(data))
    with pytest.raises(GobDecodeError):
        dec.decode()


def test_truncated_bytes_in_message():
    """A bytes field whose length exceeds available data raises GobDecodeError."""
    payload = b"\x00" + encode_uint(50) + b"hi"
    data = _make_value_message(BYTES, payload)
    dec = Decoder(io.BytesIO(data))
    with pytest.raises(GobDecodeError):
        dec.decode()


def test_truncated_scalar_missing_singleton_marker():
    """A scalar payload missing the 0x00 marker raises GobDecodeError."""
    # An int payload that skips the singleton 0x00 wrapper
    payload = encode_int(42)  # no 0x00 prefix
    data = _make_value_message(INT, payload)
    dec = Decoder(io.BytesIO(data))
    with pytest.raises(GobDecodeError, match="singleton marker"):
        dec.decode()


def test_truncated_collection_missing_singleton_marker():
    """A collection payload missing the 0x00 marker raises GobDecodeError."""
    # We need a registered slice type. We can't easily craft one without
    # registering the type. Instead, verify the error path via a known
    # encoder output with the marker byte stripped.
    from pygob.wire import FIRST_USER_ID

    buf = io.BytesIO()
    enc = Encoder(buf)
    enc.encode([1, 2, 3], elem_type=INT)
    encoded = buf.getvalue()

    # The last framed message is the value message. Identify it and corrupt
    # the singleton 0x00 byte (first byte of the value payload after type_id).
    # We do this by finding the last message and flipping its marker.
    # Simpler: build the stream up to the value message, then corrupt it.

    # Re-encode to find offsets: type-def message + value message.
    buf2 = io.BytesIO()
    enc2 = Encoder(buf2)
    enc2.encode([1, 2, 3], elem_type=INT)
    all_bytes = bytearray(buf2.getvalue())

    # The value message is the last framed chunk. Find the start of the last
    # message by decoding byte counts from the beginning.
    pos = 0
    message_starts = []
    view = bytes(all_bytes)
    while pos < len(view):
        count, n = decode_uint(view[pos:])
        message_starts.append(pos)
        pos += n + count

    # Corrupt the singleton marker in the last message payload.
    last_msg_start = message_starts[-1]
    count, n = decode_uint(view[last_msg_start:])
    # Last message layout: uint(count) | int(type_id) ... | 0x00 | payload
    # The 0x00 is after the type_id int. Flip it to 0x01.
    msg_body_start = last_msg_start + n
    msg_body = bytearray(view[msg_body_start: msg_body_start + count])
    # Decode the type_id int to find where the 0x00 marker is
    _, tid_bytes = decode_uint(bytes(msg_body))  # rough: type_id is encoded as int
    marker_offset = tid_bytes
    msg_body[marker_offset] = 0x01  # corrupt the singleton marker
    corrupted = view[:msg_body_start] + bytes(msg_body) + view[msg_body_start + count:]
    dec = Decoder(io.BytesIO(corrupted))
    with pytest.raises(GobDecodeError, match="singleton marker"):
        dec.decode()


# ---------------------------------------------------------------------------
# Unknown type IDs → GobDecodeError
# ---------------------------------------------------------------------------


def test_unknown_type_id_in_value_message():
    """A value message referencing an unregistered type ID raises GobDecodeError."""
    type_id = 999  # never registered
    payload = b"\x00\x00"
    data = _make_value_message(type_id, payload)
    dec = Decoder(io.BytesIO(data))
    with pytest.raises(GobDecodeError, match="unknown type_id"):
        dec.decode()


def test_unknown_type_id_after_valid_type_def():
    """Unknown type ID is still rejected even after some valid type defs are processed."""
    from pygob.wire import FIRST_USER_ID

    # Encode a real type definition first, then a value for a different unknown type.
    buf = io.BytesIO()
    enc = Encoder(buf)
    schema = Schema("Point", X=INT, Y=INT)
    enc._emit_type_definition(schema)  # registers FIRST_USER_ID
    type_def_bytes = buf.getvalue()

    # Now append a value message for type_id=999 (not registered)
    val_msg = _make_value_message(999, b"\x00\x00")
    dec = Decoder(io.BytesIO(type_def_bytes + val_msg))
    with pytest.raises(GobDecodeError, match="unknown type_id"):
        dec.decode()


def test_unknown_field_type_id_in_struct():
    """A struct field referencing an unregistered type ID raises GobDecodeError."""
    # Encode a struct with a field that points to an unregistered nested type.
    # We craft a struct wire type whose field has type_id=888, then try to decode it.
    from pygob.codec import encode_string
    from pygob.wire import FIRST_USER_ID

    enc_buf = io.BytesIO()
    enc = Encoder(enc_buf)

    # Register a struct with a field typed as 888 (unknown).
    # We can't do this via normal Schema, so use _encode_struct_wire_type_fields directly
    # by crafting raw wire bytes. Instead, we verify via a simpler approach:
    # Decode a GobStruct with a field that claims to be type 888.

    # Build a StructWireType manually for "Bad" struct with field "X" of type 888.
    from pygob.codec import encode_int as ei
    from pygob.codec import encode_uint as eu
    from pygob.codec import encode_string as es

    def encode_struct_wire_type_raw(name: str, type_id: int, fields: list[tuple[str, int]]) -> bytes:
        """Return raw wireType bytes for a struct (StructT at WireType field 2)."""
        # CommonType: delta=1 (Name), delta=1 (Id)
        common = eu(1) + es(name) + eu(1) + ei(type_id) + eu(0)
        # Fields slice: count + each FieldType {Name, Id}
        fields_enc = eu(len(fields))
        for fname, fid in fields:
            fields_enc += eu(1) + es(fname) + eu(1) + ei(fid) + eu(0)
        # StructWireType: delta=1 (CommonType), delta=1 (Fields), terminator
        struct_wt = eu(1) + common + eu(1) + fields_enc + eu(0)
        # WireType outer: delta=3 (field 2 = StructT), StructWireType, terminator
        return eu(3) + struct_wt + eu(0)

    bad_type_id = FIRST_USER_ID
    wire_bytes = encode_struct_wire_type_raw("Bad", bad_type_id, [("X", 888)])
    type_def_msg = _make_type_def_message(bad_type_id, wire_bytes)

    # Value message: struct with field X (delta=1) having some bytes, then terminator.
    # We just need it to hit the _decode_field_from_reader path for type 888.
    struct_payload = eu(1) + eu(0) + eu(0)  # delta=1, a uint value (0), terminator
    val_msg = _make_value_message(bad_type_id, struct_payload)

    dec = Decoder(io.BytesIO(type_def_msg + val_msg))
    with pytest.raises(GobDecodeError, match="unknown"):
        dec.decode()


# ---------------------------------------------------------------------------
# Type mismatch on encode → GobEncodeError
# ---------------------------------------------------------------------------


def test_type_mismatch_int_field_string():
    """Encoding a string for an int field raises GobEncodeError."""
    schema = Schema("T", X=INT)
    buf = io.BytesIO()
    enc = Encoder(buf)
    with pytest.raises(GobEncodeError, match="int"):
        enc.encode({"X": "not-an-int"}, schema=schema)


def test_type_mismatch_int_field_float():
    """Encoding a float for an int field raises GobEncodeError."""
    schema = Schema("T", X=INT)
    buf = io.BytesIO()
    enc = Encoder(buf)
    with pytest.raises(GobEncodeError, match="int"):
        enc.encode({"X": 3.14}, schema=schema)


def test_type_mismatch_uint_field_string():
    """Encoding a string for a uint field raises GobEncodeError."""
    schema = Schema("T", X=UINT)
    buf = io.BytesIO()
    enc = Encoder(buf)
    with pytest.raises(GobEncodeError, match="uint"):
        enc.encode({"X": "bad"}, schema=schema)


def test_type_mismatch_uint_field_negative():
    """Encoding a negative int for a uint field raises GobEncodeError."""
    schema = Schema("T", X=UINT)
    buf = io.BytesIO()
    enc = Encoder(buf)
    with pytest.raises(GobEncodeError, match=r"T.X: Go uint \(uint64\) holds 0 to"):
        enc.encode({"X": -1}, schema=schema)


def test_type_mismatch_float_field_string():
    """Encoding a string for a float field raises GobEncodeError."""
    schema = Schema("T", V=FLOAT)
    buf = io.BytesIO()
    enc = Encoder(buf)
    with pytest.raises(GobEncodeError, match="float"):
        enc.encode({"V": "not-a-float"}, schema=schema)


def test_type_mismatch_string_field_int():
    """Encoding an int for a string field raises GobEncodeError."""
    schema = Schema("T", Name=STRING)
    buf = io.BytesIO()
    enc = Encoder(buf)
    with pytest.raises(GobEncodeError, match="str"):
        enc.encode({"Name": 42}, schema=schema)


def test_type_mismatch_bytes_field_string():
    """Encoding a str for a bytes field raises GobEncodeError."""
    schema = Schema("T", Data=BYTES)
    buf = io.BytesIO()
    enc = Encoder(buf)
    with pytest.raises(GobEncodeError, match="bytes"):
        enc.encode({"Data": "not-bytes"}, schema=schema)


def test_type_mismatch_bool_field_string():
    """Encoding a string for a bool field raises GobEncodeError."""
    schema = Schema("T", Flag=BOOL)
    buf = io.BytesIO()
    enc = Encoder(buf)
    with pytest.raises(GobEncodeError, match="bool"):
        enc.encode({"Flag": "yes"}, schema=schema)


def test_type_mismatch_complex_field_string():
    """Encoding a string for a complex field raises GobEncodeError."""
    schema = Schema("T", Z=COMPLEX)
    buf = io.BytesIO()
    enc = Encoder(buf)
    with pytest.raises(GobEncodeError, match="complex"):
        enc.encode({"Z": "1+2j"}, schema=schema)


def test_type_mismatch_nested_struct_field_scalar():
    """Encoding a scalar for a nested struct field raises GobEncodeError."""
    inner_schema = Schema("Inner", V=INT)
    outer_schema = Schema("Outer", Child=inner_schema)
    buf = io.BytesIO()
    enc = Encoder(buf)
    with pytest.raises(GobEncodeError, match="Outer.Child: Go struct 'Inner' takes a dict"):
        enc.encode({"Child": 42}, schema=outer_schema)


def test_type_mismatch_nested_struct_field_string():
    """Encoding a string for a nested struct field raises GobEncodeError."""
    inner_schema = Schema("Inner", V=INT)
    outer_schema = Schema("Outer", Child=inner_schema)
    buf = io.BytesIO()
    enc = Encoder(buf)
    with pytest.raises(GobEncodeError, match="Outer.Child: Go struct 'Inner' takes a dict"):
        enc.encode({"Child": "not-a-struct"}, schema=outer_schema)


# ---------------------------------------------------------------------------
# Missing required registrations → GobEncodeError
# ---------------------------------------------------------------------------


def test_encode_unsupported_type_raises():
    """Encoding an unsupported Python type (e.g. set) raises GobEncodeError."""
    buf = io.BytesIO()
    enc = Encoder(buf)
    with pytest.raises(GobEncodeError, match="unsupported type"):
        enc.encode({1, 2, 3})


def test_encode_schema_requires_dict_or_gobstruct():
    """Encoding with a schema and a non-dict/GobStruct value raises GobEncodeError."""
    schema = Schema("Point", X=INT, Y=INT)
    buf = io.BytesIO()
    enc = Encoder(buf)
    with pytest.raises(GobEncodeError, match="dict"):
        enc.encode("not-a-dict", schema=schema)


def test_encode_empty_list_without_elem_type_raises():
    """Encoding an empty list without elem_type raises GobEncodeError."""
    buf = io.BytesIO()
    enc = Encoder(buf)
    with pytest.raises(GobEncodeError, match="elem_type"):
        enc.encode([])


def test_encode_empty_dict_without_types_raises():
    """Encoding an empty dict without key_type/elem_type raises GobEncodeError."""
    buf = io.BytesIO()
    enc = Encoder(buf)
    with pytest.raises(GobEncodeError, match="key_type"):
        enc.encode({})


def test_encode_gob_encoded_without_registered_codec_raises():
    """Encoding a GobEncoded-typed value without a registered codec raises GobEncodeError."""
    buf = io.BytesIO()
    enc = Encoder(buf)
    with pytest.raises(GobEncodeError, match="no encoder registered"):
        enc.encode_gob_encoded("raw python value", type_name="time.Time")


def test_encode_interface_field_unnamed_struct_raises():
    """A struct with no name at all (Go sends one for a struct first reached as
    a map key or array element) cannot name its type in an interface."""
    from pygob.types import GobStruct

    container = Schema("Container", Item=INTERFACE)
    unnamed = GobStruct("", Schema("", V=INT), V=1)
    with pytest.raises(GobEncodeError, match="no type name"):
        pygob.encode({"Item": unnamed}, schema=container)


# ---------------------------------------------------------------------------
# Validate that valid types still work (non-regression)
# ---------------------------------------------------------------------------


def test_int_field_refuses_bool():
    """A bool is not taken for an int field, though Python's bool is an int:
    the decoder never produces one there, so it is almost always a mistake."""
    schema = Schema("T", X=INT)
    buf = io.BytesIO()
    enc = Encoder(buf)
    for flag in (True, False):
        with pytest.raises(GobEncodeError, match=r"T.X: Go int \(int64\) takes a Python int, got 'bool'"):
            enc.encode({"X": flag}, schema=schema)


def test_valid_float_field_with_int():
    """An int value is accepted for a float field (widening coercion)."""
    schema = Schema("T", V=FLOAT)
    buf = io.BytesIO()
    enc = Encoder(buf)
    enc.encode({"V": 3}, schema=schema)
    result = Decoder(io.BytesIO(buf.getvalue())).decode()
    assert result["V"] == 3.0


def test_valid_complex_field_with_int():
    """An int value is accepted for a complex field."""
    schema = Schema("T", Z=COMPLEX)
    buf = io.BytesIO()
    enc = Encoder(buf)
    enc.encode({"Z": 2}, schema=schema)
    result = Decoder(io.BytesIO(buf.getvalue())).decode()
    assert result["Z"] == 2 + 0j


def test_valid_bytes_field_with_bytearray():
    """A bytearray value is accepted for a bytes field."""
    schema = Schema("T", Data=BYTES)
    buf = io.BytesIO()
    enc = Encoder(buf)
    enc.encode({"Data": bytearray(b"hello")}, schema=schema)
    result = Decoder(io.BytesIO(buf.getvalue())).decode()
    assert result["Data"] == b"hello"


# ---------------------------------------------------------------------------
# Encoder gaps: interface payloads, SemanticType, array_length mismatch
# ---------------------------------------------------------------------------


def test_encode_struct_payload_interface_field_is_self_contained():
    """An interface field's payload holds no type definition and an exact byte count.

    The concrete type's definition goes to the stream as a message of its own,
    ahead of the value message, so the field is just name, type id, count, value.
    """
    from pygob.codec import encode_int, encode_string, encode_uint
    from pygob.types import GobStruct
    from pygob.wire import INTERFACE

    point_schema = Schema("Point", X=INT, Y=INT)
    container_schema = Schema("Container", Value=INTERFACE)
    point = GobStruct("Point", point_schema, X=1, Y=2)

    buf = io.BytesIO()
    enc = Encoder(buf)
    enc.register("main.Point", point_schema)
    payload = enc._encode_struct_payload({"Value": point}, container_schema)

    point_id = enc._registered_id(point_schema)
    point_body = enc._encode_struct_payload(point, point_schema)
    assert payload == (
        encode_uint(1)
        + encode_string("main.Point")
        + encode_int(point_id)
        + encode_uint(len(point_body))
        + point_body
        + encode_uint(0)
    )
    # The Point definition was written to the stream, ahead of any value.
    dec = Decoder(io.BytesIO(buf.getvalue()))
    msg_id, _ = dec._read_message()
    assert msg_id == -point_id


def test_encode_list_array_length_mismatch_raises():
    """encode(list, array_length=N) raises GobEncodeError when len(list) != N."""
    buf = io.BytesIO()
    enc = Encoder(buf)
    with pytest.raises(GobEncodeError, match="array_length"):
        enc.encode([1, 2], array_length=3)  # 2 elements but declared length 3


def test_encode_list_array_length_exact_does_not_raise():
    """encode(list, array_length=N) succeeds when len(list) == N."""
    buf = io.BytesIO()
    enc = Encoder(buf)
    enc.encode([1, 2, 3], array_length=3)  # exactly 3 elements, matches array_length


# ---------------------------------------------------------------------------
# Decoder gaps: struct field index out of range
# ---------------------------------------------------------------------------


def test_decode_struct_field_index_out_of_range():
    """A struct payload with a delta that pushes field_num beyond the struct's
    field count raises GobDecodeError."""
    from pygob.codec import encode_int as ei, encode_uint as eu

    buf = io.BytesIO()
    enc = Encoder(buf)
    schema = Schema("Point", X=INT, Y=INT)  # 2 fields: index 0 and 1
    type_id = enc._emit_type_definition(schema)
    type_def_bytes = buf.getvalue()

    # delta=5 → field_num = -1 + 5 = 4, which is >= 2 (out of range)
    struct_payload = eu(5) + ei(99) + eu(0)  # delta=5, a dummy value, terminator
    val_msg = _make_value_message(type_id, struct_payload)

    dec = Decoder(io.BytesIO(type_def_bytes + val_msg))
    with pytest.raises(GobDecodeError, match="out of range"):
        dec.decode()


# ---------------------------------------------------------------------------
# Raw wire builders for corrupt streams
# ---------------------------------------------------------------------------
# Each test below crafts the exact bytes it needs; encoding/gob never writes
# them, so they cannot come from the Go fixture generator.

_S = 64  # first type id a stream may define (Go's firstUserId)


def _msg(body: bytes) -> bytes:
    """Frame *body* as one message: its byte count, then the body."""
    return encode_uint(len(body)) + body


def _common(name: str, type_id: int) -> bytes:
    """A CommonType {Name, Id}."""
    out = b""
    if name:
        out += encode_uint(1) + encode_string(name)
        return out + encode_uint(1) + encode_int(type_id) + encode_uint(0)
    return encode_uint(2) + encode_int(type_id) + encode_uint(0)


def _wire_struct(name: str, type_id: int, fields: list[tuple[str, int]]) -> bytes:
    """A wireType holding a StructT."""
    field_bytes = encode_uint(len(fields))
    for fname, fid in fields:
        field_bytes += encode_uint(1) + encode_string(fname) + encode_uint(1) + encode_int(fid) + encode_uint(0)
    struct_t = encode_uint(1) + _common(name, type_id) + encode_uint(1) + field_bytes + encode_uint(0)
    return encode_uint(3) + struct_t + encode_uint(0)


def _wire_slice(type_id: int, elem: int) -> bytes:
    """A wireType holding a SliceT."""
    slice_t = encode_uint(1) + _common("", type_id) + encode_uint(1) + encode_int(elem) + encode_uint(0)
    return encode_uint(2) + slice_t + encode_uint(0)


def _wire_map(type_id: int, key: int, elem: int) -> bytes:
    """A wireType holding a MapT."""
    map_t = (
        encode_uint(1) + _common("", type_id)
        + encode_uint(1) + encode_int(key)
        + encode_uint(1) + encode_int(elem)
        + encode_uint(0)
    )
    return encode_uint(4) + map_t + encode_uint(0)


def _wire_array(type_id: int, elem: int, length: int) -> bytes:
    """A wireType holding an ArrayT."""
    array_t = (
        encode_uint(1) + _common("", type_id)
        + encode_uint(1) + encode_int(elem)
        + encode_uint(1) + encode_int(length)
        + encode_uint(0)
    )
    return encode_uint(1) + array_t + encode_uint(0)


def _define(type_id: int, wire: bytes) -> bytes:
    """A type-definition message."""
    return _msg(encode_int(-type_id) + wire)


def _value(type_id: int, payload: bytes) -> bytes:
    """A value message."""
    return _msg(encode_int(type_id) + payload)


def _iface(name: str, type_id: int, value: bytes) -> bytes:
    """An interface value whose concrete type is already defined."""
    return encode_string(name) + encode_int(type_id) + encode_uint(len(value)) + value


def _decode_all(data: bytes, **kwargs) -> list:
    """Decode every value in *data*, stopping at the clean end of the stream."""
    dec = Decoder(io.BytesIO(data), **kwargs)
    out = []
    while True:
        try:
            out.append(dec.decode())
        except EndOfStreamError:
            return out


# ---------------------------------------------------------------------------
# Corrupt type IDs and type definitions → GobDecodeError
# ---------------------------------------------------------------------------

_POINT = _define(_S, _wire_struct("Point", _S, [("X", INT), ("Y", INT)]))


@pytest.mark.parametrize(
    "data,match",
    [
        pytest.param(_value(1 << 31, b"\x00\x00"), "out of range", id="value-id-past-int32"),
        pytest.param(_value(1 << 40, b"\x00\x00"), "out of range", id="value-id-would-wrap-to-0"),
        pytest.param(_define(1 << 31, _wire_slice(_S, INT)), "out of range", id="definition-id-past-int32"),
        pytest.param(_define(5, _wire_slice(5, INT)), "reserved", id="definition-of-builtin"),
        pytest.param(_define(63, _wire_slice(63, INT)), "reserved", id="definition-below-64"),
        pytest.param(_POINT + _POINT, "duplicate", id="definition-twice"),
        pytest.param(_define(_S, _wire_slice(_S, -3)), "out of range", id="negative-elem-id"),
        pytest.param(_define(_S, _wire_slice(_S, 0)), "out of range", id="zero-elem-id"),
        pytest.param(_define(_S, _wire_slice(_S, 1 << 31)), "out of range", id="elem-id-past-int32"),
        pytest.param(_define(_S, _wire_map(_S, STRING, -1)), "out of range", id="negative-map-elem-id"),
        pytest.param(_define(_S, _wire_struct("T", _S, [("X", -2)])), "out of range", id="negative-field-id"),
        pytest.param(_define(_S, _wire_struct("T", -7, [])), "out of range", id="negative-common-id"),
        pytest.param(_define(_S, _wire_array(_S, INT, -1)), "negative length", id="negative-array-length"),
        pytest.param(_define(_S, encode_uint(8) + encode_uint(0) + encode_uint(0)), "field index", id="wiretype-field-7"),
        pytest.param(_define(_S, encode_uint(0)), "exactly 1", id="wiretype-no-variant"),
        pytest.param(
            _define(_S, _wire_slice(_S, INT)[:-1] + encode_uint(2) + _wire_map(_S, STRING, INT)[1:]),
            "exactly 1",
            id="wiretype-two-variants",
        ),
        pytest.param(
            _define(_S, _wire_slice(_S, INT)) + b"",
            None,
            id="valid-definition-then-clean-end",
        ),
    ],
)
def test_corrupt_type_ids_and_definitions(data: bytes, match: str | None):
    """Type IDs outside int32, reserved or repeated definitions, and malformed
    wireTypes raise GobDecodeError instead of wrapping or decoding garbage."""
    dec = Decoder(io.BytesIO(data))
    if match is None:
        # A definition with no value after it: the stream ends mid-value.
        with pytest.raises(GobDecodeError) as excinfo:
            dec.decode()
        assert not isinstance(excinfo.value, EndOfStreamError)
        return
    with pytest.raises(GobDecodeError, match=match):
        dec.decode()


def test_interface_concrete_type_id_out_of_range():
    """An interface's concrete type ID is range-checked like a message's."""
    box = _define(_S, _wire_struct("Box", _S, [("V", INTERFACE)]))
    payload = encode_uint(1) + encode_string("main.Point") + encode_int(1 << 33) + encode_uint(1) + b"\x00"
    with pytest.raises(GobDecodeError, match="out of range"):
        Decoder(io.BytesIO(box + _value(_S, payload + encode_uint(0)))).decode()


# ---------------------------------------------------------------------------
# Struct field deltas → GobDecodeError, never a wrapped index
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "delta",
    [3, 2**63, 2**64 - 1, 2**64 + 1],
    ids=["one-past-end", "2^63", "2^64-1", "wider-than-64-bits"],
)
def test_struct_field_delta_out_of_range(delta: int):
    """A delta past the last field is rejected however large it is.

    In Go a uint64 delta near 2^64 converts to a negative int; Python's
    integers cannot wrap, but the bound must hold all the same.
    """
    data = _POINT + _value(_S, encode_uint(1) + encode_int(5) + encode_uint(delta) + encode_int(6) + encode_uint(0))
    with pytest.raises(GobDecodeError, match="field index .* out of range"):
        Decoder(io.BytesIO(data)).decode()


# ---------------------------------------------------------------------------
# Untrusted counts and lengths → GobDecodeError, no up-front allocation
# ---------------------------------------------------------------------------

_INTS = _define(_S, _wire_slice(_S, INT))
_STR_INT_MAP = _define(_S, _wire_map(_S, STRING, INT))
_INT_ARRAY3 = _define(_S, _wire_array(_S, INT, 3))


@pytest.mark.parametrize(
    "data,match",
    [
        pytest.param(_INTS + _value(_S, b"\x00" + encode_uint(2**62) + b"\x02\x04"), "elements announced", id="slice-count"),
        pytest.param(_INTS + _value(_S, b"\x00" + encode_uint(2**64 - 1)), "elements announced", id="slice-count-max"),
        pytest.param(_STR_INT_MAP + _value(_S, b"\x00" + encode_uint(2**40) + encode_string("a") + b"\x02"), "map entries announced", id="map-count"),
        pytest.param(_INT_ARRAY3 + _value(_S, b"\x00" + encode_uint(2**40) + b"\x02"), "its type says 3", id="array-count"),
        pytest.param(_INT_ARRAY3 + _value(_S, b"\x00" + encode_uint(2) + b"\x02\x04"), "its type says 3", id="array-short"),
        pytest.param(_value(STRING, b"\x00" + encode_uint(2**50) + b"abc"), "need", id="string-length"),
        pytest.param(_value(BYTES, b"\x00" + encode_uint(2**63) + b"abc"), "need", id="bytes-length"),
        pytest.param(encode_uint(1 << 30) + b"\x04\x00\x02", "exceeds the limit", id="message-length-1GiB"),
        pytest.param(encode_uint(2**64 - 1) + b"\x04\x00\x02", "exceeds the limit", id="message-length-max"),
        pytest.param(b"\x80" + b"\x01" * 128, "byte count 128", id="message-length-128-bytes"),
    ],
)
def test_untrusted_counts(data: bytes, match: str):
    """Counts and lengths from the wire are checked against the bytes present."""
    with pytest.raises(GobDecodeError, match=match):
        Decoder(io.BytesIO(data)).decode()


def test_forged_message_length_does_not_allocate_it(tmp_path):
    """A message claiming 512 MiB in a 10-byte file fails without allocating 512 MiB.

    A buffered file's read(n) allocates n bytes up front, so the decoder
    reads long bodies in chunks.
    """
    import tracemalloc

    path = tmp_path / "forged.gob"
    path.write_bytes(encode_uint(1 << 29) + b"\x04\x00\x02")
    with path.open("rb") as f:
        tracemalloc.start()
        try:
            with pytest.raises(GobDecodeError, match="unexpected EOF"):
                Decoder(f).decode()
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
    assert peak < 8 << 20, f"peak allocation {peak} bytes"


def test_struct_elements_cannot_outnumber_bytes():
    """Elements whose decoding reads nothing at the end of a message cannot be
    conjured by a count: a struct at the end of a message is empty (as in Go),
    but a new element may not start there."""
    empty = _define(_S, _wire_struct("E", _S, []))
    many = _define(_S + 1, _wire_slice(_S + 1, _S))
    data = empty + many + _value(_S + 1, b"\x00" + encode_uint(2**60) + b"\x00")
    with pytest.raises(GobDecodeError, match="elements announced, 1 present"):
        Decoder(io.BytesIO(data)).decode()


# ---------------------------------------------------------------------------
# Zero-value amplification → GobDecodeError
# ---------------------------------------------------------------------------


def _wide_body(n: int) -> bytes:
    """The body of a message defining struct W with *n* int fields."""
    field = encode_uint(1) + encode_int(INT) + encode_uint(0)
    fields = b"".join(encode_uint(1) + encode_string(f"F{i}") + field for i in range(n))
    struct_t = encode_uint(1) + _common("W", _S) + encode_uint(1) + encode_uint(n) + fields + encode_uint(0)
    return encode_int(-_S) + encode_uint(3) + struct_t + encode_uint(0)


def test_wide_struct_values_exhaust_the_zero_budget():
    """One 50,000-field definition, then 3-byte values that set no field: each
    would build 50,000 zeros. The budget (1 Mi slots, plus 64 per byte of
    message read) stops the stream after a bounded number of values."""
    from pygob.decoder import DEFAULT_ZERO_VALUE_BUDGET, ZERO_BUDGET_START

    definition = _wide_body(50_000)
    value = encode_int(_S) + b"\x00"
    dec = Decoder(io.BytesIO(_msg(definition) + _msg(value) * 5_000))
    decoded = 0
    with pytest.raises(GobDecodeError, match=r"zero-value budget exhausted by struct 'W' \(50000 fields\)"):
        while True:
            dec.decode()
            decoded += 1
    # Each value is refused once the slots it needs outnumber those earned.
    earned = ZERO_BUDGET_START + DEFAULT_ZERO_VALUE_BUDGET * (len(definition) + (decoded + 1) * len(value))
    assert decoded * 50_000 <= earned < (decoded + 1) * 50_000
    assert decoded < 1_000


def test_wide_struct_elements_exhaust_the_zero_budget():
    """The same inside one message: a slice of 2,000-field structs, one byte
    each. The message's bytes pay for some of them, not all."""
    data = _msg(_wide_body(2_000)) + _define(_S + 1, _wire_slice(_S + 1, _S))
    data += _value(_S + 1, b"\x00" + encode_uint(2_000) + b"\x00" * 2_000)
    with pytest.raises(GobDecodeError, match="zero-value budget exhausted"):
        Decoder(io.BytesIO(data)).decode()


def _message_bodies(data: bytes) -> list[int]:
    """The body length of each message in *data*, length prefixes not counted."""
    bodies = []
    pos = 0
    while pos < len(data):
        length, used = decode_uint(data[pos:])
        bodies.append(length)
        pos += used + length
    return bodies


def test_zero_value_budget_threshold_is_shared_with_the_other_ports():
    """Go's make([]Wide300, n), all zero, decodes at n = 5,156 and not at 5,157.

    gobts and gobdotnet decode the same two streams (generated as a fresh Go
    process writes them) with the same results. The arithmetic is in
    genWide300 in tests/generate_testdata.go; this checks it against the
    fixtures: 1 Mi slots plus 64 per byte of message body, 300 per value.
    """
    from pygob.decoder import ZERO_BUDGET_START

    fits, spec = load_testdata("zero_value_budget_fits")
    exceeds, spec_over = load_testdata("zero_value_budget_exceeds")
    assert (spec["count"], spec_over["count"]) == (5156, 5157)
    assert _message_bodies(fits) == [13, 2612, 5156 + 6]
    assert _message_bodies(exceeds) == [13, 2612, 5157 + 6]
    assert 300 * 5156 <= ZERO_BUDGET_START + 64 * sum(_message_bodies(fits))
    assert 300 * 5157 > ZERO_BUDGET_START + 64 * sum(_message_bodies(exceeds))

    values = pygob.decode(fits)
    assert len(values) == 5156
    assert values[-1].gob_type == "Wide300" and len(values[-1]) == 300
    assert values[-1].F299 == 0
    with pytest.raises(GobDecodeError, match=r"zero-value budget exhausted by struct 'Wide300' \(300 fields\).*zero_value_budget"):
        pygob.decode(exceeds)


@pytest.mark.parametrize("rate", [65, 64.5, math.inf])
def test_zero_value_budget_can_be_raised(rate):
    """A higher rate, or math.inf, accepts what the default refuses."""
    exceeds, _ = load_testdata("zero_value_budget_exceeds")
    assert len(pygob.decode(exceeds, zero_value_budget=rate)) == 5157
    assert len(Decoder(io.BytesIO(exceeds), zero_value_budget=rate).decode()) == 5157


def test_zero_value_budget_can_be_lowered():
    """A lower rate refuses less; 0 leaves the 1 Mi floor alone."""
    fits, _ = load_testdata("zero_value_budget_fits")
    with pytest.raises(GobDecodeError, match=r"plus 63 per byte read"):
        pygob.decode(fits, zero_value_budget=63)
    # With nothing earned per byte, 1,048,576 // 300 = 3,495 values fit.
    wide = _define(_S, _wire_struct("Wide300", _S, [(f"F{i}", INT) for i in range(300)]))
    wide += _define(_S + 1, _wire_slice(_S + 1, _S))
    for count, ok in [(3495, True), (3496, False)]:
        data = wide + _value(_S + 1, b"\x00" + encode_uint(count) + b"\x00" * count)
        if ok:
            assert len(pygob.decode(data, zero_value_budget=0)) == count
        else:
            with pytest.raises(GobDecodeError, match=r"1,048,576 plus 0 per byte read"):
                pygob.decode(data, zero_value_budget=0)


def test_unlimited_zero_value_budget_counts_nothing():
    """math.inf skips the check rather than doing arithmetic with infinity."""
    fits, _ = load_testdata("zero_value_budget_fits")
    dec = Decoder(io.BytesIO(fits), zero_value_budget=math.inf)
    dec.decode()
    assert dec._zero_budget == 1 << 20


@pytest.mark.parametrize(
    "rate,error",
    [
        (-1, ValueError),
        (-0.5, ValueError),
        (-math.inf, ValueError),
        (math.nan, ValueError),
        ("64", TypeError),
        (None, TypeError),
        (True, TypeError),
    ],
)
def test_zero_value_budget_rejects_bad_rates(rate, error):
    """Negative rates and NaN are argument errors, as is anything not a number."""
    with pytest.raises(error, match="zero_value_budget"):
        Decoder(io.BytesIO(b""), zero_value_budget=rate)
    with pytest.raises(error, match="zero_value_budget"):
        pygob.decode(b"", zero_value_budget=rate)


def test_decode_accepts_max_depth():
    """decode() passes max_depth to its Decoder."""
    from pygob.types import SliceOf

    nested = pygob.encode([[1]], elem_type=SliceOf(INT))   # [][]int: two levels
    assert pygob.decode(nested, max_depth=2) == [[1]]
    with pytest.raises(GobDecodeError, match=r"max_depth \(1\)"):
        pygob.decode(nested, max_depth=1)


def test_wide_struct_values_that_carry_data_decode():
    """A legitimate stream of wide, mostly-zero structs is well within budget:
    a slice of 10,000 values of a 300-field struct, two fields set in each."""
    data = _define(_S, _wire_struct("Wide", _S, [(f"F{i}", INT) for i in range(300)]))
    data += _define(_S + 1, _wire_slice(_S + 1, _S))
    rows = b"".join(
        encode_uint(1) + encode_int(i) + encode_uint(299) + encode_int(i * 7) + encode_uint(0)
        for i in range(10_000)
    )
    decoded = Decoder(io.BytesIO(data + _value(_S + 1, b"\x00" + encode_uint(10_000) + rows))).decode()
    assert len(decoded) == 10_000
    assert decoded[9_999].F299 == 69_993 and decoded[9_999].F150 == 0


def test_zero_values_are_not_shared():
    """Values copied from a type's zero template get their own lists and maps."""
    from pygob.types import MapOf, SliceOf

    schema = Schema("Holder", N=INT, L=SliceOf(INT), M=MapOf(STRING, INT))
    data = pygob.encode([GobStruct("Holder", schema, N=1)] * 2, elem_type=schema)
    first, second = Decoder(io.BytesIO(data)).decode()
    assert first == second == {"N": 1, "L": [], "M": {}}
    first.L.append(1)
    first.M["a"] = 1
    assert second == {"N": 1, "L": [], "M": {}}


# ---------------------------------------------------------------------------
# Nesting depth → GobDecodeError, never RecursionError
# ---------------------------------------------------------------------------


def _nested_slices(depth: int) -> bytes:
    """A stream defining Go's ``type S []S`` and one value nested *depth* deep."""
    return _define(_S, _wire_slice(_S, _S)) + _value(_S, b"\x00" + b"\x01" * (depth - 1) + b"\x00")


def _interface_chain(depth: int) -> bytes:
    """A linked list through an interface: ``type L struct{ Next any }``, *depth* nodes.

    Each node but the last is ``delta 1, "main.L", type id, byte count, inner
    node, 0``; the prefixes are built innermost first, from the lengths alone,
    so the stream is assembled in one join.
    """
    head = encode_uint(1) + encode_string("main.L") + encode_int(_S)
    inner_len = 1  # the innermost L has no fields set: just its terminator
    prefixes = []
    for _ in range(depth - 1):
        count = encode_uint(inner_len)
        prefixes.append(head + count)
        inner_len += len(head) + len(count) + 1
    payload = b"".join(reversed(prefixes)) + encode_uint(0) * depth
    return _define(_S, _wire_struct("L", _S, [("Next", INTERFACE)])) + _value(_S, payload)


@pytest.mark.parametrize("build", [_nested_slices, _interface_chain], ids=["slice-of-itself", "interface-chain"])
def test_deep_nesting_raises_decode_error(build):
    """A hostile stream nesting 100,000 levels raises GobDecodeError, not RecursionError."""
    with pytest.raises(GobDecodeError, match="nests deeper"):
        Decoder(io.BytesIO(build(100_000))).decode()


def test_max_depth_bounds_nesting_exactly():
    """max_depth levels decode; one more is refused."""
    assert Decoder(io.BytesIO(_nested_slices(50)), max_depth=50).decode() is not None
    with pytest.raises(GobDecodeError, match=r"max_depth \(50\)"):
        Decoder(io.BytesIO(_nested_slices(51)), max_depth=50).decode()
    # An interface and the struct inside it are a level each.
    with pytest.raises(GobDecodeError, match=r"max_depth \(50\)"):
        Decoder(io.BytesIO(_interface_chain(26)), max_depth=50).decode()


def test_decoder_recovers_after_deep_value():
    """After a too-deep value, the next decode() starts at the next message."""
    data = _nested_slices(100_000) + _value(INT, b"\x00" + encode_int(7))
    dec = Decoder(io.BytesIO(data))
    with pytest.raises(GobDecodeError):
        dec.decode()
    assert dec.decode() == 7
    with pytest.raises(EndOfStreamError):
        dec.decode()


# ---------------------------------------------------------------------------
# Truncation → GobDecodeError, distinct from the clean end of the stream
# ---------------------------------------------------------------------------


def test_empty_stream_is_a_clean_end():
    """An empty stream raises EndOfStreamError, a GobDecodeError subclass."""
    with pytest.raises(EndOfStreamError):
        Decoder(io.BytesIO(b"")).decode()


@pytest.mark.parametrize(
    "name",
    [
        "struct_simple",
        "multi_message",
        "interface_value",
        "interface_nested",
        "interface_nested_deep",
        "interface_nested_collections",
        "interface_top_level",
        "recursive_types",
    ],
)
def test_every_truncation_point(name: str):
    """Cut a fixture at every byte: only a cut where a value ends is a clean end.

    A cut anywhere else, including between a value's type definitions and the
    value, or between an interface's definition and the continuation message,
    raises a GobDecodeError that is not EndOfStreamError, after the values
    wholly before the cut.
    """
    from tests.conftest import TESTDATA_DIR, tree

    data = (TESTDATA_DIR / f"{name}.gob").read_bytes()
    stream = io.BytesIO(data)
    dec = Decoder(stream)
    full = []
    ends = [0]  # stream offsets where a value ends
    while stream.tell() < len(data):
        full.append(tree(dec.decode()))
        ends.append(stream.tell())

    for cut in range(len(data)):
        dec = Decoder(io.BytesIO(data[:cut]))
        got = []
        with pytest.raises(GobDecodeError) as excinfo:
            while True:
                got.append(tree(dec.decode()))
        complete = sum(1 for end in ends[1:] if end <= cut)
        assert got == full[:complete], f"cut at {cut}"
        clean = isinstance(excinfo.value, EndOfStreamError)
        assert clean == (cut in ends), f"cut at {cut}: {excinfo.value!r}"


# ---------------------------------------------------------------------------
# Undefined types and other bad values → GobDecodeError
# ---------------------------------------------------------------------------


def test_interface_with_undefined_concrete_type():
    """An interface naming a type ID the stream never defined raises GobDecodeError."""
    box = _define(_S, _wire_struct("Box", _S, [("V", INTERFACE)]))
    payload = encode_uint(1) + _iface("main.Point", 77, b"\x00") + encode_uint(0)
    with pytest.raises(GobDecodeError, match="unknown type_id 77"):
        Decoder(io.BytesIO(box + _value(_S, payload))).decode()


@pytest.mark.parametrize("type_id", [0, 9, 16, 23, 64, 2**31 - 1])
def test_value_of_undefined_type(type_id: int):
    """A value message for an ID the stream never defined raises GobDecodeError."""
    with pytest.raises(GobDecodeError):
        Decoder(io.BytesIO(_value(type_id, b"\x00\x00"))).decode()


@pytest.mark.parametrize(
    "data,match",
    [
        pytest.param(_value(STRING, b"\x00" + encode_uint(2) + b"\xff\xfe"), "UTF-8", id="invalid-utf8"),
        pytest.param(_value(FLOAT, b"\x00" + encode_uint(2**64)), "wider than 64 bits", id="float-too-wide"),
        pytest.param(_value(INT, b"\x07\x02"), "singleton marker", id="nonzero-singleton-delta"),
        pytest.param(
            _INTS + _define(_S + 1, _wire_map(_S + 1, _S, INT))
            + _value(_S + 1, b"\x00\x01" + encode_uint(1) + b"\x02" + b"\x04"),
            "map key type is a slice",
            id="unhashable-map-key",
        ),
        pytest.param(
            _STR_INT_MAP + _define(_S + 1, _wire_map(_S + 1, _S, INT))
            + _value(_S + 1, b"\x00\x01" + encode_uint(1) + encode_uint(1) + b"a" + b"\x02" + b"\x0e"),
            "map key type is a map",
            id="map-keyed-map",
        ),
        pytest.param(
            _define(_S, _wire_struct("Box", _S, [("V", INTERFACE)]))
            + _value(_S, encode_uint(1) + encode_uint(2000) + b"x" * 2000),
            "exceeds 1024",
            id="interface-name-too-long",
        ),
    ],
)
def test_bad_values(data: bytes, match: str):
    """Malformed values raise GobDecodeError rather than a Python built-in exception."""
    with pytest.raises(GobDecodeError, match=match):
        Decoder(io.BytesIO(data)).decode()


def test_codec_failure_is_a_decode_error():
    """A codec that rejects its bytes surfaces as GobDecodeError, with the cause chained."""
    from pygob import DEFAULT_CODECS

    common = encode_uint(1) + _common("Time", _S) + encode_uint(0)
    time_def = _define(_S, encode_uint(5) + common + encode_uint(0))  # GobEncoderT
    data = time_def + _value(_S, b"\x00" + encode_uint(3) + b"bad")
    with pytest.raises(GobDecodeError, match="codec for 'Time'") as excinfo:
        Decoder(io.BytesIO(data), codecs=DEFAULT_CODECS).decode()
    assert isinstance(excinfo.value.__cause__, ValueError)


# ---------------------------------------------------------------------------
# Framing errors are fatal: every later decode() raises
# ---------------------------------------------------------------------------

_GOOD = _value(INT, b"\x00" + encode_int(1))


@pytest.mark.parametrize(
    "corrupt,match",
    [
        pytest.param(bytes([0xF7]) + bytes(range(1, 10)), "byte count 9 exceeds 8", id="length-of-9-bytes"),
        pytest.param(encode_uint(1 << 30) + b"\x04\x00\x02", "exceeds the limit", id="length-at-the-limit"),
        # A stream that ends inside a length or a body: nothing follows.
        pytest.param(b"\xfe\x01", "inside a message length", id="eof-in-length"),
        pytest.param(b"\x05\x04\x00", "message of 5 bytes ends after 2", id="eof-in-body"),
    ],
)
def test_framing_error_is_sticky(corrupt: bytes, match: str):
    """After a framing error the decoder cannot know where the next message
    starts, so it does not guess: every later decode() raises, naming the
    first error, and none reports a clean end, though a good value may
    follow. (Go reads garbage after a corrupt length and loses the good
    value.)"""
    tail = b"" if corrupt.startswith((b"\xfe", b"\x05")) else _GOOD
    dec = Decoder(io.BytesIO(_GOOD + corrupt + tail))
    assert dec.decode() == 1
    with pytest.raises(GobDecodeError, match=match) as first:
        dec.decode()
    for _ in range(3):
        with pytest.raises(GobDecodeError) as later:
            dec.decode()
        assert type(later.value) is GobDecodeError
        assert str(later.value) == (
            f"gob stream unusable after an earlier framing error: {first.value}"
        )
        assert later.value.__cause__ is first.value


def test_error_inside_a_message_is_not_sticky():
    """An error inside a well-framed message leaves the stream readable."""
    data = _GOOD + _value(_S, b"\x00") + _GOOD   # type 65 was never defined
    dec = Decoder(io.BytesIO(data))
    assert dec.decode() == 1
    with pytest.raises(GobDecodeError, match="unknown type_id"):
        dec.decode()
    assert dec.decode() == 1
    with pytest.raises(EndOfStreamError):
        dec.decode()
