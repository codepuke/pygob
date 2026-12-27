"""Built-in codecs for common Go types that implement GobEncoder or BinaryMarshaler.

Usage with constructor kwarg (recommended)::

    import io
    import pygob

    with open("data.gob", "rb") as f:
        dec = pygob.Decoder(f, codecs=pygob.DEFAULT_CODECS)
        value = dec.decode()
    enc = pygob.Encoder(io.BytesIO(), codecs=pygob.DEFAULT_CODECS)

    # Or selectively: a dict of Codec values, such as DEFAULT_CODECS holds.
    with open("data.gob", "rb") as f:
        dec = pygob.Decoder(f, codecs={"Time": pygob.DEFAULT_CODECS["Time"]})

Usage with register_codec (post-construction), giving the kind unless it
is "gob"::

    from pygob.codecs import TimeCodec, UUIDCodec

    dec.register_codec("Time", TimeCodec.decode)
    enc.register_codec("Time", TimeCodec.encode)
    dec.register_codec("UUID", UUIDCodec.decode, marshaler_type="binary")

Duration helpers (time.Duration is a plain int64 in gob, so no codec is needed).
For encoding, use GOB_DURATION in a schema or timedelta annotation in @gobstruct.
For decoding Go-generated gob, convert the raw int manually::

    from pygob.codecs import duration_to_timedelta, timedelta_to_duration

    timeout = duration_to_timedelta(5_000_000_000)   # timedelta(seconds=5)
"""

from __future__ import annotations

import inspect
import struct
import uuid as _uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from pygob.exceptions import GobEncodeError


@dataclass
class Codec:
    """A matched pair of encode and decode functions for a GobEncoder/BinaryMarshaler type.

    Pass a ``dict[str, Codec]`` to ``Decoder(..., codecs=...)`` or
    ``Encoder(..., codecs=...)`` to install codecs at construction time.
    The values must be ``Codec`` instances: ``TimeCodec`` and ``UUIDCodec``
    are classes that hold the functions, and ``DEFAULT_CODECS`` holds the
    ``Codec`` for each.

    The same dict can be passed to both sides::

        codecs = {"Time": DEFAULT_CODECS["Time"], "UUID": DEFAULT_CODECS["UUID"]}
        with open("data.gob", "rb") as f:
            dec = Decoder(f, codecs=codecs)
        enc = Encoder(io.BytesIO(), codecs=codecs)

    *marshaler_type* is the Go interface whose method writes the bytes, and
    must match the Go type.  The encoder writes values with that kind, and
    the decoder applies the codec only to values of that kind; a value of
    another kind stays a ``GobEncoded``:

    * ``"gob"``: the type implements ``GobEncoder`` (wire field 4, the default)
    * ``"binary"``: it implements ``encoding.BinaryMarshaler`` (wire field 5)
    * ``"text"``: it implements ``encoding.TextMarshaler`` (wire field 6)

    Go prefers ``GobEncoder``, then ``BinaryMarshaler``, so ``time.Time``,
    which implements both, is ``"gob"``, and ``uuid.UUID`` is ``"binary"``.
    """

    decode: Callable[[bytes], Any]
    encode: Callable[[Any], bytes]
    marshaler_type: str = "gob"  # "gob", "binary", or "text"


def _check_codec(type_name: str, codec: object) -> Codec:
    """Return *codec* if it is a ``Codec``; otherwise raise ``TypeError``, naming ``Codec``."""
    if isinstance(codec, Codec):
        return codec
    if isinstance(codec, type):
        what = f"the class {codec.__name__}"
        hint = (
            f"use DEFAULT_CODECS[{type_name!r}]" if type_name in DEFAULT_CODECS else "use"
        ) + (
            f"{' or' if type_name in DEFAULT_CODECS else ''} "
            f"Codec(decode={codec.__name__}.decode, encode={codec.__name__}.encode)"
        )
    else:
        what = "a function" if callable(codec) else repr(type(codec).__name__)
        hint = "use Codec(decode=..., encode=..., marshaler_type=...)"
    raise TypeError(f"codecs[{type_name!r}] must be a Codec, not {what}; {hint}")


def _check_codec_function(fn: object, which: str) -> None:
    """Raise ``TypeError`` unless *fn* can be ``register_codec``'s *which* function.

    A class is callable, and some make fine functions (``bytes``, say), but
    one that holds the function as a static method, as ``TimeCodec`` holds
    ``decode`` and ``encode``, was passed where the method was meant.
    """
    if isinstance(fn, type) and isinstance(
        inspect.getattr_static(fn, which, None), (staticmethod, classmethod)
    ):
        raise TypeError(
            f"register_codec takes a function, not the class {fn.__name__}; "
            f"pass {fn.__name__}.{which}"
        )
    if isinstance(fn, Codec):
        raise TypeError(
            "register_codec takes a function, not a Codec; pass its .decode or "
            ".encode, or give the Codec to the codecs= argument"
        )
    if not callable(fn):
        raise TypeError(f"register_codec takes a function, not {type(fn).__name__!r}")


class Unrepresentable(Exception):
    """Raised by a codec's decode function for well-formed bytes it cannot represent.

    The bytes are a valid value of the Go type, but no value of the codec's
    Python type can hold it: a ``time.Time`` in the year 20000, say, which
    ``datetime`` cannot.  The decoder then returns the raw
    :class:`~pygob.types.GobEncoded` instead, which re-encodes exactly.  Raise
    any other exception for bytes that are not a valid value at all; the
    decoder reports those as ``GobDecodeError``.
    """


# ---------------------------------------------------------------------------
# time.Time codec
# ---------------------------------------------------------------------------

# Go's time.Time MarshalBinary format, as UnmarshalBinary accepts it:
#   version   uint8  1, or 2 when the zone offset is not a whole number of
#                    minutes (local mean time, LMT)
#   sec       int64  big-endian  seconds since year 1, Jan 1, 00:00:00 UTC
#   nsec      int32  big-endian  nanoseconds; Go's encoder writes [0, 999999999]
#   off_min   int16  big-endian  zone offset in minutes east of UTC; -1 means UTC
#   off_sec   int8   version 2 only: the offset's seconds, with the offset's sign
#
# Version 1 is exactly 15 bytes and version 2 exactly 16; anything else is not
# a time.Time.

_V1_LEN = 15
_V2_LEN = 16
_Y1 = datetime(1, 1, 1, tzinfo=timezone.utc)
_ONE_DAY = 86400


class TimeCodec:
    """Codec for Go's time.Time (GobEncoder, gob type name "Time")."""

    @staticmethod
    def decode(data: bytes) -> datetime:
        """Decode a Go time.Time binary payload to an aware datetime.datetime.

        Accepts exactly what Go's ``time.Time.UnmarshalBinary`` accepts.
        Python's ``datetime`` holds microseconds, so nanoseconds below that are
        dropped.

        Raises:
            ValueError: if *data* is not a time.Time (wrong length or version).
            Unrepresentable: if it is one, but ``datetime`` cannot hold it: a
                year outside 1-9999, a zone offset of 24 hours or more, or a
                nanosecond count Go's encoder never writes.
        """
        if not data:
            raise ValueError("time.Time binary payload is empty")
        version = data[0]
        if version not in (1, 2):
            raise ValueError(f"unsupported time.Time binary version {version}")
        want = _V1_LEN if version == 1 else _V2_LEN
        if len(data) != want:
            raise ValueError(
                f"time.Time binary version {version} payload must be {want} bytes, got {len(data)}"
            )
        sec, nsec, offset_min = struct.unpack(">qih", data[1:15])
        offset = offset_min * 60
        if version == 2:
            offset += struct.unpack(">b", data[15:16])[0]

        if not 0 <= nsec < 1_000_000_000:
            raise Unrepresentable(f"nanosecond count {nsec} is outside [0, 1e9)")
        if offset == -60:
            tz = timezone.utc  # Go's marker for UTC
        elif -_ONE_DAY < offset < _ONE_DAY:
            tz = timezone(timedelta(seconds=offset))
        else:
            raise Unrepresentable(f"zone offset of {offset} seconds is 24 hours or more")
        try:
            return (_Y1 + timedelta(seconds=sec, microseconds=nsec // 1000)).astimezone(tz)
        except OverflowError as exc:
            raise Unrepresentable(f"time is outside datetime's years 1-9999: {exc}") from None

    @staticmethod
    def encode(dt: datetime) -> bytes:
        """Encode a datetime.datetime as Go's time.Time.MarshalBinary would.

        A naive datetime is taken to be UTC, and so is any zero offset.  An
        offset that is not a whole number of minutes is written as version 2,
        as Go writes local mean time.

        Raises:
            ValueError: for an offset Go cannot write: one with a fraction of a
                second, or one from -60 to -119 seconds, whose minutes (which Go
                truncates toward zero) would be -1, Go's marker for UTC.
        """
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        utc_offset = dt.utcoffset() or timedelta(0)
        delta = dt - _Y1
        sec = delta.days * _ONE_DAY + delta.seconds
        nsec = delta.microseconds * 1000

        if not utc_offset:
            return struct.pack(">Bqih", 1, sec, nsec, -1)
        if utc_offset.microseconds:
            raise ValueError(f"time.Time cannot hold a zone offset of {utc_offset}")
        offset = utc_offset.days * _ONE_DAY + utc_offset.seconds
        # Go divides with truncation toward zero; the seconds keep the sign.
        offset_min = abs(offset) // 60 * (1 if offset > 0 else -1)
        offset_sec = offset - offset_min * 60
        if offset_min == -1:
            raise ValueError(f"time.Time cannot hold a zone offset of {utc_offset}")
        if offset_sec:
            return struct.pack(">Bqihb", 2, sec, nsec, offset_min, offset_sec)
        return struct.pack(">Bqih", 1, sec, nsec, offset_min)


# ---------------------------------------------------------------------------
# UUID codec
# ---------------------------------------------------------------------------

class UUIDCodec:
    """Codec for Go UUIDs (BinaryMarshaler, gob type name "UUID").

    Compatible with github.com/google/uuid, github.com/satori/go.uuid,
    and github.com/gofrs/uuid all encode UUIDs as 16 raw bytes via
    BinaryMarshaler.

    The gob type name is the unqualified Go type name, which is ``"UUID"``
    for all three libraries.
    """

    @staticmethod
    def decode(data: bytes) -> _uuid.UUID:
        """Decode 16 raw bytes to a uuid.UUID."""
        if len(data) != 16:
            raise ValueError(f"UUID binary payload must be 16 bytes, got {len(data)}")
        return _uuid.UUID(bytes=data)

    @staticmethod
    def encode(value: _uuid.UUID) -> bytes:
        """Encode a uuid.UUID to 16 raw bytes."""
        return value.bytes


# ---------------------------------------------------------------------------
# Default codec registry
# ---------------------------------------------------------------------------

DEFAULT_CODECS: dict[str, Codec] = {
    # time.Time implements GobEncoder → wire field 4
    "Time": Codec(decode=TimeCodec.decode, encode=TimeCodec.encode, marshaler_type="gob"),
    # uuid.UUID implements encoding.BinaryMarshaler only → wire field 5
    "UUID": Codec(decode=UUIDCodec.decode, encode=UUIDCodec.encode, marshaler_type="binary"),
}
"""All built-in codecs.  Pass to Decoder or Encoder to enable them all::

    with open("data.gob", "rb") as f:
        dec = pygob.Decoder(f, codecs=pygob.DEFAULT_CODECS)
    enc = pygob.Encoder(io.BytesIO(), codecs=pygob.DEFAULT_CODECS)
"""


# ---------------------------------------------------------------------------
# time.Duration helpers  (Duration is int64 nanoseconds: no marshaler, so no codec)
# ---------------------------------------------------------------------------

#: The range of Go's time.Duration, an int64 count of nanoseconds.
_DURATION_MIN = -(1 << 63)
_DURATION_MAX = (1 << 63) - 1


def duration_to_timedelta(ns: int) -> timedelta:
    """Convert a Go time.Duration (int64 nanoseconds) to datetime.timedelta.

    Python's timedelta holds microseconds, so the nanoseconds below a
    microsecond are dropped, truncating toward zero as Go's
    ``Duration.Truncate(time.Microsecond)`` does: -1,500 ns is -1 µs.

    Args:
        ns: Duration in nanoseconds as decoded from a gob int field.

    Returns:
        A datetime.timedelta representing the same duration, to the
        microsecond.
    """
    micros = abs(ns) // 1000
    return timedelta(microseconds=micros if ns >= 0 else -micros)


def timedelta_to_duration(td: timedelta) -> int:
    """Convert a datetime.timedelta to a Go time.Duration (int64 nanoseconds).

    The conversion is exact: integer arithmetic, no float.

    Args:
        td: A datetime.timedelta.

    Returns:
        The duration in nanoseconds, suitable for encoding as a gob int.

    Raises:
        GobEncodeError: if *td* is beyond time.Duration's range, about 292
            years either way.
    """
    ns = ((td.days * 86400 + td.seconds) * 1_000_000 + td.microseconds) * 1000
    if not _DURATION_MIN <= ns <= _DURATION_MAX:
        raise GobEncodeError(
            f"{td!r} is outside time.Duration's range of about ±292 years "
            f"({_DURATION_MIN} to {_DURATION_MAX} nanoseconds)"
        )
    return ns
