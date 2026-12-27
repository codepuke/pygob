"""Marshaler values: GobEncoded kinds, Marshaler fields, and exact codecs.

Go types that implement ``GobEncoder``, ``BinaryMarshaler`` or
``TextMarshaler`` travel as named blobs.  Without a codec they decode to
``GobEncoded``, which carries the blob's kind and re-encodes verbatim; a
decoded struct describes such a field with ``Marshaler(name, kind)``, so it
re-encodes too.  The built-in time codec accepts exactly what Go's
``time.Time.UnmarshalBinary`` accepts, and hands back the ``GobEncoded`` for a
valid time that ``datetime`` cannot hold.

``tests/testdata/marshaler_events.gob`` holds Go ``Event{At time.Time, ID
uuid.UUID}`` values; its sidecar is what encoding/gob decodes from it,
rendered by the ``eventView`` that ``tests/go_verify`` shares.
"""

from __future__ import annotations

import io
import struct
import uuid
from datetime import datetime, timedelta, timezone

import pytest

import pygob
from pygob import (
    DEFAULT_CODECS,
    GOB_INT,
    Decoder,
    Encoder,
    EndOfStreamError,
    GobDecodeError,
    GobEncodeError,
    GobEncoded,
    GobStruct,
    Marshaler,
    Schema,
)
from pygob.codecs import TimeCodec, UUIDCodec, Unrepresentable
from tests.conftest import load_testdata

EVENTS_GOB, EVENTS_SPEC = load_testdata("marshaler_events")

UUID_A = uuid.UUID("6ba7b810-9dad-11d1-80b4-00c04fd430c8")
UUID_B = uuid.UUID("f47ac10b-58cc-4372-a567-0e02b2c3d479")


def _decode_all(data: bytes, codecs: dict | None = None) -> list:
    dec = Decoder(io.BytesIO(data), codecs=codecs)
    values = []
    while True:
        try:
            values.append(dec.decode())
        except EndOfStreamError:
            return values


def _encode_all(values: list, codecs: dict | None = None) -> bytes:
    buf = io.BytesIO()
    enc = Encoder(buf, codecs=codecs)
    for value in values:
        enc.encode(value)
    return buf.getvalue()


def _tz(seconds: int) -> timezone:
    return timezone(timedelta(seconds=seconds))


# ---------------------------------------------------------------------------
# Decoding the Go fixture
# ---------------------------------------------------------------------------


def test_events_decode_without_codecs():
    """Each marshaler field decodes to a GobEncoded with its kind, and the
    schema describes the fields as marshaler types."""
    events = _decode_all(EVENTS_GOB)
    assert len(events) == len(EVENTS_SPEC["values"])
    assert events[0].gob_schema == Schema(
        "Event", At=Marshaler("Time", "gob"), ID=Marshaler("UUID", "binary")
    )
    assert events[0].ID == GobEncoded("UUID", UUID_A.bytes, "binary")
    assert events[2].At is None and events[2].ID is None  # zero fields are not sent
    for event in events[:2] + events[3:]:
        assert isinstance(event.At, GobEncoded)
        assert (event.At.type_name, event.At.kind) == ("Time", "gob")
    # Local mean time offsets are not whole minutes: Go's version 2, 16 bytes.
    assert [len(e.At.data) for e in events[3:5]] == [16, 16]
    assert all(e.At.data[0] == 2 for e in events[3:5])


def test_events_decode_with_codecs():
    """With the built-in codecs, each time decodes to the datetime Go wrote,
    to the microsecond; a valid time datetime cannot hold stays GobEncoded."""
    raw = _decode_all(EVENTS_GOB)
    events = _decode_all(EVENTS_GOB, codecs=DEFAULT_CODECS)
    assert [(e.At, e.ID) for e in events[:5]] == [
        (datetime(2009, 11, 10, 23, 0, 0, 123456, timezone.utc), UUID_A),
        (datetime(2009, 11, 10, 18, 0, 0, 500000, _tz(-5 * 3600)), UUID_B),
        (None, None),
        (datetime(1900, 1, 1, tzinfo=_tz(19 * 60 + 32)), None),
        (datetime(1883, 11, 18, 12, 3, 58, tzinfo=_tz(-(4 * 3600 + 56 * 60 + 2))), None),
    ]
    # Year 20000, year -5, a UTC time whose local year is 10000, and a zone
    # offset of 25 hours: valid times, beyond datetime.
    for event, original in zip(events[5:], raw[5:]):
        assert event.At == original.At
        assert event.At.kind == "gob"


@pytest.mark.parametrize("codecs", [None, DEFAULT_CODECS], ids=["no-codecs", "codecs"])
def test_events_reencode(go_verify, codecs):
    """Decoded Events re-encode, with or without codecs, and Go reads back
    exactly the values it wrote."""
    events = _decode_all(EVENTS_GOB, codecs=codecs)
    data = _encode_all(events, codecs=codecs)
    assert _decode_all(data, codecs=codecs) == events

    result = go_verify("event_stream", data)
    assert result["ok"] is True, result.get("error")
    assert result["value"] == EVENTS_SPEC["values"]


def test_events_built_in_python(go_verify):
    """An Event built in Python, with a Marshaler schema and codec values,
    is read by Go with the right kinds."""
    schema = Schema("Event", At=Marshaler("Time", "gob"), ID=Marshaler("UUID", "binary"))
    at = datetime(2009, 11, 10, 18, 0, 0, 500000, _tz(-5 * 3600))
    data = pygob.encode(GobStruct("Event", schema, At=at, ID=UUID_B), codecs=DEFAULT_CODECS)

    result = go_verify("event_stream", data)
    assert result["ok"] is True, result.get("error")
    assert result["value"] == [EVENTS_SPEC["values"][1]]


# ---------------------------------------------------------------------------
# TimeCodec: exactly what time.Time.UnmarshalBinary accepts
# ---------------------------------------------------------------------------


def _time_bytes(sec: int, nsec: int = 0, offset_min: int = -1, offset_sec: int | None = None) -> bytes:
    if offset_sec is None:
        return struct.pack(">Bqih", 1, sec, nsec, offset_min)
    return struct.pack(">Bqihb", 2, sec, nsec, offset_min, offset_sec)


_SEC_2009 = 63393490800  # 2009-11-10T23:00:00Z, in seconds since year 1


@pytest.mark.parametrize("data,match", [
    (b"", "empty"),
    (b"\x00" + bytes(14), "version 0"),
    (b"\x03" + bytes(14), "version 3"),
    (_time_bytes(_SEC_2009)[:-1], "must be 15 bytes, got 14"),
    (_time_bytes(_SEC_2009) + b"\x00", "must be 15 bytes, got 16"),
    (_time_bytes(_SEC_2009, offset_min=19, offset_sec=32)[:-1], "must be 16 bytes, got 15"),
    (_time_bytes(_SEC_2009, offset_min=19, offset_sec=32) + b"\x00", "must be 16 bytes, got 17"),
])
def test_time_decode_rejects_what_go_rejects(data: bytes, match: str):
    with pytest.raises(ValueError, match=match):
        TimeCodec.decode(data)
    # Through the decoder, a malformed blob is a decode error.
    blob = pygob.encode(GobEncoded("Time", data, "gob"))
    with pytest.raises(GobDecodeError, match="rejected its data"):
        pygob.decode(blob, codecs=DEFAULT_CODECS)


@pytest.mark.parametrize("data", [
    _time_bytes(_SEC_2009, nsec=1_000_000_000),
    _time_bytes(_SEC_2009, nsec=-1),
    _time_bytes(_SEC_2009, offset_min=24 * 60),
    _time_bytes(_SEC_2009, offset_min=-24 * 60),
    _time_bytes(_SEC_2009, offset_min=23 * 60 + 59, offset_sec=60),
    _time_bytes(315537897600),  # 10000-01-01T00:00:00Z
    _time_bytes(-1),  # 0000-12-31T23:59:59Z
    _time_bytes(1 << 62),
    _time_bytes(-(1 << 63)),
    _time_bytes(315537895200, offset_min=60),  # 9999-12-31T23:00Z, local year 10000
], ids=["nsec-1e9", "nsec-negative", "offset-24h", "offset-minus-24h", "offset-24h-by-seconds",
        "year-10000", "year-0", "far-future", "far-past", "local-year-10000"])
def test_time_decode_unrepresentable_falls_back(data: bytes):
    """Valid bytes that datetime cannot hold raise Unrepresentable, and the
    decoder returns the GobEncoded, which re-encodes to the same bytes."""
    with pytest.raises(Unrepresentable):
        TimeCodec.decode(data)
    blob = pygob.encode(GobEncoded("Time", data, "gob"))
    value = pygob.decode(blob, codecs=DEFAULT_CODECS)
    assert value == GobEncoded("Time", data, "gob")
    assert pygob.encode(value, codecs=DEFAULT_CODECS) == blob


def test_time_decode_version_2():
    """Version 2 adds the offset's seconds, signed, as Go's LMT zones need."""
    assert TimeCodec.decode(_time_bytes(_SEC_2009, offset_min=19, offset_sec=32)) == datetime(
        2009, 11, 10, 23, 0, tzinfo=timezone.utc)
    assert TimeCodec.decode(_time_bytes(_SEC_2009, offset_min=19, offset_sec=32)).utcoffset() == (
        timedelta(seconds=1172))
    assert TimeCodec.decode(_time_bytes(_SEC_2009, offset_min=-296, offset_sec=-2)).utcoffset() == (
        -timedelta(seconds=17762))
    # Minutes -1 with no seconds is Go's UTC marker in either version.
    assert TimeCodec.decode(_time_bytes(_SEC_2009, offset_min=-1, offset_sec=0)).tzinfo is timezone.utc


def test_time_encode_matches_go_bytes():
    """Re-encoding a decoded time gives Go's own bytes, version 2 included."""
    for event in _decode_all(EVENTS_GOB)[:5]:
        if event.At is not None:
            assert TimeCodec.encode(TimeCodec.decode(event.At.data)) == event.At.data


def test_time_encode_is_exact_at_the_end_of_year_9999():
    """Seconds are computed in integers: a float would round this up a second."""
    dt = datetime(9999, 12, 31, 23, 59, 59, 999999, timezone.utc)
    assert TimeCodec.decode(TimeCodec.encode(dt)) == dt
    assert struct.unpack(">q", TimeCodec.encode(dt)[1:9])[0] == 315537897599


@pytest.mark.parametrize("offset", [
    timedelta(seconds=-60), timedelta(seconds=-119), timedelta(seconds=1, microseconds=5),
])
def test_time_encode_rejects_offsets_go_cannot_write(offset: timedelta):
    dt = datetime(2009, 11, 10, tzinfo=timezone(offset))
    with pytest.raises(ValueError, match="zone offset"):
        TimeCodec.encode(dt)
    schema = Schema("Event", At=Marshaler("Time", "gob"))
    with pytest.raises(GobEncodeError, match="codec for 'Time' rejected") as excinfo:
        pygob.encode({"At": dt}, schema=schema, codecs=DEFAULT_CODECS)
    assert isinstance(excinfo.value.__cause__, ValueError)


@pytest.mark.parametrize("seconds", [-1, -59, -120, -121])
def test_time_encode_accepts_offsets_beside_the_utc_marker(seconds: int):
    """Go truncates the offset's minutes toward zero, so only -60 to -119
    seconds make -1, its marker for UTC; the offsets either side encode."""
    dt = datetime(2009, 11, 10, tzinfo=_tz(seconds))
    assert TimeCodec.decode(TimeCodec.encode(dt)) == dt
    assert TimeCodec.decode(TimeCodec.encode(dt)).utcoffset() == timedelta(seconds=seconds)


def test_time_encode_seconds_offsets():
    """An offset that is not whole minutes is version 2, signed like Go's."""
    plus = TimeCodec.encode(datetime(1900, 1, 1, tzinfo=_tz(1172)))
    minus = TimeCodec.encode(datetime(1900, 1, 1, tzinfo=_tz(-30)))
    assert (len(plus), plus[0], struct.unpack(">hb", plus[13:16])) == (16, 2, (19, 32))
    assert (len(minus), minus[0], struct.unpack(">hb", minus[13:16])) == (16, 2, (0, -30))


def test_uuid_decode_needs_16_bytes():
    with pytest.raises(ValueError, match="16 bytes"):
        UUIDCodec.decode(bytes(15))
    assert UUIDCodec.decode(UUID_A.bytes) == UUID_A


# ---------------------------------------------------------------------------
# GobEncoded kinds and Marshaler fields
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["gob", "binary", "text"])
def test_gob_encoded_kind_round_trips(kind: str):
    value = GobEncoded("Celsius", b"\x40\x35\x80\x00\x00\x00\x00\x00", kind)
    assert pygob.decode(pygob.encode(value)) == value
    # A codec for the type is not consulted when the value is a GobEncoded.
    codecs = {"Celsius": pygob.Codec(decode=lambda b: b, encode=lambda v: 1 / 0)}
    assert pygob.encode(value, codecs=codecs) == pygob.encode(value)


def test_custom_codec_unrepresentable_falls_back():
    def decode_small(data: bytes) -> int:
        if len(data) > 1:
            raise Unrepresentable("too big")
        return data[0]

    codecs = {"Small": pygob.Codec(decode=decode_small, encode=bytes, marshaler_type="binary")}
    assert pygob.decode(pygob.encode(GobEncoded("Small", b"\x07", "binary")), codecs=codecs) == 7
    big = GobEncoded("Small", b"\x07\x08", "binary")
    assert pygob.decode(pygob.encode(big), codecs=codecs) == big


def test_marshaler_field_values():
    """A Marshaler field takes a GobEncoded of its type, or a codec's value."""
    schema = Schema("Event", At=Marshaler("Time", "gob"), N=GOB_INT)
    at = GobEncoded("Time", TimeCodec.encode(datetime(2009, 11, 10, tzinfo=timezone.utc)), "gob")
    assert pygob.decode(pygob.encode({"At": at, "N": 1}, schema=schema)) == {"At": at, "N": 1}

    dt = datetime(2009, 11, 10, tzinfo=timezone.utc)
    data = pygob.encode({"At": dt}, schema=schema, codecs=DEFAULT_CODECS)
    assert pygob.decode(data, codecs=DEFAULT_CODECS).At == dt
    assert pygob.decode(data).At == at


@pytest.mark.parametrize("value,match", [
    (GobEncoded("Time", bytes(15), "binary"), "cannot stand for"),
    (GobEncoded("Other", bytes(15), "gob"), "cannot stand for"),
    (datetime(2009, 11, 10), "no encoder registered"),
])
def test_marshaler_field_rejects(value, match: str):
    schema = Schema("Event", At=Marshaler("Time", "gob"))
    with pytest.raises(GobEncodeError, match=match):
        pygob.encode({"At": value}, schema=schema)


def test_marshaler_codec_must_return_bytes():
    schema = Schema("Event", At=Marshaler("Time", "gob"))
    codecs = {"Time": pygob.Codec(decode=bytes, encode=lambda v: "text")}
    with pytest.raises(GobEncodeError, match="returned str"):
        pygob.encode({"At": 1}, schema=schema, codecs=codecs)


def test_gob_encoded_elements_infer_their_type():
    values = [GobEncoded("UUID", UUID_A.bytes, "binary"), GobEncoded("UUID", UUID_B.bytes, "binary")]
    assert pygob.decode(pygob.encode(values)) == values
    assert pygob.decode(pygob.encode(values), codecs=DEFAULT_CODECS) == [UUID_A, UUID_B]


def test_register_codec_rejects_unknown_kind():
    with pytest.raises(ValueError, match="marshaler kind"):
        Encoder(io.BytesIO()).register_codec("T", bytes, marshaler_type="json")
    with pytest.raises(ValueError, match="marshaler kind"):
        Decoder(io.BytesIO()).register_codec("T", bytes, marshaler_type="json")
    with pytest.raises(ValueError, match="marshaler kind"):
        Decoder(io.BytesIO(), codecs={"T": pygob.Codec(bytes, bytes, marshaler_type="json")})


@pytest.mark.parametrize("kind", ["gob", "binary", "text"])
def test_codec_decodes_only_its_own_kind(kind: str):
    """A codec decodes the values its kind's Go method wrote; others stay GobEncoded."""
    others = [k for k in ("gob", "binary", "text") if k != kind]
    via_constructor = {"UUID": pygob.Codec(UUIDCodec.decode, UUIDCodec.encode, marshaler_type=kind)}
    for wire_kind in [kind, *others]:
        data = pygob.encode(GobEncoded("UUID", UUID_A.bytes, wire_kind))
        want = UUID_A if wire_kind == kind else GobEncoded("UUID", UUID_A.bytes, wire_kind)
        assert pygob.decode(data, codecs=via_constructor) == want

        dec = Decoder(io.BytesIO(data))
        dec.register_codec("UUID", UUIDCodec.decode, marshaler_type=kind)
        assert dec.decode() == want


def test_default_kind_codec_does_not_decode_binary_values():
    """A Codec left at the default kind, "gob", does not decode a BinaryMarshaler
    such as uuid.UUID: the kind has to match the Go type, on both sides."""
    data, _ = load_testdata("scalar_uuid")
    gob_kind = {"UUID": pygob.Codec(decode=UUIDCodec.decode, encode=UUIDCodec.encode)}
    assert pygob.decode(data, codecs=gob_kind) == GobEncoded("UUID", UUID_A.bytes, "binary")
    assert pygob.decode(data, codecs=DEFAULT_CODECS) == UUID_A
    dec = Decoder(io.BytesIO(data))
    dec.register_codec("UUID", UUIDCodec.decode)
    assert dec.decode() == GobEncoded("UUID", UUID_A.bytes, "binary")


def test_unnamed_marshaler_value_stays_gob_encoded():
    """Go's PtrEvent{At: &t}: a time.Time reached through a pointer arrives with
    no type name, so no codec claims it, DEFAULT_CODECS included. Its bytes are
    still a time.Time, which TimeCodec decodes by hand, and it re-encodes as it
    came."""
    data, spec = load_testdata("marshaler_unnamed")
    event = pygob.decode(data, codecs=DEFAULT_CODECS)
    assert isinstance(event.At, GobEncoded)
    assert (event.At.type_name, event.At.kind) == ("", "gob")
    when = TimeCodec.decode(event.At.data)
    assert when == datetime(2024, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
    assert int(when.timestamp()) == spec["unix"]
    assert pygob.decode(pygob.encode(event), codecs=DEFAULT_CODECS) == event


# ---------------------------------------------------------------------------
# Errors from a codec never end the stream
# ---------------------------------------------------------------------------

ENV = Schema("Env", Seq=GOB_INT, P=Marshaler("Blob", "gob"))


def _envelopes(*payloads: bytes) -> bytes:
    buf = io.BytesIO()
    enc = Encoder(buf)
    for seq, payload in enumerate(payloads, 1):
        enc.encode({"Seq": seq, "P": GobEncoded("Blob", payload, "gob")}, schema=ENV)
    return buf.getvalue()


@pytest.mark.parametrize("raised", [
    EndOfStreamError("end of gob stream"),
    GobDecodeError("bad"),
    GobEncodeError("bad"),
    ValueError("bad"),
    KeyError("bad"),
], ids=lambda e: type(e).__name__)
def test_codec_error_is_a_decode_error(raised):
    """Whatever a codec raises, pygob's own errors included, is a
    GobDecodeError naming the type and the field, with the original as its
    cause. An EndOfStreamError from a codec (one that decodes a nested gob
    payload, say) used to pass through and end the reader's loop early."""
    def codec(data: bytes):
        if not data:
            raise raised
        return pygob.decode(data)

    dec = Decoder(io.BytesIO(_envelopes(pygob.encode(1), b"", pygob.encode(3))))
    dec.register_codec("Blob", codec)
    assert dec.decode().P == 1
    with pytest.raises(GobDecodeError) as info:
        dec.decode()
    assert type(info.value) is GobDecodeError
    assert str(info.value).startswith("struct 'Env' field 'P': codec for 'Blob' rejected its data: ")
    assert info.value.__cause__ is raised
    assert dec.decode().P == 3   # the error was inside one well-framed value
    with pytest.raises(EndOfStreamError):
        dec.decode()


def test_codec_error_at_the_top_level():
    data = pygob.encode(GobEncoded("Blob", b"", "gob"))
    def codec(data: bytes):
        raise EndOfStreamError("end of gob stream")
    with pytest.raises(GobDecodeError, match="^codec for 'Blob' rejected its data") as info:
        pygob.decode(data, codecs={"Blob": pygob.Codec(decode=codec, encode=bytes)})
    assert type(info.value) is GobDecodeError


def test_unrepresentable_is_not_an_error():
    def codec(data: bytes):
        raise Unrepresentable("too big")
    data = _envelopes(b"\x01")
    dec = Decoder(io.BytesIO(data))
    dec.register_codec("Blob", codec)
    assert dec.decode().P == GobEncoded("Blob", b"\x01", "gob")


def test_absent_marshaler_field_is_none_with_codecs(go_verify):
    """Go's Event{}: a zero time.Time and a zero UUID are not sent, as a nil
    pointer would not be, so the fields are None with codecs too (not Go's
    zero time), and None re-encodes as absent, which Go reads back as zero."""
    events = _decode_all(EVENTS_GOB, codecs=DEFAULT_CODECS)
    assert events[2].At is None and events[2].ID is None
    buf = io.BytesIO()
    Encoder(buf, codecs=DEFAULT_CODECS).encode(events[2])
    result = go_verify("event_stream", buf.getvalue())
    assert result["ok"] is True, result.get("error")
    assert result["value"] == [EVENTS_SPEC["values"][2]]
